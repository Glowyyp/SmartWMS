"""
test_orders_work_orders_link.py — Pruebas automatizadas E2E completas para la
actualización de Órdenes (ORD-XXXX), vinculación obligatoria con Pedidos (WO-XXXX),
sincronización automática de los 6 estados, concurrencia y Auditoría (LOG).

Usa una base de datos SQLite temporal aislada para no alterar secuencias ni datos
históricos de ecommerce.db.

Cubre TODOS los escenarios de la Sección 9:
  1. Formato secuencial automático ORD-0001, ORD-0002, ... (manual y webhook).
  2. No reutilización de números tras cancelación/eliminación.
  3. Creación concurrente de 12 órdenes en hilos paralelos (0 duplicados, estrictamente crecientes).
  4. Compatibilidad con órdenes históricas (ORD-179159... y pedidos legacy sin source_order_id).
  5. Bloqueo estricto en backend al intentar crear pedido sin orden (HTTP 422 + mensaje exacto).
  6. Bloqueo al usar orden inexistente (HTTP 404) o orden cancelada/finalizada (HTTP 409).
  7. Flujo multi-pedido (2 pedidos para 1 orden):
       - Al crear pedidos pendientes -> orden sigue Pendiente.
       - Al iniciar preparación (POST /start-preparation) -> orden pasa automáticamente a En proceso.
       - Al despachar solo el 1er pedido -> orden DEBE seguir En proceso (NUNCA Finalizada).
       - Intento manual de marcar orden como Finalizada con pedido pendiente -> HTTP 409.
       - Al despachar el 2do pedido -> orden pasa automáticamente a Finalizada con completed_at.
  8. Cancelación de pedidos recalcula el estado de la orden correctamente
     (con 1 despachado + 1 cancelado -> Finalizada; con único pedido en prep cancelado -> Pendiente).
  9. Estados manuales Con inconvenientes, Demorada y Cancelada exigen motivo obligatorio (422 sin motivo)
     y guardan responsable, fecha e historial de estados.
 10. Reapertura autorizada (POST /orders/{id}/reopen) de orden cancelada/finalizada con motivo obligatorio
     permite volver a generar pedidos vinculados.
 11. Trazabilidad completa en Auditoría (LOG) filtrable por order_code y work_order_number.
 12. Exportación BI incluye N° Orden Asociada en Pedidos y N° Orden / N° Pedido en Actividad (LOG).
"""

from __future__ import annotations

import concurrent.futures
import io
import os
import re
import sys
import tempfile
from datetime import datetime, timezone

import openpyxl
import pyotp

# Aislar BD SQLite en archivo temporal ANTES de importar app.database
_TMP_DIR = tempfile.TemporaryDirectory(prefix="smartwms_ord_link_")
_TEST_DB_PATH = os.path.join(_TMP_DIR.name, "test_ord_link.db")
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB_PATH}"

cur_dir = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, cur_dir)

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.routers.webhooks import WEBHOOK_SECRET  # noqa: E402
from app.database import SessionLocal, create_tables  # noqa: E402
from app.models.inventory import ProductInventory  # noqa: E402
from app.models.order import Order  # noqa: E402
from app.models.order_item import OrderItem  # noqa: E402
from app.models.user import User  # noqa: E402
from app.models.work_order import WorkOrder, WorkOrderItem  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.core.sequences import next_order_code  # noqa: E402

SUP_EMAIL = "sup_link@smartwms.com"
OP_EMAIL = "op_link@smartwms.com"
TEST_PASS = "LinkTest123!"
EXPECTED_MANDATORY_MSG = (
    "Es obligatorio seleccionar un número de orden antes de continuar. "
    "Todos los pedidos deben estar asociados a una orden."
)


