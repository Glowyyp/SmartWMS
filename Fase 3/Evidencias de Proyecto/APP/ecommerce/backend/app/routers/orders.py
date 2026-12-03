"""
routers/orders.py — Gestión completa de Órdenes, preparación de Pedidos y ciclo de estados.

Endpoints:
  GET    /api/v1/orders                     → Listar órdenes (filtrable por estado y búsqueda)
  POST   /api/v1/orders                     → Crear orden manual con código automático ORD-XXXX (Supervisor/Admin)
  POST   /api/v1/orders/prepare-work-order  → Validar orden existente y stock real para crear un Pedido
  GET    /api/v1/orders/{id}                → Detalle completo de orden con items, pedidos vinculados e historial
  PATCH  /api/v1/orders/{id}/status         → Actualizar estado (con motivo obligatorio en inconvenientes/demora/cancelación)
  POST   /api/v1/orders/{id}/reopen         → Reapertura autorizada de orden cancelada o finalizada (Supervisor/Admin)
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from decimal import Decimal
from typing import Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status as http_status
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.audit import format_role_label, format_user_display_name, record_audit_log
from app.core.sequences import next_order_code
from app.database import get_db
from app.models.inventory import ProductInventory
from app.models.order import Order, OrderStatusHistory
from app.models.order_item import OrderItem
from app.models.user import User
from app.models.work_order import WorkOrder, WorkOrderItem
from app.routers.auth import get_current_user, require_supervisor_or_admin
from app.routers.work_orders import RESERVED_STATUSES
from app.services.order_sync_service import (
    ACTIVE_WO_IN_PREP_STATUSES,
    ACTIVE_WO_PENDING_STATUSES,
    COMPLETED_WO_STATUSES,
    REASON_REQUIRED_ORDER_STATUSES,
    normalize_order_status,
    order_status_label_es,
    record_order_status_history,
    sync_order_status_from_work_orders,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/orders", tags=["Órdenes"])


# ─── Schemas ──────────────────────────────────────────────────────────────────

class OrderItemOut(BaseModel):
    id: int
    sku: str
    product_name: Optional[str] = None
    quantity: int
    unit_price: Decimal
    subtotal: Decimal

    model_config = {"from_attributes": True}


class OrderWorkOrderBriefOut(BaseModel):
    id: int
    order_number: str
    status: str
    assigned_operario_email: Optional[str] = None
    created_by_email: Optional[str] = None
    dispatched_by_email: Optional[str] = None
    total_items: int = 0
    created_at: datetime
    dispatched_at: Optional[datetime] = None


class OrderStatusHistoryOut(BaseModel):
    id: int
    order_id: int
    from_status: Optional[str] = None
    to_status: str
    reason: Optional[str] = None
    changed_by_id: Optional[int] = None
    changed_by_name: Optional[str] = None
    source: str = "manual"
    created_at: datetime

    model_config = {"from_attributes": True}


class OrderOut(BaseModel):
    id: int
    external_order_id: str
    source_external_id: Optional[str] = None
    customer_id: str
    customer_name: str
    customer_email: str
    total: Decimal
    status: str
    status_label: str = "Pendiente"
    status_reason: Optional[str] = None
    status_updated_by_id: Optional[int] = None
    status_updated_by_name: Optional[str] = None
    status_updated_at: Optional[datetime] = None
    payment_status: str = "paid"
    received_at: datetime
    event_timestamp: datetime
    completed_at: Optional[datetime] = None
    cancelled_at: Optional[datetime] = None
    work_orders_count: int = 0
    work_orders_completed_count: int = 0
    work_orders: List[OrderWorkOrderBriefOut] = []
    status_history: List[OrderStatusHistoryOut] = []
    items: List[OrderItemOut] = []

    model_config = {"from_attributes": True}


class OrderItemCreateIn(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0)


class OrderCreateIn(BaseModel):
    customer_name: str = Field(min_length=2, max_length=200)
    customer_email: str = Field(default="cliente@smartwms.com", max_length=254)
    customer_id: str = Field(default="CUST-WEB", max_length=100)
    payment_status: Literal["paid", "pending"] = "paid"
    items: List[OrderItemCreateIn] = Field(min_length=1)


class OrderStatusUpdate(BaseModel):
    status: Literal[
        "pending",
        "received",
        "processing",
        "completed",
        "with_issues",
        "delayed",
        "cancelled",
        "rejected",
    ]
    reason: Optional[str] = Field(default=None, max_length=1000)


class OrderReopenIn(BaseModel):
    reason: str = Field(min_length=3, max_length=1000)


class PrepareWorkOrderRequest(BaseModel):
    order_ref: str
    existing_quantities: Dict[str, int] = {}


class PreparedOrderItem(BaseModel):
    sku: str
    product_name: str
    quantity: int
    available_qty: int


class InsufficientStockItem(BaseModel):
    sku: str
    product_name: str
    requested: int
    available: int


class PrepareWorkOrderResponse(BaseModel):
    ok: bool
    order_id: int
    external_order_id: str
    order_status: str = "pending"
    customer_name: str
    items: List[PreparedOrderItem] = []
    insufficient_items: List[InsufficientStockItem] = []
    error_message: Optional[str] = None


def _resolve_order_by_ref(db: Session, raw_ref: str) -> Optional[Order]:
    """Busca una orden por código ORD-XXXX, source_external_id o ID interno numérico."""
    clean = (raw_ref or "").strip()
    if not clean:
        return None
    stripped = clean.lstrip("#").strip()

    order = db.query(Order).filter(
        or_(
            func.lower(Order.external_order_id) == clean.lower(),
            func.lower(Order.source_external_id) == clean.lower(),
        )
    ).first()
    if not order and stripped != clean:
        order = db.query(Order).filter(
            or_(
                func.lower(Order.external_order_id) == stripped.lower(),
                func.lower(Order.source_external_id) == stripped.lower(),
            )
        ).first()
    if not order and stripped.isdigit():
        num = int(stripped)
        order = db.query(Order).filter(Order.id == num).first()
        if not order:
            padded = f"ORD-{num:04d}"
            order = db.query(Order).filter(func.lower(Order.external_order_id) == padded.lower()).first()
    return order


def _serialize_orders_with_names(orders: List[Order], db: Session) -> List[OrderOut]:
    """Serializa órdenes adjuntando nombres de productos, pedidos vinculados e historial."""
    skus = {item.sku for o in orders for item in (o.items or [])}
    names_by_sku: dict[str, str] = {}
    if skus:
        rows = db.query(ProductInventory.sku, ProductInventory.product_name).filter(
            ProductInventory.sku.in_(skus)
        ).all()
        names_by_sku = {sku: name for sku, name in rows}

    result: List[OrderOut] = []
    for o in orders:
        canonical_status = normalize_order_status(o.status)
        wos = list(o.work_orders or [])
        non_cancelled = [w for w in wos if w.status != "cancelled"]
        completed_cnt = sum(1 for w in non_cancelled if w.status in COMPLETED_WO_STATUSES)

        wo_briefs = [
            OrderWorkOrderBriefOut(
                id=w.id,
                order_number=w.order_number,
                status=w.status,
                assigned_operario_email=w.assigned_operario_email,
                created_by_email=w.created_by_email,
                dispatched_by_email=w.dispatched_by_email,
                total_items=sum(int(it.quantity or 0) for it in (w.items or [])),
                created_at=w.created_at,
                dispatched_at=w.dispatched_at,
            )
            for w in wos
        ]
        hist_out = [OrderStatusHistoryOut.model_validate(h) for h in (o.status_history or [])]

        items_out = []
        for it in (o.items or []):
            it_out = OrderItemOut.model_validate(it)
            it_out.product_name = names_by_sku.get(it.sku)
            items_out.append(it_out)

        result.append(
            OrderOut(
                id=o.id,
                external_order_id=o.external_order_id,
                source_external_id=o.source_external_id,
                customer_id=o.customer_id,
                customer_name=o.customer_name,
                customer_email=o.customer_email,
                total=o.total,
                status=canonical_status,
                status_label=order_status_label_es(canonical_status),
                status_reason=o.status_reason,
                status_updated_by_id=o.status_updated_by_id,
                status_updated_by_name=o.status_updated_by_name,
                status_updated_at=o.status_updated_at,
                payment_status=o.payment_status,
                received_at=o.received_at,
                event_timestamp=o.event_timestamp,
                completed_at=o.completed_at,
                cancelled_at=o.cancelled_at,
                work_orders_count=len(non_cancelled),
                work_orders_completed_count=completed_cnt,
                work_orders=wo_briefs,
                status_history=hist_out,
                items=items_out,
            )
        )
    return result


# ─── Endpoints ────────────────────────────────────────────────────────────────

@router.get(
    "",
    response_model=List[OrderOut],
    summary="Listar órdenes con filtro opcional por estado y búsqueda (Supervisor/Admin)",
)
def list_orders(
    status: Optional[str] = Query(
        default=None,
        description="Filtrar por estado: pending | processing | completed | with_issues | delayed | cancelled",
    ),
    q: Optional[str] = Query(default=None, description="Buscar por código ORD-XXXX o cliente"),
    limit: int = Query(default=100, le=300, description="Máximo de registros a retornar"),
    db: Session = Depends(get_db),
    _: User = Depends(require_supervisor_or_admin),
):
    query = db.query(Order)
    if status:
        norm = normalize_order_status(status)
        if norm == "pending":
            query = query.filter(Order.status.in_(["pending", "received"]))
        elif norm == "cancelled":
            query = query.filter(Order.status.in_(["cancelled", "rejected"]))
        elif norm == "with_issues":
            query = query.filter(Order.status.in_(["with_issues", "failed"]))
        else:
            query = query.filter(Order.status == norm)
    if q and q.strip():
        term = f"%{q.strip()}%"
        query = query.filter(
            or_(
                Order.external_order_id.ilike(term),
                Order.source_external_id.ilike(term),
                Order.customer_name.ilike(term),
            )
        )
    orders = query.order_by(Order.received_at.desc(), Order.id.desc()).limit(limit).all()
    return _serialize_orders_with_names(orders, db)


@router.post(
    "",
    response_model=OrderOut,
    status_code=http_status.HTTP_201_CREATED,
    summary="Crear una nueva orden con identificador automático ORD-XXXX (Supervisor/Admin)",
)
def create_order(
    payload: OrderCreateIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_supervisor_or_admin),
):
    validated_items: list[tuple[OrderItemCreateIn, ProductInventory, Decimal]] = []
    total_amount = Decimal("0.00")

    for it in payload.items:
        prod = db.query(ProductInventory).filter(ProductInventory.sku == it.sku.strip()).first()
        if not prod:
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"El SKU '{it.sku}' no existe en el inventario.",
            )
        unit_price = Decimal(str(prod.unit_price))
        subtotal = (unit_price * it.quantity).quantize(Decimal("0.01"))
        total_amount += subtotal
        validated_items.append((it, prod, subtotal))

    code = next_order_code(db)
    now = datetime.now(timezone.utc)
    order = Order(
        external_order_id=code,
        source_external_id=None,
        customer_id=(payload.customer_id or "CUST-WEB").strip(),
        customer_name=payload.customer_name.strip(),
        customer_email=(payload.customer_email or "cliente@smartwms.com").strip(),
        total=total_amount,
        status="pending",
        payment_status=payload.payment_status,
        event_timestamp=now,
    )
    db.add(order)
    db.flush()

    for it, prod, subtotal in validated_items:
        db.add(OrderItem(
            order_id=order.id,
            sku=prod.sku,
            quantity=it.quantity,
            unit_price=prod.unit_price,
            subtotal=subtotal,
        ))

    total_units = sum(it.quantity for it, _, _ in validated_items)
    record_order_status_history(
        db=db,
        order=order,
        from_status=None,
        to_status="pending",
        actor=current_user,
        reason="Orden creada manualmente",
        source="manual",
    )
    record_audit_log(
        db=db,
        user=current_user,
        action_type="order_created",
        description=(
            f"El usuario {format_user_display_name(current_user)} ({format_role_label(current_user.role)}) "
            f"creó la orden {order.external_order_id} para {order.customer_name} "
            f"({total_units} uds en {len(validated_items)} SKU)."
        ),
        entity_type="order",
        entity_id=str(order.id),
        entity_name=order.external_order_id,
        quantity_delta=total_units,
        order_id=order.id,
        order_code=order.external_order_id,
        metadata={
            "customer_name": order.customer_name,
            "items": [{"sku": prod.sku, "quantity": it.quantity} for it, prod, _ in validated_items],
        },
    )

    db.commit()
    db.refresh(order)
    return _serialize_orders_with_names([order], db)[0]


@router.post(
    "/prepare-work-order",
    response_model=PrepareWorkOrderResponse,
    summary="Validar orden por código/ID y verificar stock real para crear pedido",
)
def prepare_work_order_from_order(
    payload: PrepareWorkOrderRequest,
    db: Session = Depends(get_db),
    _: User = Depends(require_supervisor_or_admin),
):
    raw_ref = (payload.order_ref or "").strip()
    if not raw_ref:
        raise HTTPException(
            status_code=http_status.HTTP_400_BAD_REQUEST,
            detail="Es obligatorio seleccionar un número de orden antes de continuar. Todos los pedidos deben estar asociados a una orden.",
        )

    order = _resolve_order_by_ref(db, raw_ref)
    if not order:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"No se encontró ninguna orden con el identificador '{raw_ref}'.",
        )

    canonical_status = normalize_order_status(order.status)
    if canonical_status == "cancelled":
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail=f"La orden {order.external_order_id} está Cancelada y no puede recibir nuevos pedidos.",
        )
    if canonical_status == "completed":
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail=f"La orden {order.external_order_id} ya está Finalizada y no puede recibir nuevos pedidos sin reapertura autorizada.",
        )
    if not order.items:
        raise HTTPException(
            status_code=http_status.HTTP_400_BAD_REQUEST,
            detail=f"La orden {order.external_order_id} no tiene productos asociados.",
        )

    qty_by_sku: dict[str, int] = {}
    for it in order.items:
        qty_by_sku[it.sku] = qty_by_sku.get(it.sku, 0) + it.quantity

    skus = list(qty_by_sku.keys())
    inv_rows = db.query(ProductInventory).filter(ProductInventory.sku.in_(skus)).all()
    inv_by_sku = {p.sku: p for p in inv_rows}

    reserved_rows = db.execute(
        select(WorkOrderItem.sku, func.sum(WorkOrderItem.quantity).label("reserved"))
        .join(WorkOrder, WorkOrder.id == WorkOrderItem.work_order_id)
        .where(WorkOrder.status.in_(RESERVED_STATUSES))
        .where(WorkOrderItem.sku.in_(skus))
        .group_by(WorkOrderItem.sku)
    ).all()
    reserved_by_sku = {row.sku: int(row.reserved) for row in reserved_rows}

    prepared: List[PreparedOrderItem] = []
    insufficient: List[InsufficientStockItem] = []

    for sku, order_qty in qty_by_sku.items():
        inv = inv_by_sku.get(sku)
        prod_name = inv.product_name if inv else sku
        available = max(0, inv.stock_quantity - reserved_by_sku.get(sku, 0)) if inv else 0
        total_needed = payload.existing_quantities.get(sku, 0) + order_qty

        if inv is None or total_needed > available:
            insufficient.append(
                InsufficientStockItem(
                    sku=sku,
                    product_name=prod_name,
                    requested=total_needed,
                    available=available,
                )
            )
        else:
            prepared.append(
                PreparedOrderItem(
                    sku=sku,
                    product_name=prod_name,
                    quantity=order_qty,
                    available_qty=available,
                )
            )

    if insufficient:
        if len(insufficient) == 1:
            one = insufficient[0]
            msg = f"No se pudo completar pedido por falta de stock de: {one.sku} - {one.product_name}."
        else:
            lines = "\n".join(f"- {it.sku} - {it.product_name}." for it in insufficient)
            msg = f"No se pudo completar pedido por falta de stock de:\n{lines}"
        return PrepareWorkOrderResponse(
            ok=False,
            order_id=order.id,
            external_order_id=order.external_order_id,
            order_status=canonical_status,
            customer_name=order.customer_name,
            items=[],
            insufficient_items=insufficient,
            error_message=msg,
        )

    return PrepareWorkOrderResponse(
        ok=True,
        order_id=order.id,
        external_order_id=order.external_order_id,
        order_status=canonical_status,
        customer_name=order.customer_name,
        items=prepared,
        insufficient_items=[],
        error_message=None,
    )


@router.patch(
    "/{order_id}/status",
    response_model=OrderOut,
    summary="Actualizar estado de una orden con motivo obligatorio en inconvenientes/demora/cancelación",
)
def update_order_status(
    order_id: int,
    payload: OrderStatusUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_supervisor_or_admin),
):
    order = db.execute(select(Order).where(Order.id == order_id).with_for_update()).scalar_one_or_none()
    if not order:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"Orden con id={order_id} no encontrada",
        )

    old_status = normalize_order_status(order.status)
    target_status = normalize_order_status(payload.status)
    clean_reason = (payload.reason or "").strip() or None

    if target_status in REASON_REQUIRED_ORDER_STATUSES and not clean_reason:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Es obligatorio ingresar un motivo para cambiar la orden a '{order_status_label_es(target_status)}'.",
        )

    # No permitir finalizar una orden si aún tiene pedidos pendientes o en preparación
    if target_status == "completed":
        active_wos = (
            db.query(WorkOrder)
            .filter(
                WorkOrder.source_order_id == order.id,
                WorkOrder.status.in_(list(ACTIVE_WO_PENDING_STATUSES) + list(ACTIVE_WO_IN_PREP_STATUSES)),
            )
            .all()
        )
        if active_wos:
            codes = ", ".join(w.order_number for w in active_wos)
            raise HTTPException(
                status_code=http_status.HTTP_409_CONFLICT,
                detail=(
                    f"No se puede finalizar la orden {order.external_order_id} porque aún tiene "
                    f"pedido(s) pendiente(s) o en preparación: {codes}."
                ),
            )

    now = datetime.now(timezone.utc)
    order.status = target_status
    order.status_reason = clean_reason if clean_reason is not None else (
        None if target_status in ("pending", "processing", "completed") else order.status_reason
    )
    order.status_updated_by_id = current_user.id
    order.status_updated_by_name = format_user_display_name(current_user)
    order.status_updated_at = now

    if target_status == "completed":
        order.completed_at = now
    elif target_status == "cancelled":
        order.cancelled_at = now

    record_order_status_history(
        db=db,
        order=order,
        from_status=old_status,
        to_status=target_status,
        actor=current_user,
        reason=clean_reason,
        source="manual",
    )

    action_type = (
        "order_cancelled" if target_status == "cancelled"
        else ("order_completed" if target_status == "completed" else "order_status_updated")
    )
    reason_suffix = f" Motivo: {clean_reason}." if clean_reason else ""
    record_audit_log(
        db=db,
        user=current_user,
        action_type=action_type,
        description=(
            f"El usuario {format_user_display_name(current_user)} ({format_role_label(current_user.role)}) "
            f"cambió el estado de la orden {order.external_order_id} de "
            f"'{order_status_label_es(old_status)}' a '{order_status_label_es(target_status)}'.{reason_suffix}"
        ),
        entity_type="order",
        entity_id=str(order.id),
        entity_name=order.external_order_id,
        order_id=order.id,
        order_code=order.external_order_id,
        metadata={
            "from_status": old_status,
            "to_status": target_status,
            "reason": clean_reason,
        },
    )

    db.commit()
    db.refresh(order)
    logger.info(
        "Estado de orden %s cambiado de '%s' -> '%s' por %s",
        order.external_order_id, old_status, target_status, current_user.email,
    )
    return _serialize_orders_with_names([order], db)[0]


@router.post(
    "/{order_id}/reopen",
    response_model=OrderOut,
    summary="Reapertura autorizada de una orden cancelada o finalizada (Supervisor/Admin)",
)
def reopen_order(
    order_id: int,
    payload: OrderReopenIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_supervisor_or_admin),
):
    order = db.execute(select(Order).where(Order.id == order_id).with_for_update()).scalar_one_or_none()
    if not order:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"Orden con id={order_id} no encontrada",
        )
    old_status = normalize_order_status(order.status)
    if old_status not in ("cancelled", "completed"):
        raise HTTPException(
            status_code=http_status.HTTP_400_BAD_REQUEST,
            detail=f"La orden {order.external_order_id} no está cancelada ni finalizada.",
        )
    reason = payload.reason.strip()
    if not reason:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Debes indicar un motivo para reabrir la orden.",
        )

    now = datetime.now(timezone.utc)
    order.status = "pending"
    order.status_reason = f"Reabierta: {reason}"
    order.status_updated_by_id = current_user.id
    order.status_updated_by_name = format_user_display_name(current_user)
    order.status_updated_at = now
    order.completed_at = None
    order.cancelled_at = None

    record_order_status_history(
        db=db,
        order=order,
        from_status=old_status,
        to_status="pending",
        actor=current_user,
        reason=f"Reapertura autorizada: {reason}",
        source="manual",
    )
    record_audit_log(
        db=db,
        user=current_user,
        action_type="order_reopened",
        description=(
            f"El usuario {format_user_display_name(current_user)} ({format_role_label(current_user.role)}) "
            f"reabrió la orden {order.external_order_id} desde '{order_status_label_es(old_status)}'. "
            f"Motivo: {reason}."
        ),
        entity_type="order",
        entity_id=str(order.id),
        entity_name=order.external_order_id,
        order_id=order.id,
        order_code=order.external_order_id,
        metadata={"from_status": old_status, "to_status": "pending", "reason": reason},
    )

    db.commit()
    db.refresh(order)
    return _serialize_orders_with_names([order], db)[0]


@router.get(
    "/{order_id}",
    response_model=OrderOut,
    summary="Detalle de una orden con pedidos vinculados e historial (Supervisor/Admin)",
)
def get_order(
    order_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_supervisor_or_admin),
):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"Orden con id={order_id} no encontrada",
        )
    return _serialize_orders_with_names([order], db)[0]
