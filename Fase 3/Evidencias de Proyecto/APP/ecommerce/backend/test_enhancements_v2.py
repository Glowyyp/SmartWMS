"""
test_enhancements_v2.py — Pruebas automatizadas end-to-end para las mejoras de:
  1. Productividad por usuario (Operario y Supervisor) y filtros por período (Diario/Semanal/Mensual/Anual).
  2. Registro de auditoría permanente (LOG) para acciones críticas del sistema.
  3. Demanda de productos (más/menos solicitados, unidades vs pedidos, % participación, evolución,
     exclusión de cancelados/pendientes y preservación del nombre histórico tras renombrar producto).
  4. Bloqueo de edición directa del stock físico en PUT /api/v1/inventory/{id}.
  5. Flujo controlado "Restar stock" (validaciones >0, <=disponible, motivo obligatorio, idempotencia
     anti-duplicados, actualización de stock/estado y creación automática del LOG exacto).
  6. Exportación BI Excel (.xlsx) y CSV (UTF-8 BOM / ZIP) exclusiva para rol Supervisor
     (HTTP 200 para Supervisor, HTTP 403 para Operario y Admin) verificando todas las hojas con openpyxl.
"""

from __future__ import annotations

import io
import os
import sys
import zipfile
from datetime import datetime, timedelta, timezone

import openpyxl
import pyotp
from fastapi.testclient import TestClient

cur_dir = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, cur_dir)

from app.main import app  # noqa: E402
from app.database import SessionLocal, create_tables  # noqa: E402
from app.models.audit_log import AuditLog  # noqa: E402
from app.models.inventory import ProductInventory  # noqa: E402
from app.models.order import Order  # noqa: E402
from app.models.stock_adjustment import InventoryStockAdjustment  # noqa: E402
from app.models.user import User  # noqa: E402
from app.models.user_session import UserSession  # noqa: E402
from app.models.work_order import WorkOrder, WorkOrderItem  # noqa: E402
from app.core.security import hash_password  # noqa: E402

ADMIN_EMAIL = "test_v2_admin@smartwms.com"
SUP_EMAIL = "test_v2_sup@smartwms.com"
OP1_EMAIL = "test_v2_op1@smartwms.com"
OP2_EMAIL = "test_v2_op2@smartwms.com"
TEST_PASS = "TestV2Pass123!"

SKUS = [
    "SKU-V2-ARROZ",
    "SKU-V2-ACEITE",
    "SKU-V2-AZUCAR",
    "SKU-V2-CANCEL",
]


def _ensure_user(db, email: str, full_name: str, role: str) -> User:
    u = db.query(User).filter(User.email == email).first()
    if not u:
        u = User(
            email=email,
            full_name=full_name,
            hashed_password=hash_password(TEST_PASS),
            role=role,
            is_active=True,
            mfa_enabled=False,
        )
        db.add(u)
        db.flush()
    else:
        u.full_name = full_name
        u.hashed_password = hash_password(TEST_PASS)
        u.role = role
        u.is_active = True
        u.mfa_enabled = False
    db.query(UserSession).filter(UserSession.user_id == u.id).delete()
    return u


def _cleanup():
    db = SessionLocal()
    try:
        wo_ids = [
            r[0]
            for r in db.query(WorkOrderItem.work_order_id)
            .filter(WorkOrderItem.sku.in_(SKUS))
            .distinct()
            .all()
        ]
        if wo_ids:
            db.query(WorkOrder).filter(WorkOrder.id.in_(wo_ids)).delete(synchronize_session=False)
        db.query(Order).filter(Order.customer_email == "test_v2_order@smartwms.com").delete(synchronize_session=False)
        db.query(InventoryStockAdjustment).filter(InventoryStockAdjustment.sku.in_(SKUS)).delete(synchronize_session=False)
        db.query(ProductInventory).filter(ProductInventory.sku.in_(SKUS)).delete(synchronize_session=False)
        emails = [ADMIN_EMAIL, SUP_EMAIL, OP1_EMAIL, OP2_EMAIL]
        users = db.query(User).filter(User.email.in_(emails)).all()
        user_ids = [u.id for u in users]
        if user_ids:
            db.query(AuditLog).filter(AuditLog.user_id.in_(user_ids)).delete(synchronize_session=False)
            db.query(UserSession).filter(UserSession.user_id.in_(user_ids)).delete(synchronize_session=False)
        for u in users:
            db.delete(u)
        db.commit()
    finally:
        db.close()