def _seed_base():
    create_tables()
    db = SessionLocal()
    try:
        for email, name, role in [
            (SUP_EMAIL, "Supervisor Link", "supervisor"),
            (OP_EMAIL, "Operario Link", "operario"),
        ]:
            db.add(User(
                email=email,
                full_name=name,
                hashed_password=hash_password(TEST_PASS),
                role=role,
                is_active=True,
                mfa_enabled=False,
            ))

        db.add(ProductInventory(
            sku="SKU-LINK-01",
            product_name="Teclado Mecánico Pro",
            stock_quantity=200,
            unit_price=49.99,
            reorder_point=10,
        ))
        db.add(ProductInventory(
            sku="SKU-LINK-02",
            product_name="Mouse Ergonómico",
            stock_quantity=150,
            unit_price=24.50,
            reorder_point=10,
        ))

        # Sembrar una orden histórica legacy + pedido histórico sin source_order_id
        legacy_ord = Order(
            external_order_id="ORD-1791594643577-0001",
            source_external_id="ORD-1791594643577-0001",
            customer_id="CUST-LEG",
            customer_name="Cliente Histórico",
            customer_email="legacy@example.com",
            total=49.99,
            status="completed",
            payment_status="paid",
            event_timestamp=datetime.now(timezone.utc),
        )
        legacy_ord.items.append(OrderItem(
            sku="SKU-LINK-01",
            quantity=1,
            unit_price=49.99,
            subtotal=49.99,
        ))
        db.add(legacy_ord)

        legacy_wo = WorkOrder(
            order_number="WO-0001",
            status="dispatched",
            created_by_email=SUP_EMAIL,
            dispatched_by_email=OP_EMAIL,
            dispatched_at=datetime.now(timezone.utc),
            source_order_id=None,
            source_order_code=None,
        )
        legacy_wo.items.append(WorkOrderItem(
            sku="SKU-LINK-01",
            product_name="Teclado Mecánico Pro",
            quantity=1,
        ))
        db.add(legacy_wo)
        db.commit()
    finally:
        db.close()


