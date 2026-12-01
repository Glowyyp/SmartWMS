"""
services/order_sync_service.py — Sincronización automática de estados entre Pedidos y Órdenes.

Reglas de negocio:
  - Estados canónicos de Orden:
      pending      → Pendiente
      processing   → En proceso
      completed    → Finalizada
      with_issues  → Con inconvenientes (motivo obligatorio)
      delayed      → Demorada (motivo obligatorio)
      cancelled    → Cancelada (motivo obligatorio)
  - Cuando el primer pedido de una orden pasa a 'in_preparation' / 'in_progress' (o hay un pedido
    completado pero quedan pendientes), la orden cambia automáticamente a 'processing' (En proceso).
  - Cuando TODOS los pedidos activos (no cancelados) vinculados a una orden están completados
    ('dispatched' / 'completed'), la orden cambia automáticamente a 'completed' (Finalizada).
  - Si queda algún pedido pendiente o en preparación, la orden NUNCA se marca como finalizada.
  - Si se cancela un pedido, la orden recalcula su estado con los pedidos restantes.
  - Si la orden está 'cancelled', no se sobrescribe automáticamente.
  - Si el Supervisor marcó manualmente 'with_issues' o 'delayed', esa alerta se preserva hasta
    que se resuelva o hasta que TODOS los pedidos asociados queden efectivamente completados.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import format_role_label, format_user_display_name, record_audit_log
from app.models.order import Order, OrderStatusHistory
from app.models.work_order import WorkOrder

logger = logging.getLogger(__name__)

CANONICAL_ORDER_STATUSES = (
    "pending",
    "processing",
    "completed",
    "with_issues",
    "delayed",
    "cancelled",
)

REASON_REQUIRED_ORDER_STATUSES = ("with_issues", "delayed", "cancelled")

ORDER_STATUS_LABELS_ES: dict[str, str] = {
    "pending": "Pendiente",
    "received": "Pendiente",
    "processing": "En proceso",
    "completed": "Finalizada",
    "with_issues": "Con inconvenientes",
    "delayed": "Demorada",
    "cancelled": "Cancelada",
    "rejected": "Cancelada",
    "failed": "Con inconvenientes",
}

ACTIVE_WO_IN_PREP_STATUSES = ("in_preparation", "in_progress")
ACTIVE_WO_PENDING_STATUSES = ("por_asignar", "pending", "assigned", "waiting_stock")
COMPLETED_WO_STATUSES = ("dispatched", "completed")


def normalize_order_status(raw_status: Optional[str]) -> str:
    s = (raw_status or "").strip().lower()
    if s in ("received", "pending", ""):
        return "pending"
    if s in ("rejected", "cancelled"):
        return "cancelled"
    if s == "failed":
        return "with_issues"
    if s in CANONICAL_ORDER_STATUSES:
        return s
    return "pending"


def order_status_label_es(raw_status: Optional[str]) -> str:
    s = (raw_status or "").strip().lower()
    return ORDER_STATUS_LABELS_ES.get(s, s or "Pendiente")


def record_order_status_history(
    db: Session,
    order: Order,
    from_status: Optional[str],
    to_status: str,
    actor: Any = None,
    reason: Optional[str] = None,
    source: str = "manual",
) -> OrderStatusHistory:
    entry = OrderStatusHistory(
        order_id=order.id,
        from_status=from_status,
        to_status=to_status,
        reason=reason,
        changed_by_id=getattr(actor, "id", None) if actor is not None else None,
        changed_by_name=format_user_display_name(actor),
        changed_by_email=getattr(actor, "email", None) if actor is not None else None,
        source=source,
    )
    db.add(entry)
    return entry


def sync_order_status_from_work_orders(
    db: Session,
    order_id: Optional[int],
    actor: Any = None,
    trigger_work_order: Optional[WorkOrder] = None,
    trigger_note: Optional[str] = None,
) -> Optional[Order]:
    """
    Recalcula y persiste (flush sin commit para mantener atomicidad de la transacción llamante)
    el estado de la orden `order_id` en función de TODOS sus pedidos vinculados.
    """
    if order_id is None:
        return None

    order: Order | None = db.execute(
        select(Order).where(Order.id == order_id).with_for_update()
    ).scalar_one_or_none()
    if order is None:
        return None

    old_raw = order.status
    old_canonical = normalize_order_status(old_raw)

    # Una orden cancelada no cambia automáticamente salvo reapertura autorizada
    if old_canonical == "cancelled":
        return order

    work_orders = (
        db.query(WorkOrder)
        .filter(WorkOrder.source_order_id == order.id)
        .order_by(WorkOrder.id.asc())
        .all()
    )

    non_cancelled = [w for w in work_orders if w.status != "cancelled"]
    completed_wos = [w for w in non_cancelled if w.status in COMPLETED_WO_STATUSES]
    in_prep_wos = [w for w in non_cancelled if w.status in ACTIVE_WO_IN_PREP_STATUSES]
    pending_wos = [w for w in non_cancelled if w.status in ACTIVE_WO_PENDING_STATUSES]

    # Determinar el estado objetivo
    if len(non_cancelled) > 0 and len(completed_wos) == len(non_cancelled):
        # TODOS los pedidos activos asociados están completados
        target_status = "completed"
    elif len(in_prep_wos) > 0 or (len(completed_wos) > 0 and len(pending_wos) > 0):
        # Al menos un pedido en preparación o avance parcial con pedidos pendientes
        if old_canonical in ("with_issues", "delayed"):
            target_status = old_canonical
        else:
            target_status = "processing"
    else:
        # Sin pedidos en preparación ni completados (todos pendientes o todos cancelados)
        if old_canonical in ("with_issues", "delayed"):
            target_status = old_canonical
        else:
            target_status = "pending"

    if target_status == old_canonical and old_raw == target_status:
        return order

    now = datetime.now(timezone.utc)
    order.status = target_status
    order.status_updated_at = now
    order.status_updated_by_id = getattr(actor, "id", None) if actor is not None else None
    order.status_updated_by_name = format_user_display_name(actor)

    if target_status == "completed":
        order.completed_at = now
    elif old_canonical == "completed":
        order.completed_at = None

    wo_numbers = [w.order_number for w in non_cancelled]
    reason_text = trigger_note or (
        f"Actualización automática desde pedido {trigger_work_order.order_number}"
        if trigger_work_order is not None
        else "Sincronización automática con pedidos asociados"
    )
    if target_status == "completed":
        reason_text = (
            f"Todos los pedidos asociados ({', '.join(wo_numbers)}) fueron completados."
        )

    record_order_status_history(
        db=db,
        order=order,
        from_status=old_canonical,
        to_status=target_status,
        actor=actor,
        reason=reason_text,
        source="auto_sync",
    )

    actor_name = format_user_display_name(actor)
    actor_role_label = format_role_label(getattr(actor, "role", None))
    if target_status == "completed":
        action_type = "order_completed"
        desc = (
            f"La orden {order.external_order_id} cambió automáticamente a Finalizada "
            f"al completarse todos sus pedidos asociados ({', '.join(wo_numbers)}). "
            f"Proceso ejecutado por {actor_name} ({actor_role_label})."
        )
    else:
        action_type = "order_status_updated"
        desc = (
            f"La orden {order.external_order_id} cambió automáticamente de "
            f"'{order_status_label_es(old_canonical)}' a '{order_status_label_es(target_status)}' "
            f"({reason_text})."
        )

    record_audit_log(
        db=db,
        user=actor,
        action_type=action_type,
        description=desc,
        entity_type="order",
        entity_id=str(order.id),
        entity_name=order.external_order_id,
        order_id=order.id,
        order_code=order.external_order_id,
        work_order_id=trigger_work_order.id if trigger_work_order else None,
        work_order_number=trigger_work_order.order_number if trigger_work_order else None,
        metadata={
            "from_status": old_canonical,
            "to_status": target_status,
            "auto_sync": True,
            "associated_work_orders": wo_numbers,
            "reason": reason_text,
        },
    )

    db.flush()
    logger.info(
        "🔄 Orden %s sincronizada: %s -> %s (pedidos activos=%d, completados=%d)",
        order.external_order_id,
        old_canonical,
        target_status,
        len(non_cancelled),
        len(completed_wos),
    )
    return order