def _login(client: TestClient, email: str, client_type: str = "web") -> str:
    headers = {"X-Client-Type": client_type}
    r = client.post("/api/auth/login", data={"username": email, "password": TEST_PASS}, headers=headers)
    assert r.status_code == 200, f"Login falló para {email}: {r.text}"
    body = r.json()
    if body.get("access_token"):
        return body["access_token"]

    mfa_token = body["mfa_token"]
    r_setup = client.post("/api/auth/mfa/setup", headers={**headers, "Authorization": f"Bearer {mfa_token}"})
    assert r_setup.status_code == 200, f"MFA setup falló: {r_setup.text}"
    code = pyotp.TOTP(r_setup.json()["secret"]).now()
    r_act = client.post("/api/auth/mfa/activate", json={"code": code, "mfa_token": mfa_token}, headers=headers)
    assert r_act.status_code == 200, f"MFA activate falló: {r_act.text}"
    return r_act.json()["access_token"]


def run_tests():
    print("\n" + "=" * 74)
    print(" SUITE V2: PRODUCTIVIDAD + LOG + DEMANDA + CONTROL STOCK + EXPORT BI")
    print("=" * 74)

    create_tables()
    _cleanup()

    db = SessionLocal()
    try:
        admin_u = _ensure_user(db, ADMIN_EMAIL, "Admin V2", "admin")
        sup_u = _ensure_user(db, SUP_EMAIL, "Laura Gómez", "supervisor")
        op1_u = _ensure_user(db, OP1_EMAIL, "Juan Pérez", "operario")
        op2_u = _ensure_user(db, OP2_EMAIL, "Carlos Díaz", "operario")
        db.commit()
        sup_id, op1_id, op2_id = sup_u.id, op1_u.id, op2_u.id
    finally:
        db.close()

    try:
        with TestClient(app) as client:
            admin_h = {"Authorization": f"Bearer {_login(client, ADMIN_EMAIL, 'web')}", "X-Client-Type": "web"}
            sup_h = {"Authorization": f"Bearer {_login(client, SUP_EMAIL, 'web')}", "X-Client-Type": "web"}
            op1_h = {"Authorization": f"Bearer {_login(client, OP1_EMAIL, 'mobile')}", "X-Client-Type": "mobile"}
            op2_h = {"Authorization": f"Bearer {_login(client, OP2_EMAIL, 'mobile')}", "X-Client-Type": "mobile"}

            # 1. Crear productos de prueba
            products_spec = [
                ("SKU-V2-ARROZ", "Arroz", 50, 10),
                ("SKU-V2-ACEITE", "Aceite Vegetal", 40, 8),
                ("SKU-V2-AZUCAR", "Azúcar Refinada", 30, 5),
                ("SKU-V2-CANCEL", "Producto Cancelado", 25, 5),
            ]
            prod_ids: dict[str, int] = {}
            for sku, name, stock, rp in products_spec:
                r = client.post(
                    "/api/v1/inventory",
                    json={"sku": sku, "product_name": name, "stock_quantity": stock, "unit_price": 12.5, "reorder_point": rp},
                    headers=sup_h,
                )
                assert r.status_code == 201, f"Error creando {sku}: {r.text}"
                prod_ids[sku] = r.json()["id"]

            arroz_id = prod_ids["SKU-V2-ARROZ"]

            # ── 2. BLOQUEO DE EDICIÓN DIRECTA DEL STOCK FÍSICO (Sección 2.1) ──
            r_block = client.put(
                f"/api/v1/inventory/{arroz_id}",
                json={"stock_quantity": 999, "product_name": "Arroz"},
                headers=sup_h,
            )
            assert r_block.status_code == 400, f"Debe bloquear edición directa de stock_quantity, obtuvo {r_block.status_code}: {r_block.text}"

            # Editar otros campos (sin cambiar stock_quantity) debe seguir funcionando OK
            r_ok_edit = client.put(
                f"/api/v1/inventory/{arroz_id}",
                json={"unit_price": 14.0, "reorder_point": 10},
                headers=sup_h,
            )
            assert r_ok_edit.status_code == 200, f"Edición de precio falló: {r_ok_edit.text}"
            assert r_ok_edit.json()["stock_quantity"] == 50
            print("  [OK] 1. Edición directa de stock físico bloqueada (HTTP 400); demás campos editables.")

            # ── 3. RESTAR STOCK: VALIDACIONES, IDEMPOTENCIA Y LOG EXACTO (Secciones 2.2 - 2.4) ──
            # 3a. Cantidad <= 0 rechazada
            assert client.post(
                f"/api/v1/inventory/{arroz_id}/deduct-stock",
                json={"quantity": 0, "reason_category": "Producto dañado"},
                headers=op1_h,
            ).status_code == 422

            # 3b. Cantidad > stock disponible rechazada
            assert client.post(
                f"/api/v1/inventory/{arroz_id}/deduct-stock",
                json={"quantity": 51, "reason_category": "Producto dañado"},
                headers=op1_h,
            ).status_code == 409

            # 3c. Motivo vacío o 'Retiro por otro motivo' sin detalle rechazado
            assert client.post(
                f"/api/v1/inventory/{arroz_id}/deduct-stock",
                json={"quantity": 2, "reason_category": "   "},
                headers=op1_h,
            ).status_code == 422
            assert client.post(
                f"/api/v1/inventory/{arroz_id}/deduct-stock",
                json={"quantity": 2, "reason_category": "Retiro por otro motivo", "reason_detail": "  "},
                headers=op1_h,
            ).status_code == 422

            # 3d. Operación válida ejecutada por Operario Juan Pérez con clave de idempotencia
            idem_key = "test-v2-idem-arroz-001"
            r_deduct = client.post(
                f"/api/v1/inventory/{arroz_id}/deduct-stock",
                json={"quantity": 5, "reason_category": "Producto dañado", "idempotency_key": idem_key},
                headers=op1_h,
            )
            assert r_deduct.status_code == 200, f"Restar stock falló: {r_deduct.text}"
            ded_body = r_deduct.json()
            assert ded_body["product"]["stock_quantity"] == 45
            assert ded_body["adjustment"]["previous_stock"] == 50
            assert ded_body["adjustment"]["resulting_stock"] == 45
            expected_log = (
                "El usuario Juan Pérez (Operario) retiró 5 unidades del producto Arroz. "
                "Stock anterior: 50. Stock actual: 45. Motivo: Producto dañado."
            )
            assert ded_body["message"] == expected_log, f"Mensaje LOG inesperado: {ded_body['message']}"

            # 3e. Repetición con misma idempotency_key debe rechazarse (anti-duplicados)
            r_dup = client.post(
                f"/api/v1/inventory/{arroz_id}/deduct-stock",
                json={"quantity": 5, "reason_category": "Producto dañado", "idempotency_key": idem_key},
                headers=op1_h,
            )
            assert r_dup.status_code == 409, f"Esperaba 409 por duplicado, obtuvo {r_dup.status_code}"

            # 3f. Verificar LOG inmutable en /api/v1/activity/audit-logs
            r_logs = client.get("/api/v1/activity/audit-logs?period=daily&action_type=stock_deduction", headers=sup_h)
            assert r_logs.status_code == 200
            logs_list = r_logs.json()
            assert any(l["description"] == expected_log and l["quantity_delta"] == -5 for l in logs_list), (
                f"No se encontró el LOG de baja de stock en audit-logs: {logs_list}"
            )
            print("  [OK] 2. Restar stock valida cantidad/motivo/idempotencia, descuenta stock y registra LOG exacto.")

            # ── 4. PEDIDOS COMPLETADOS, PRODUCTIVIDAD Y DEMANDA HISTÓRICA (Secciones 1.1, 1.2, 1.4) ──
            # Crear órdenes reales asociadas (vinculación obligatoria)
            def _make_v2_order(sku: str, qty: int) -> int:
                ro = client.post(
                    "/api/v1/orders",
                    json={
                        "customer_name": "Cliente Test V2",
                        "customer_email": "test_v2_order@smartwms.com",
                        "items": [{"sku": sku, "quantity": qty}],
                    },
                    headers=sup_h,
                )
                assert ro.status_code == 201, ro.text
                return ro.json()["id"]

            v2_ord1 = _make_v2_order("SKU-V2-ARROZ", 10)
            v2_ord2 = _make_v2_order("SKU-V2-ARROZ", 5)
            v2_ord3 = _make_v2_order("SKU-V2-ACEITE", 6)
            v2_ord4 = _make_v2_order("SKU-V2-CANCEL", 20)

            # Pedido 1: Op1 despacha Arroz (10) + Aceite (4) -> 10 min de preparación
            r_wo1 = client.post(
                "/api/v1/work-orders",
                json={
                    "source_order_id": v2_ord1,
                    "items": [
                        {"sku": "SKU-V2-ARROZ", "quantity": 10},
                        {"sku": "SKU-V2-ACEITE", "quantity": 4},
                    ],
                    "assigned_operario_id": op1_id,
                },
                headers=sup_h,
            )
            assert r_wo1.status_code == 201, r_wo1.text
            wo1_id = r_wo1.json()["id"]
            assert client.post(f"/api/v1/work-orders/{wo1_id}/dispatch", json={}, headers=op1_h).status_code == 200

            # Pedido 2: Op1 despacha Arroz (5) + Azúcar (2) -> 20 min de preparación
            r_wo2 = client.post(
                "/api/v1/work-orders",
                json={
                    "source_order_id": v2_ord2,
                    "items": [
                        {"sku": "SKU-V2-ARROZ", "quantity": 5},
                        {"sku": "SKU-V2-AZUCAR", "quantity": 2},
                    ],
                    "assigned_operario_id": op1_id,
                },
                headers=sup_h,
            )
            assert r_wo2.status_code == 201
            wo2_id = r_wo2.json()["id"]
            assert client.post(f"/api/v1/work-orders/{wo2_id}/dispatch", json={}, headers=op1_h).status_code == 200

            # Pedido 3: Supervisor Laura Gómez completa un pedido con Aceite (6) -> 5 min de preparación
            r_wo3 = client.post(
                "/api/v1/work-orders",
                json={"source_order_id": v2_ord3, "items": [{"sku": "SKU-V2-ACEITE", "quantity": 6}]},
                headers=sup_h,
            )
            assert r_wo3.status_code == 201
            wo3_id = r_wo3.json()["id"]
            assert client.put(f"/api/v1/work-orders/{wo3_id}", json={"status": "dispatched"}, headers=sup_h).status_code == 200

            # Pedido 4: Pedido CANCELADO con SKU-V2-CANCEL (20 uds) -> NUNCA debe contarse en productividad ni demanda
            r_wo4 = client.post(
                "/api/v1/work-orders",
                json={"source_order_id": v2_ord4, "items": [{"sku": "SKU-V2-CANCEL", "quantity": 20}], "assigned_operario_id": op2_id},
                headers=sup_h,
            )
            assert r_wo4.status_code == 201
            wo4_id = r_wo4.json()["id"]
            assert client.post(f"/api/v1/work-orders/{wo4_id}/cancel", headers=sup_h).status_code == 200

            # Ajustar timestamps exactos para probar duración de preparación (600s, 1200s, 300s) y períodos (hoy vs hace 15 días)
            now_utc = datetime.now(timezone.utc)
            db = SessionLocal()
            try:
                w1 = db.query(WorkOrder).filter(WorkOrder.id == wo1_id).first()
                w1.created_at = now_utc - timedelta(minutes=15)
                w1.dispatched_at = now_utc - timedelta(minutes=5)  # 600s prep (hoy)

                w2 = db.query(WorkOrder).filter(WorkOrder.id == wo2_id).first()
                w2.created_at = now_utc - timedelta(days=15, minutes=20)
                w2.dispatched_at = now_utc - timedelta(days=15)  # 1200s prep (dentro de Mensual, fuera de Semanal/Diario)

                w3 = db.query(WorkOrder).filter(WorkOrder.id == wo3_id).first()
                w3.created_at = now_utc - timedelta(minutes=8)
                w3.dispatched_at = now_utc - timedelta(minutes=3)  # 300s prep (hoy)
                db.commit()
            finally:
                db.close()

            # Renombrar 'Arroz' -> 'Arroz Grano Largo Renovado' en inventario para probar conservación del nombre histórico
            r_rename = client.put(
                f"/api/v1/inventory/{arroz_id}",
                json={"product_name": "Arroz Grano Largo Renovado"},
                headers=sup_h,
            )
            assert r_rename.status_code == 200

            # 4a. Consultar período Mensual (incluye w1, w2 y w3; excluye cancelado w4)
            r_month = client.get("/api/v1/activity/overview?period=monthly", headers=sup_h)
            assert r_month.status_code == 200, r_month.text
            ov_month = r_month.json()

            op1_m = next(u for u in ov_month["users"] if u["user_id"] == op1_id)
            sup_m = next(u for u in ov_month["users"] if u["user_id"] == sup_id)
            op2_m = next(u for u in ov_month["users"] if u["user_id"] == op2_id)

            assert op1_m["orders_completed_total"] == 2, f"Op1 total esperado 2, obtuvo {op1_m}"
            assert op1_m["orders_completed_period"] == 2
            assert 1790 <= op1_m["total_prep_seconds"] <= 1810, f"Op1 prep total ~1800s, obtuvo {op1_m['total_prep_seconds']}"
            assert 895 <= op1_m["avg_prep_seconds"] <= 905, f"Op1 prep avg ~900s, obtuvo {op1_m['avg_prep_seconds']}"

            assert sup_m["orders_completed_total"] == 1
            assert sup_m["orders_completed_period"] == 1
            assert 295 <= sup_m["avg_prep_seconds"] <= 305

            assert op2_m["orders_completed_total"] == 0, "Pedidos cancelados no deben acreditarse a op2"

            # 4b. Consultar período Diario (solo w1 y w3; excluye w2 de hace 15 días)
            r_daily = client.get("/api/v1/activity/overview?period=daily", headers=sup_h)
            assert r_daily.status_code == 200
            ov_daily = r_daily.json()
            op1_d = next(u for u in ov_daily["users"] if u["user_id"] == op1_id)
            assert op1_d["orders_completed_period"] == 1, f"En Diario op1 debe tener 1 pedido, obtuvo {op1_d['orders_completed_period']}"
            assert op1_d["orders_completed_total"] == 2, "Total histórico de op1 sigue siendo 2"
            assert 595 <= op1_d["avg_prep_seconds"] <= 605
            print("  [OK] 3. Métricas de productividad (Operario y Supervisor) y filtros Diario/Mensual exactos.")

            # 4c. Demanda de productos en período Mensual
            demand = ov_month["product_demand"]
            # Filtramos nuestros SKUs de prueba para no ser sensibles a pedidos previos en la BD local
            most_v2 = [i for i in demand["most_requested"] if i["sku"] in SKUS]
            least_v2 = [i for i in demand["least_requested"] if i["sku"] in SKUS]

            # SKU-V2-CANCEL NO debe aparecer nunca
            assert all(i["sku"] != "SKU-V2-CANCEL" for i in most_v2), "Pedido cancelado apareció en demanda!"
            assert [i["sku"] for i in most_v2] == ["SKU-V2-ARROZ", "SKU-V2-ACEITE", "SKU-V2-AZUCAR"], (
                f"Ranking DESC incorrecto: {most_v2}"
            )
            assert [i["sku"] for i in least_v2] == ["SKU-V2-AZUCAR", "SKU-V2-ACEITE", "SKU-V2-ARROZ"], (
                f"Ranking ASC incorrecto: {least_v2}"
            )
            arroz_d = most_v2[0]
            assert arroz_d["total_units"] == 15 and arroz_d["orders_count"] == 2
            assert arroz_d["product_name"] == "Arroz", (
                f"Debió conservar nombre histórico 'Arroz' tras renombrar en inventario, obtuvo '{arroz_d['product_name']}'"
            )
            assert arroz_d["product_id"] == arroz_id
            print("  [OK] 4. Demanda de productos: rankings DESC/ASC, unidades vs pedidos, exclusión de cancelados y nombre histórico.")

            # 4d. Validar que períodos weekly y annual responden 200 con buckets coherentes
            assert len(client.get("/api/v1/activity/overview?period=weekly", headers=sup_h).json()["daily_activity"]) == 7
            assert len(client.get("/api/v1/activity/overview?period=annual", headers=sup_h).json()["daily_activity"]) == 12
            assert len(ov_daily["daily_activity"]) == 12  # 12 bloques de 2h en Diario

            # Detalle individual del usuario incluye completed_orders y audit_logs
            r_det = client.get(f"/api/v1/activity/users/{op1_id}?period=monthly", headers=sup_h)
            assert r_det.status_code == 200
            det = r_det.json()
            assert len(det["completed_orders"]) == 2
            assert len(det["audit_logs"]) >= 1
            print("  [OK] 5. Períodos Diario/Semanal/Mensual/Anual y detalle individual con pedidos + auditoría OK.")

            # ── 5. EXPORTACIÓN BI — EXCLUSIVA SUPERVISOR (Secciones 3.1 - 3.4 & 1.5) ──
            # Operario -> 403 Forbidden
            assert client.get("/api/v1/activity/export?format=xlsx&period=monthly", headers=op1_h).status_code == 403
            assert client.get("/api/v1/activity/export?format=csv&period=monthly", headers=op1_h).status_code == 403
            # Admin -> 403 Forbidden (estrictamente exclusivo para Supervisor)
            assert client.get("/api/v1/activity/export?format=xlsx&period=monthly", headers=admin_h).status_code == 403
            assert client.get("/api/v1/activity/export?format=csv&period=monthly", headers=admin_h).status_code == 403

            # Supervisor -> 200 OK Excel (.xlsx) válido con todas las hojas requeridas
            r_xlsx = client.get("/api/v1/activity/export?format=xlsx&period=monthly", headers=sup_h)
            assert r_xlsx.status_code == 200, f"Export XLSX falló: {r_xlsx.text}"
            assert "spreadsheetml" in r_xlsx.headers.get("content-type", "")
            wb = openpyxl.load_workbook(io.BytesIO(r_xlsx.content))
            expected_sheets = {
                "Usuarios",
                "Pedidos",
                "Métricas de rendimiento",
                "Métricas de productos",
                "Actividad (LOG)",
                "Movimientos de inventario",
                "Demanda de productos",
                "Detalle demanda por pedido",
                "Sesiones históricas",
            }
            assert expected_sheets.issubset(set(wb.sheetnames)), f"Faltan hojas en Excel: {wb.sheetnames}"

            # Verificar contenido de la hoja Métricas de productos
            ws_prod = wb["Métricas de productos"]
            prod_headers = [cell.value for cell in ws_prod[1]]
            for col in ("SKU", "Stock Físico", "Stock Disponible", "Estado Stock", "Valorización Stock Físico", "Unidades Solicitadas (Período)", "Bajas de Stock (Período)", "Rotación Estimada (%)"):
                assert col in prod_headers, f"Falta columna '{col}' en Métricas de productos"
            prod_rows = [[c.value for c in row] for row in ws_prod.iter_rows(min_row=2)]
            arroz_metric_row = next((r for r in prod_rows if r[1] == "SKU-V2-ARROZ"), None)
            assert arroz_metric_row is not None, "SKU-V2-ARROZ debe aparecer en Métricas de productos"
            assert arroz_metric_row[4] == 30, f"Stock físico esperado 30 (50 - 5 baja - 15 pedidos), obtuvo {arroz_metric_row[4]}"
            assert arroz_metric_row[14] == 15, f"Unidades período esperadas 15, obtuvo {arroz_metric_row[14]}"
            assert arroz_metric_row[21] == 5, f"Bajas de stock período esperadas 5, obtuvo {arroz_metric_row[21]}"

            # Verificar Excel enfocado de productos (format=xlsx&dataset=productos) y CSV individual de productos
            r_prod_xlsx = client.get("/api/v1/activity/export?format=xlsx&period=monthly&dataset=productos", headers=sup_h)
            assert r_prod_xlsx.status_code == 200
            wb_prod = openpyxl.load_workbook(io.BytesIO(r_prod_xlsx.content))
            assert set(wb_prod.sheetnames) == {
                "Métricas de productos",
                "Demanda de productos",
                "Detalle demanda por pedido",
                "Movimientos de inventario",
            }, f"Hojas inesperadas en Excel de productos: {wb_prod.sheetnames}"

            r_prod_csv = client.get("/api/v1/activity/export?format=csv&period=monthly&dataset=productos", headers=sup_h)
            assert r_prod_csv.status_code == 200
            assert r_prod_csv.content.startswith(b"\xef\xbb\xbf")
            assert "SKU-V2-ARROZ" in r_prod_csv.content.decode("utf-8-sig")
            assert client.get("/api/v1/activity/export?format=csv&period=monthly&dataset=productos", headers=op1_h).status_code == 403

            # Verificar contenido de la hoja Demanda de productos
            ws_dem = wb["Demanda de productos"]
            dem_headers = [cell.value for cell in ws_dem[1]]
            assert "ID Producto" in dem_headers and "Nombre Producto" in dem_headers
            assert "Unidades Solicitadas" in dem_headers and "N° Pedidos Asociados" in dem_headers
            assert "Fecha de Solicitud" in dem_headers and "Período de Análisis" in dem_headers
            dem_rows = [[c.value for c in row] for row in ws_dem.iter_rows(min_row=2)]
            assert any(r[1] == "SKU-V2-ARROZ" and r[2] == "Arroz" and r[3] == 15 and r[4] == 2 for r in dem_rows), (
                f"Fila de demanda histórica de Arroz no encontrada en Excel: {dem_rows}"
            )
            assert all(r[1] != "SKU-V2-CANCEL" for r in dem_rows), "Cancelado no debe exportarse en Demanda"

            # Supervisor -> 200 OK CSV ZIP bundle (UTF-8 BOM)
            r_zip = client.get("/api/v1/activity/export?format=csv&period=monthly&dataset=all", headers=sup_h)
            assert r_zip.status_code == 200
            with zipfile.ZipFile(io.BytesIO(r_zip.content)) as zf:
                names = set(zf.namelist())
                assert "demanda_productos.csv" in names and "actividad_log.csv" in names and "metricas_rendimiento.csv" in names
                csv_bytes = zf.read("demanda_productos.csv")
                assert csv_bytes.startswith(b"\xef\xbb\xbf"), "CSV debe llevar BOM UTF-8 para Power BI"
                assert "SKU-V2-ARROZ" in csv_bytes.decode("utf-8-sig")

            # Supervisor -> 200 OK CSV individual de Demanda
            r_csv_single = client.get("/api/v1/activity/export?format=csv&period=monthly&dataset=demanda", headers=sup_h)
            assert r_csv_single.status_code == 200
            assert r_csv_single.content.startswith(b"\xef\xbb\xbf")
            assert "Arroz" in r_csv_single.content.decode("utf-8-sig")
            print("  [OK] 6. Exportación BI Excel (.xlsx) y CSV (UTF-8 BOM / ZIP) exclusiva Supervisor verificada.")

            # ── 6. ELIMINACIÓN DE PRODUCTOS POR SUPERVISOR (y bloqueo HTTP 403 a Operario) ──
            r_tmp = client.post(
                "/api/v1/inventory",
                json={"sku": "SKU-V2-DEL", "product_name": "Producto Temporal", "stock_quantity": 3, "unit_price": 5.0, "reorder_point": 1},
                headers=sup_h,
            )
            assert r_tmp.status_code == 201, r_tmp.text
            tmp_id = r_tmp.json()["id"]
            assert client.delete(f"/api/v1/inventory/{tmp_id}", headers=op1_h).status_code == 403
            r_del_sup = client.delete(f"/api/v1/inventory/{tmp_id}", headers=sup_h)
            assert r_del_sup.status_code == 204, f"Supervisor debe poder eliminar productos: {r_del_sup.text}"
            print("  [OK] 7. Eliminación de productos permitida para Supervisor (HTTP 204) y bloqueada para Operario (HTTP 403).")

        print("\n✅ TODAS LAS PRUEBAS V2 PASARON EXITOSAMENTE (6/6).\n")
    finally:
        _cleanup()


if __name__ == "__main__":
    run_tests()