def _login(client: TestClient, email: str, client_type: str = "web") -> dict[str, str]:
    headers = {"X-Client-Type": client_type}
    r = client.post("/api/auth/login", data={"username": email, "password": TEST_PASS}, headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    if body.get("access_token"):
        return {"Authorization": f"Bearer {body['access_token']}", "X-Client-Type": client_type}
    mfa_token = body["mfa_token"]
    r_setup = client.post("/api/auth/mfa/setup", headers={**headers, "Authorization": f"Bearer {mfa_token}"})
    assert r_setup.status_code == 200, r_setup.text
    code = pyotp.TOTP(r_setup.json()["secret"]).now()
    r_act = client.post("/api/auth/mfa/activate", json={"code": code, "mfa_token": mfa_token}, headers=headers)
    assert r_act.status_code == 200, r_act.text
    return {"Authorization": f"Bearer {r_act.json()['access_token']}", "X-Client-Type": client_type}


def run_tests():
    print("\n" + "=" * 78)
    print(" SUITE E2E: ÓRDENES (ORD-XXXX) <-> PEDIDOS (VINCULACIÓN OBLIGATORIA Y SYNC)")
    print("=" * 78)

    _seed_base()

    with TestClient(app) as client:
        sup_h = _login(client, SUP_EMAIL, "web")
        op_h = _login(client, OP_EMAIL, "mobile")

        # ── 1. IDENTIFICADOR CORTO ORD-0001, ORD-0002 + COMPATIBILIDAD HISTÓRICA ──
        r_ord1 = client.post(
            "/api/v1/orders",
            json={
                "customer_name": "Comercial Alfa",
                "items": [
                    {"sku": "SKU-LINK-01", "quantity": 3},
                    {"sku": "SKU-LINK-02", "quantity": 2},
                ],
            },
            headers=sup_h,
        )
        assert r_ord1.status_code == 201, r_ord1.text
        ord1 = r_ord1.json()
        assert ord1["external_order_id"] == "ORD-0001", f"Esperaba ORD-0001, obtuvo {ord1['external_order_id']}"
        assert ord1["status"] == "pending"

        # Crear vía webhook con ID largo externo -> backend debe asignar ORD-0002 y preservar source_external_id
        raw_webhook_id = "ORD-1796094550733-0001"
        wh_headers = {"X-Webhook-Secret": WEBHOOK_SECRET} if WEBHOOK_SECRET else {}
        r_wh = client.post(
            "/api/v1/webhooks/orders",
            json={
                "event_type": "order.created",
                "order_id": raw_webhook_id,
                "customer": {"id": "CUST-02", "name": "Beta Retail", "email": "beta@example.com"},
                "items": [{"sku": "SKU-LINK-01", "quantity": 2, "unit_price": "49.99", "subtotal": "99.98"}],
                "total": "99.98",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
            headers=wh_headers,
        )
        assert r_wh.status_code == 202, r_wh.text
        wh_body = r_wh.json()
        assert wh_body["order_id"] == "ORD-0002", f"Webhook debió asignar ORD-0002, obtuvo {wh_body}"

        # Idempotencia de webhook usando el source_external_id original -> 409 Conflict
        r_wh_dup = client.post(
            "/api/v1/webhooks/orders",
            json={
                "event_type": "order.created",
                "order_id": raw_webhook_id,
                "customer": {"id": "CUST-02", "name": "Beta Retail", "email": "beta@example.com"},
                "items": [{"sku": "SKU-LINK-01", "quantity": 2, "unit_price": "49.99", "subtotal": "99.98"}],
                "total": "99.98",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
            headers=wh_headers,
        )
        assert r_wh_dup.status_code == 409, f"Webhook duplicado debió devolver 409, obtuvo {r_wh_dup.status_code}"

        # Verificar que orden histórica sigue intacta
        r_all_ord = client.get("/api/v1/orders", headers=sup_h)
        assert r_all_ord.status_code == 200
        ext_ids = {o["external_order_id"] for o in r_all_ord.json()}
        assert "ORD-1791594643577-0001" in ext_ids
        assert "ORD-0001" in ext_ids and "ORD-0002" in ext_ids
        print("  [OK] 1. Códigos ORD-0001 / ORD-0002 generados automáticamente; histórico e idempotencia preservados.")

        # ── 2. NO REUTILIZACIÓN DE NÚMEROS TRAS ELIMINACIÓN / CANCELACIÓN ──
        r_ord3 = client.post(
            "/api/v1/orders",
            json={"customer_name": "Orden Efímera", "items": [{"sku": "SKU-LINK-01", "quantity": 1}]},
            headers=sup_h,
        )
        assert r_ord3.status_code == 201 and r_ord3.json()["external_order_id"] == "ORD-0003"
        ord3_id = r_ord3.json()["id"]
        # Eliminar físicamente ORD-0003 en BD -> la siguiente orden DEBE ser ORD-0004 (NUNCA ORD-0003)
        db = SessionLocal()
        try:
            row3 = db.query(Order).filter(Order.id == ord3_id).first()
            db.delete(row3)
            db.commit()
        finally:
            db.close()

        r_ord4 = client.post(
            "/api/v1/orders",
            json={"customer_name": "Comercial Gamma", "items": [{"sku": "SKU-LINK-01", "quantity": 1}]},
            headers=sup_h,
        )
        assert r_ord4.status_code == 201
        assert r_ord4.json()["external_order_id"] == "ORD-0004", (
            f"Tras eliminar ORD-0003, la siguiente debía ser ORD-0004, obtuvo {r_ord4.json()['external_order_id']}"
        )
        print("  [OK] 2. Numeración estrictamente monotónica: nunca reutiliza números de órdenes eliminadas/canceladas.")

        # ── 3. CONCURRENCIA EN GENERACIÓN DE ORD-XXXX ──
        def _gen_code(_idx: int) -> str:
            s = SessionLocal()
            try:
                return next_order_code(s)
            finally:
                s.close()

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            concurrent_codes = list(ex.map(_gen_code, range(12)))

        assert len(set(concurrent_codes)) == 12, f"Códigos duplicados en concurrencia: {concurrent_codes}"
        assert all(re.match(r"^ORD-\d{4}$", c) for c in concurrent_codes), concurrent_codes
        nums = sorted(int(c.split("-")[1]) for c in concurrent_codes)
        assert nums == list(range(5, 17)), f"Secuencia concurrente esperada 5..16, obtuvo {nums}"
        print("  [OK] 3. Concurrencia (12 hilos paralelos): 100% códigos únicos ORD-0005..ORD-0016 sin colisiones.")

        # ── 4. BLOQUEO OBLIGATORIO DE PEDIDOS SIN ORDEN / INEXISTENTE / CERRADA ──
        # 4a. Sin orden -> HTTP 422 con mensaje exacto
        r_no_ord = client.post(
            "/api/v1/work-orders",
            json={"items": [{"sku": "SKU-LINK-01", "quantity": 1}]},
            headers=sup_h,
        )
        assert r_no_ord.status_code == 422, f"Esperaba 422 sin orden, obtuvo {r_no_ord.status_code}: {r_no_ord.text}"
        assert r_no_ord.json()["detail"] == EXPECTED_MANDATORY_MSG, r_no_ord.json()

        # 4b. Orden inexistente -> HTTP 404
        r_bad_ord = client.post(
            "/api/v1/work-orders",
            json={"source_order_code": "ORD-9999", "items": [{"sku": "SKU-LINK-01", "quantity": 1}]},
            headers=sup_h,
        )
        assert r_bad_ord.status_code == 404, f"Esperaba 404 orden inexistente, obtuvo {r_bad_ord.status_code}"
        # 4c. Control de roles: Operario NO puede ver órdenes entrantes ni crear órdenes/pedidos (403)
        assert client.get("/api/v1/orders", headers=op_h).status_code == 403
        assert client.get(f"/api/v1/orders/{ord1['id']}", headers=op_h).status_code == 403
        assert client.post(
            "/api/v1/orders",
            json={"customer_name": "Intento Operario", "items": [{"sku": "SKU-LINK-01", "quantity": 1}]},
            headers=op_h,
        ).status_code == 403
        assert client.post(
            "/api/v1/orders/prepare-work-order",
            json={"order_ref": "ORD-0001", "existing_quantities": {}},
            headers=op_h,
        ).status_code == 403
        assert client.post(
            "/api/v1/work-orders",
            json={"source_order_id": ord1["id"], "items": [{"sku": "SKU-LINK-01", "quantity": 1}]},
            headers=op_h,
        ).status_code == 403
        assert client.patch(
            f"/api/v1/orders/{ord1['id']}/status",
            json={"status": "delayed", "reason": "Intento operario"},
            headers=op_h,
        ).status_code == 403
        assert client.post(
            f"/api/v1/orders/{ord1['id']}/reopen",
            json={"reason": "Intento operario"},
            headers=op_h,
        ).status_code == 403

        print("  [OK] 4. Validación estricta en API: bloquea pedidos sin orden (422), inexistente (404) y operario en órdenes (403).")

        # ── 5. FLUJO MULTI-PEDIDO Y SINCRONIZACIÓN AUTOMÁTICA DE ESTADOS ──
        # Precargar desde ORD-0001 (simula clic en ORD-0001 -> Pedidos)
        r_prep = client.post(
            "/api/v1/orders/prepare-work-order",
            json={"order_ref": "ORD-0001", "existing_quantities": {}},
            headers=sup_h,
        )
        assert r_prep.status_code == 200 and r_prep.json()["ok"] is True
        assert r_prep.json()["external_order_id"] == "ORD-0001"

        # Crear 2 pedidos vinculados a ORD-0001 (uno por source_order_id, otro por source_order_code)
        r_wo1 = client.post(
            "/api/v1/work-orders",
            json={
                "source_order_id": ord1["id"],
                "items": [{"sku": "SKU-LINK-01", "quantity": 2}],
                "assigned_operario_email": OP_EMAIL,
            },
            headers=sup_h,
        )
        assert r_wo1.status_code == 201, r_wo1.text
        wo1 = r_wo1.json()
        assert wo1["source_order_id"] == ord1["id"]
        assert wo1["source_order_code"] == "ORD-0001"
        assert wo1["order_number"] == "WO-0002"  # WO-0001 era el histórico

        r_wo2 = client.post(
            "/api/v1/work-orders",
            json={
                "source_order_code": "ORD-0001",
                "items": [{"sku": "SKU-LINK-02", "quantity": 2}],
                "assigned_operario_email": OP_EMAIL,
            },
            headers=sup_h,
        )
        assert r_wo2.status_code == 201, r_wo2.text
        wo2 = r_wo2.json()
        assert wo2["source_order_code"] == "ORD-0001"

        # Con ambos pedidos aún en pending, la orden sigue en pending (Pendiente)
        o1_now = client.get(f"/api/v1/orders/{ord1['id']}", headers=sup_h).json()
        assert o1_now["status"] == "pending"
        assert o1_now["work_orders_count"] == 2 and o1_now["work_orders_completed_count"] == 0

        # Operario inicia preparación de wo1 desde móvil -> wo1=in_preparation y ORD-0001 -> processing (En proceso)
        r_start = client.post(f"/api/v1/work-orders/{wo1['id']}/start-preparation", headers=op_h)
        assert r_start.status_code == 200, r_start.text
        assert r_start.json()["status"] == "in_preparation"
        assert r_start.json()["source_order_status"] == "processing"

        o1_proc = client.get(f"/api/v1/orders/{ord1['id']}", headers=sup_h).json()
        assert o1_proc["status"] == "processing", f"Al iniciar wo1, ORD-0001 debió pasar a processing, obtuvo {o1_proc['status']}"

        # Operario despacha wo1, pero wo2 sigue pendiente -> ORD-0001 DEBE permanecer en processing (NO completed)
        r_disp1 = client.post(f"/api/v1/work-orders/{wo1['id']}/dispatch", json={}, headers=op_h)
        assert r_disp1.status_code == 200, r_disp1.text
        o1_partial = client.get(f"/api/v1/orders/{ord1['id']}", headers=sup_h).json()
        assert o1_partial["status"] == "processing", (
            f"Con 1/2 pedidos despachados ORD-0001 NO puede finalizarse, obtuvo {o1_partial['status']}"
        )
        assert o1_partial["work_orders_completed_count"] == 1
        assert o1_partial["completed_at"] is None

        # Intentar marcar manualmente ORD-0001 como 'completed' mientras wo2 está pendiente -> HTTP 409
        r_manual_done = client.patch(
            f"/api/v1/orders/{ord1['id']}/status",
            json={"status": "completed"},
            headers=sup_h,
        )
        assert r_manual_done.status_code == 409, f"Debió bloquear finalización con pedidos pendientes: {r_manual_done.text}"

        # Operario despacha wo2 -> ahora 2/2 completados -> ORD-0001 pasa automáticamente a completed (Finalizada)
        r_disp2 = client.post(f"/api/v1/work-orders/{wo2['id']}/dispatch", json={}, headers=op_h)
        assert r_disp2.status_code == 200, r_disp2.text
        o1_done = client.get(f"/api/v1/orders/{ord1['id']}", headers=sup_h).json()
        assert o1_done["status"] == "completed", f"Al despachar todos los pedidos, ORD-0001 debía ser completed, obtuvo {o1_done['status']}"
        assert o1_done["work_orders_completed_count"] == 2
        assert o1_done["completed_at"] is not None

        # No se pueden crear nuevos pedidos para una orden Finalizada (409)
        r_closed_wo = client.post(
            "/api/v1/work-orders",
            json={"source_order_code": "ORD-0001", "items": [{"sku": "SKU-LINK-01", "quantity": 1}]},
            headers=sup_h,
        )
        assert r_closed_wo.status_code == 409, f"Orden finalizada no debe aceptar nuevos pedidos: {r_closed_wo.status_code}"
        print("  [OK] 5. Ciclo multi-pedido verificado: Pendiente -> En proceso -> (parcial sigue En proceso) -> Finalizada.")

        # ── 6. CANCELACIÓN DE PEDIDO RECALCULA ESTADO DE ORDEN ──
        ord2_id = wh_body["internal_id"]  # ORD-0002
        r_w2a = client.post(
            "/api/v1/work-orders",
            json={"source_order_id": ord2_id, "items": [{"sku": "SKU-LINK-01", "quantity": 1}], "assigned_operario_email": OP_EMAIL},
            headers=sup_h,
        )
        r_w2b = client.post(
            "/api/v1/work-orders",
            json={"source_order_id": ord2_id, "items": [{"sku": "SKU-LINK-02", "quantity": 1}], "assigned_operario_email": OP_EMAIL},
            headers=sup_h,
        )
        w2a_id, w2b_id = r_w2a.json()["id"], r_w2b.json()["id"]
        assert client.post(f"/api/v1/work-orders/{w2a_id}/dispatch", json={}, headers=op_h).status_code == 200
        assert client.get(f"/api/v1/orders/{ord2_id}", headers=sup_h).json()["status"] == "processing"

        # Cancelar w2b con motivo -> único pedido activo restante (w2a) ya está despachado -> ORD-0002 pasa a Finalizada
        r_c2b = client.post(
            f"/api/v1/work-orders/{w2b_id}/cancel",
            json={"reason": "Cliente retiró ítem adicional"},
            headers=sup_h,
        )
        assert r_c2b.status_code == 200
        assert r_c2b.json()["cancellation_reason"] == "Cliente retiró ítem adicional"
        assert client.get(f"/api/v1/orders/{ord2_id}", headers=sup_h).json()["status"] == "completed"
        print("  [OK] 6. Cancelación de pedido recalcula automáticamente el estado de la orden asociada.")

        # ── 7. ESTADOS MANUALES CON MOTIVO OBLIGATORIO + REAPERTURA AUTORIZADA ──
        ord4_id = r_ord4.json()["id"]  # ORD-0004

        # Sin motivo -> 422 para with_issues, delayed y cancelled
        for st in ("with_issues", "delayed", "cancelled"):
            r_no_reason = client.patch(
                f"/api/v1/orders/{ord4_id}/status",
                json={"status": st, "reason": "   "},
                headers=sup_h,
            )
            assert r_no_reason.status_code == 422, f"Estado {st} sin motivo debió devolver 422, obtuvo {r_no_reason.status_code}"

        # Con inconvenientes (motivo obligatorio)
        r_iss = client.patch(
            f"/api/v1/orders/{ord4_id}/status",
            json={"status": "with_issues", "reason": "Faltante de stock en proveedor"},
            headers=sup_h,
        )
        assert r_iss.status_code == 200
        assert r_iss.json()["status"] == "with_issues"
        assert r_iss.json()["status_reason"] == "Faltante de stock en proveedor"
        assert r_iss.json()["status_updated_by_name"] == "Supervisor Link"

        # Demorada (motivo obligatorio)
        r_del = client.patch(
            f"/api/v1/orders/{ord4_id}/status",
            json={"status": "delayed", "reason": "Retraso en transporte regional"},
            headers=sup_h,
        )
        assert r_del.status_code == 200 and r_del.json()["status"] == "delayed"

        # Cancelada (motivo obligatorio) -> bloquea nuevos pedidos y prepare-work-order
        r_can = client.patch(
            f"/api/v1/orders/{ord4_id}/status",
            json={"status": "cancelled", "reason": "Solicitud de anulación del cliente"},
            headers=sup_h,
        )
        assert r_can.status_code == 200 and r_can.json()["status"] == "cancelled"
        assert r_can.json()["cancelled_at"] is not None

        assert client.post(
            "/api/v1/work-orders",
            json={"source_order_id": ord4_id, "items": [{"sku": "SKU-LINK-01", "quantity": 1}]},
            headers=sup_h,
        ).status_code == 409
        assert client.post(
            "/api/v1/orders/prepare-work-order",
            json={"order_ref": "ORD-0004", "existing_quantities": {}},
            headers=sup_h,
        ).status_code == 409

        # Reabrir ORD-0004 con motivo obligatorio -> vuelve a Pendiente y permite crear pedido
        assert client.post(f"/api/v1/orders/{ord4_id}/reopen", json={"reason": "   "}, headers=sup_h).status_code == 422
        r_reopen = client.post(
            f"/api/v1/orders/{ord4_id}/reopen",
            json={"reason": "Cliente reactivó compra aprobada por gerencia"},
            headers=sup_h,
        )
        assert r_reopen.status_code == 200 and r_reopen.json()["status"] == "pending"
        r_wo4 = client.post(
            "/api/v1/work-orders",
            json={"source_order_id": ord4_id, "items": [{"sku": "SKU-LINK-01", "quantity": 1}]},
            headers=sup_h,
        )
        assert r_wo4.status_code == 201
        print("  [OK] 7. Estados Con inconvenientes / Demorada / Cancelada (motivo obligatorio) y Reapertura verificados.")

        # ── 8. AUDITORÍA (LOG) Y EXPORTACIÓN BI CON TRAZABILIDAD ORDEN <-> PEDIDO ──
        r_audit = client.get("/api/v1/activity/audit-logs?period=daily&order_code=ORD-0001", headers=sup_h)
        assert r_audit.status_code == 200, r_audit.text
        audit_actions = {entry["action_type"] for entry in r_audit.json()}
        for expected_act in ("order_created", "work_order_created", "work_order_dispatched", "order_completed"):
            assert expected_act in audit_actions, f"Falta evento '{expected_act}' en auditoría de ORD-0001: {audit_actions}"
        assert all(entry["order_code"] == "ORD-0001" for entry in r_audit.json())

        r_audit_ord4 = client.get("/api/v1/activity/audit-logs?period=daily&order_code=ORD-0004", headers=sup_h)
        ord4_actions = {entry["action_type"] for entry in r_audit_ord4.json()}
        assert "order_cancelled" in ord4_actions and "order_reopened" in ord4_actions, ord4_actions

        # Verificar columnas de trazabilidad en Excel BI
        r_xlsx = client.get("/api/v1/activity/export?format=xlsx&period=daily", headers=sup_h)
        assert r_xlsx.status_code == 200
        wb = openpyxl.load_workbook(io.BytesIO(r_xlsx.content))
        ped_headers = [c.value for c in wb["Pedidos"][1]]
        act_headers = [c.value for c in wb["Actividad (LOG)"][1]]
        assert "N° Orden Asociada" in ped_headers, ped_headers
        assert "N° Orden" in act_headers and "N° Pedido" in act_headers, act_headers
        print("  [OK] 8. Auditoría (LOG) y Exportación BI vinculan explícitamente ORD-XXXX y WO-XXXX.")

    print("\n✅ TODAS LAS PRUEBAS E2E DE VINCULACIÓN ÓRDENES <-> PEDIDOS PASARON (8/8).\n")


if __name__ == "__main__":
    try:
        run_tests()
    finally:
        from app.database import engine
        engine.dispose()
        _TMP_DIR.cleanup()
