"""
core/audit.py — Utilidad centralizada para registrar eventos permanentes de auditoría (AuditLog).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog

ROLE_LABELS_ES: dict[str, str] = {
    "admin": "Administrador",
    "supervisor": "Supervisor",
    "operario": "Operario",
}

ACTION_LABELS_ES: dict[str, str] = {
    "stock_deduction": "Baja de stock",
    "product_created": "Producto creado",
    "product_updated": "Producto editado",
    "product_deleted": "Producto eliminado",
    "reception_created": "Recepción registrada",
    "reception_confirmed": "Recepción confirmada",
    "reception_cancelled": "Recepción cancelada",
    "putaway_registered": "Movimiento Putaway",
    "work_order_created": "Pedido creado",
    "work_order_updated": "Pedido actualizado",
    "work_order_assigned": "Pedido asignado",
    "work_order_dispatched": "Pedido completado",
    "work_order_cancelled": "Pedido cancelado",
    "order_created": "Orden creada",
    "order_status_updated": "Estado de orden",
    "order_completed": "Orden finalizada",
    "order_cancelled": "Orden cancelada",
    "order_reopened": "Orden reabierta",
    "layout_updated": "Cambio en Layout",
    "session_login": "Inicio de sesión",
    "session_logout": "Cierre de sesión",
    "export_bi": "Exportación BI",
}


def format_user_display_name(user: Any) -> str:
    if user is None:
        return "Sistema"
    full_name = (getattr(user, "full_name", None) or "").strip()
    if full_name:
        return full_name
    email = (getattr(user, "email", None) or "").strip()
    if email:
        return email.split("@")[0]
    return f"Usuario #{getattr(user, 'id', '?')}"


def format_role_label(role: str | None) -> str:
    r = (role or "").strip().lower()
    return ROLE_LABELS_ES.get(r, r.capitalize() if r else "Sistema")


def record_audit_log(
    db: Session,
    user: Any,
    action_type: str,
    description: str,
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
    entity_name: Optional[str] = None,
    quantity_delta: Optional[int] = None,
    order_id: Optional[int] = None,
    order_code: Optional[str] = None,
    work_order_id: Optional[int] = None,
    work_order_number: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
    created_at: Optional[datetime] = None,
    commit: bool = False,
) -> AuditLog:
    """Inserta un registro inmutable en la tabla `audit_logs`."""
    user_id = getattr(user, "id", None) if user is not None else None
    user_name = format_user_display_name(user)
    user_email = getattr(user, "email", None) if user is not None else None
    user_role = (getattr(user, "role", None) or "sistema").strip().lower()

    entry = AuditLog(
        user_id=user_id,
        user_name=user_name,
        user_email=user_email,
        user_role=user_role,
        action_type=action_type,
        description=description,
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id is not None else None,
        entity_name=entity_name,
        quantity_delta=quantity_delta,
        order_id=order_id,
        order_code=order_code,
        work_order_id=work_order_id,
        work_order_number=work_order_number,
        metadata_json=json.dumps(metadata, ensure_ascii=False, default=str) if metadata else None,
        created_at=created_at or datetime.now(timezone.utc),
    )
    db.add(entry)
    if commit:
        db.commit()
    return entry
