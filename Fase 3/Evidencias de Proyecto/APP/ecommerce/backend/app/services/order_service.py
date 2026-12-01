"""
services/order_service.py — Lógica de Negocio Transaccional para creación de Órdenes.

Flujo atómico de process_order():
  1. Verificar idempotencia por `source_external_id` / `external_order_id`
  2. Generar código corto secuencial único `ORD-XXXX` (seguro bajo concurrencia)
  3. Crear registro Order en estado inicial `pending` (Pendiente) + historial + AuditLog
  4. Validar existencia de cada SKU en ProductInventory y crear OrderItems (sin descontar stock)
  5. db.commit() → todo o nada
"""

from __future__ import annotations

import logging
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.audit import record_audit_log
from app.core.sequences import next_order_code
from app.models.inventory import ProductInventory
from app.models.order import Order
from app.models.order_item import OrderItem
from app.schemas.webhook import OrderWebhookPayload, WebhookResponse
from app.services.order_sync_service import record_order_status_history

logger = logging.getLogger(__name__)


# =============================================================================
# Excepciones de dominio
# =============================================================================

class OrderAlreadyExistsError(Exception):
    """Se lanza cuando ya existe una orden con el mismo identificador origen (duplicado)."""
    def __init__(self, order_id: str):
        super().__init__(f"La orden '{order_id}' ya fue procesada anteriormente.")
        self.order_id = order_id


class StockInsuficienteError(Exception):
    """Se lanza cuando un producto no tiene suficiente stock para cubrir la orden."""
    def __init__(self, sku: str, requested: int, available: int):
        super().__init__(
            f"Stock insuficiente para SKU '{sku}': "
            f"solicitado={requested}, disponible={available}"
        )
        self.sku = sku
        self.requested = requested
        self.available = available


class ProductoNoEncontradoError(Exception):
    """Se lanza cuando un SKU del webhook no existe en el inventario."""
    def __init__(self, sku: str):
        super().__init__(f"SKU '{sku}' no encontrado en el inventario.")
        self.sku = sku


# =============================================================================
# Servicio principal
# =============================================================================

def process_order(payload: OrderWebhookPayload, db: Session) -> WebhookResponse:
    """
    Procesa una orden recibida via webhook en una sola transacción atómica.
    Asigna automáticamente un código corto secuencial único (`ORD-0001`, `ORD-0002`, ...)
    conservando el identificador externo original en `source_external_id` para idempotencia.
    """
    raw_source_id = (payload.order_id or "").strip()

    # Paso 1: Idempotencia — verificar duplicados por source_external_id o external_order_id
    existing = db.execute(
        select(Order).where(
            or_(
                Order.source_external_id == raw_source_id,
                Order.external_order_id == raw_source_id,
            )
        )
    ).scalar_one_or_none()

    if existing:
        logger.warning(
            "Orden duplicada recibida: source_id=%s code=%s internal_id=%s",
            raw_source_id, existing.external_order_id, existing.id,
        )
        raise OrderAlreadyExistsError(raw_source_id)

    # Paso 2: Validar existencia de todos los SKUs antes de consumir secuencia
    for item_data in payload.items:
        inventory_item: ProductInventory | None = db.execute(
            select(ProductInventory).where(ProductInventory.sku == item_data.sku)
        ).scalar_one_or_none()
        if inventory_item is None:
            logger.error("SKU no encontrado en inventario: %s", item_data.sku)
            db.rollback()
            raise ProductoNoEncontradoError(item_data.sku)

    # Paso 3: Generar identificador corto único y monotónico (ORD-0001, ORD-0002, ...)
    short_code = next_order_code(db)
    raw_pay = (payload.payment_status or "paid").strip().lower()
    resolved_payment = "paid" if raw_pay in {"paid", "pagado", "confirmed"} else "pending"

    order = Order(
        external_order_id=short_code,
        source_external_id=raw_source_id if raw_source_id != short_code else None,
        customer_id=payload.customer.id,
        customer_name=payload.customer.name,
        customer_email=payload.customer.email,
        total=payload.total,
        status="pending",
        payment_status=resolved_payment,
        event_timestamp=payload.timestamp,
    )
    db.add(order)
    db.flush()

    for item_data in payload.items:
        db.add(OrderItem(
            order_id=order.id,
            sku=item_data.sku,
            quantity=item_data.quantity,
            unit_price=item_data.unit_price,
            subtotal=item_data.subtotal,
        ))

    total_units = sum(int(i.quantity) for i in payload.items)
    record_order_status_history(
        db=db,
        order=order,
        from_status=None,
        to_status="pending",
        actor=None,
        reason=f"Orden creada vía webhook (ref. externa: {raw_source_id})",
        source="system",
    )
    record_audit_log(
        db=db,
        user=None,
        action_type="order_created",
        description=(
            f"Sistema registró la orden {order.external_order_id} "
            f"para el cliente {order.customer_name} con {total_units} unidad(es) "
            f"({len(payload.items)} SKU)."
        ),
        entity_type="order",
        entity_id=str(order.id),
        entity_name=order.external_order_id,
        quantity_delta=total_units,
        order_id=order.id,
        order_code=order.external_order_id,
        metadata={
            "source_external_id": raw_source_id,
            "customer_name": order.customer_name,
            "items": [{"sku": i.sku, "quantity": i.quantity} for i in payload.items],
        },
    )

    db.commit()
    db.refresh(order)

    logger.info(
        "✅ Orden registrada: code=%s (source=%s, id=%s, status=%s)",
        order.external_order_id, raw_source_id, order.id, order.status,
    )

    return WebhookResponse(
        message="Orden registrada correctamente (el stock se descuenta al despachar el pedido).",
        order_id=order.external_order_id,
        internal_id=order.id,
        status=order.status,
    )


# =============================================================================
# Utilidad: Seed de inventario inicial (para pruebas)
# =============================================================================

def seed_inventory(db: Session) -> None:
    """Carga productos de ejemplo en ProductInventory si la tabla está vacía."""
    existing_count = db.query(ProductInventory).count()
    if existing_count > 0:
        logger.info("Inventario ya tiene %d productos. Seed omitido.", existing_count)
        return

    sample_products = [
        ProductInventory(sku="SKU-00567", product_name="Teclado Mecánico RGB",     stock_quantity=145, unit_price=Decimal("29.99"), reorder_point=20,  warehouse_location="B"),
        ProductInventory(sku="SKU-00412", product_name="Tornillo M8 Acero",        stock_quantity=50,  unit_price=Decimal("0.50"),  reorder_point=100, warehouse_location="A"),
        ProductInventory(sku="SKU-00891", product_name="Cable USB-C 2m",            stock_quantity=80,  unit_price=Decimal("14.99"), reorder_point=15,  warehouse_location="B"),
        ProductInventory(sku="SKU-01234", product_name="Monitor 27\" 144Hz",        stock_quantity=12,  unit_price=Decimal("399.99"), reorder_point=5,  warehouse_location="C"),
        ProductInventory(sku="SKU-01567", product_name="Mousepad XL Gaming",        stock_quantity=200, unit_price=Decimal("19.99"), reorder_point=30,  warehouse_location="B"),
        ProductInventory(sku="SKU-01890", product_name="Auriculares Inalámbricos",  stock_quantity=35,  unit_price=Decimal("89.99"), reorder_point=10,  warehouse_location="C"),
    ]

    db.add_all(sample_products)
    db.commit()
    logger.info("✅ Seed de inventario completado: %d productos cargados.", len(sample_products))
