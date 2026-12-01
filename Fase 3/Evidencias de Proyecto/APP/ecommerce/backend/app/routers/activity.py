"""
routers/activity.py — Módulo de Actividad, Productividad, Auditoría (LOG), Demanda de Productos y Exportación BI

Endpoints:
  GET /api/v1/activity/overview          → KPIs generales, métricas de sesiones y rendimiento, demanda de productos, series y feed reciente (Supervisor/Admin)
  GET /api/v1/activity/users/{user_id}   → Detalle individual: sesiones, rendimiento, pedidos completados y auditoría del usuario (Supervisor/Admin)
  GET /api/v1/activity/sessions          → Log histórico filtrable de conexiones (Supervisor/Admin)
  GET /api/v1/activity/audit-logs        → Registro permanente de auditoría (LOG) filtrable (Supervisor/Admin)
  GET /api/v1/activity/demand            → Estadísticas de demanda de productos (más y menos solicitados) (Supervisor/Admin)
  GET /api/v1/activity/export            → Exportación Excel (.xlsx) y CSV (UTF-8 BOM / ZIP) para Power BI (EXCLUSIVO Supervisor)

Reglas de seguridad y visibilidad:
  - Operarios reciben HTTP 403 Forbidden en todos los endpoints de actividad.
  - Supervisores solo pueden consultar usuarios con rol 'supervisor' u 'operario' (nunca 'admin'),
    y no se les exponen correos administrativos.
  - La exportación BI (/export) es EXCLUSIVA del rol 'supervisor' (HTTP 403 para cualquier otro rol).
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.core.audit import (
    ACTION_LABELS_ES,
    format_role_label,
    format_user_display_name,
    record_audit_log,
)
from app.core.stock_status import compute_stock_status, get_warning_threshold
from app.core.presence import (
    SESSION_TIMEOUT_SECONDS,
    _as_utc,
    compute_session_duration_seconds,
    compute_user_online,
    is_session_effectively_online,
    reconcile_stale_sessions,
)
from app.database import get_db
from app.models.audit_log import AuditLog
from app.models.inventory import ProductInventory
from app.models.pending_reception import PendingReception
from app.models.stock_adjustment import InventoryStockAdjustment
from app.models.user import User
from app.models.user_session import UserSession
from app.models.warehouse import PutawayMovement
from app.models.work_order import WorkOrder, WorkOrderItem
from app.routers.auth import require_supervisor_only, require_supervisor_or_admin
from app.services.export_service import (
    DATASET_DEFINITIONS,
    build_csv_bytes,
    build_csv_zip_bundle,
    build_excel_workbook,
    format_iso_dt,
)

router = APIRouter(prefix="/api/v1/activity", tags=["Actividad, Productividad y Auditoría"])

COMPLETED_ORDER_STATUSES = ("dispatched", "completed")
SPANISH_MONTHS = (
    "Ene", "Feb", "Mar", "Abr", "May", "Jun",
    "Jul", "Ago", "Sep", "Oct", "Nov", "Dic",
)

PeriodType = Literal["daily", "weekly", "monthly", "annual"]


# ─── Schemas de Respuesta ─────────────────────────────────────────────────────

class SessionLogOut(BaseModel):
    id: int
    user_id: int
    user_name: str
    role: str
    client_type: str
    started_at: datetime
    last_activity_at: datetime
    ended_at: Optional[datetime] = None
    duration_seconds: int
    status: str  # 'active' | 'closed' | 'timeout'
    disconnect_reason: Optional[str] = None
    is_online: bool


class DailyActivityPoint(BaseModel):
    date: str                 # YYYY-MM-DD, YYYY-MM o YYYY-MM-DD HH:00
    label: str                # DD/MM, 00h o MMM YY
    duration_seconds: int
    sessions_count: int
    active_users_count: int = 0
    orders_completed: int = 0
    units_requested: int = 0


class CompletedOrderSummaryOut(BaseModel):
    id: int
    order_number: str
    source_order_id: Optional[int] = None
    source_order_code: Optional[str] = None
    status: str
    created_at: datetime
    dispatched_at: Optional[datetime] = None
    prep_seconds: int
    total_units: int
    items_count: int
    packages_count: int


class AuditLogOut(BaseModel):
    id: int
    user_id: Optional[int] = None
    user_name: str
    user_role: str
    user_role_label: str
    action_type: str
    action_label: str
    description: str
    entity_type: Optional[str] = None
    entity_id: Optional[str] = None
    entity_name: Optional[str] = None
    order_id: Optional[int] = None
    order_code: Optional[str] = None
    work_order_id: Optional[int] = None
    work_order_number: Optional[str] = None
    quantity_delta: Optional[int] = None
    created_at: datetime


class ProductDemandItemOut(BaseModel):
    product_id: Optional[int] = None
    sku: str
    product_name: str
    total_units: int
    orders_count: int
    share_percent: float
    previous_period_units: int
    evolution_percent: float
    trend: Literal["up", "down", "stable", "new"]
    last_requested_at: Optional[datetime] = None


class DemandTimelinePointOut(BaseModel):
    date: str
    label: str
    units_requested: int
    orders_count: int


class ProductDemandOut(BaseModel):
    period: str
    period_label: str
    window_start: datetime
    window_end: datetime
    total_units_requested: int
    total_completed_orders: int
    unique_products_count: int
    most_requested: List[ProductDemandItemOut]
    least_requested: List[ProductDemandItemOut]
    timeline: List[DemandTimelinePointOut]


class UserActivitySummaryOut(BaseModel):
    user_id: int
    user_name: str
    full_name: Optional[str] = None
    email: Optional[str] = None  # Solo visible para admin
    role: str
    is_active: bool
    is_online: bool
    total_sessions: int
    total_duration_seconds: int
    period_sessions_count: int = 0
    period_duration_seconds: int = 0
    avg_session_seconds: int
    today_duration_seconds: int
    week_duration_seconds: int
    sessions_last_7_days: int
    sessions_last_30_days: int
    active_days_last_30_days: int
    avg_sessions_per_active_day: float
    frequency_label: str
    last_login_at: Optional[datetime] = None
    last_activity_at: Optional[datetime] = None
    last_client_type: Optional[str] = None
    # Nuevas métricas de productividad y rendimiento (Sección 1.1)
    orders_completed_total: int = 0
    orders_completed_period: int = 0
    units_picked_period: int = 0
    avg_prep_seconds: int = 0
    total_prep_seconds: int = 0
    avg_prep_seconds_all_time: int = 0
    total_prep_seconds_all_time: int = 0


class ActivityOverviewSummary(BaseModel):
    period: str = "weekly"
    period_label: str = "Semanal"
    window_start: Optional[datetime] = None
    window_end: Optional[datetime] = None
    total_users: int
    online_users: int
    offline_users: int
    active_sessions_count: int
    total_sessions_count: int
    total_usage_seconds: int
    period_usage_seconds: int
    session_timeout_seconds: int
    # Nuevos KPIs globales de productividad
    total_orders_completed_period: int = 0
    total_orders_completed_all_time: int = 0
    avg_prep_seconds_period: int = 0
    total_prep_seconds_period: int = 0
    total_units_requested_period: int = 0
    audit_events_period: int = 0


class ActivityOverviewOut(BaseModel):
    summary: ActivityOverviewSummary
    users: List[UserActivitySummaryOut]
    daily_activity: List[DailyActivityPoint]
    recent_activity: List[SessionLogOut]
    product_demand: ProductDemandOut
    recent_audit_logs: List[AuditLogOut] = []


class UserActivityDetailOut(BaseModel):
    user: UserActivitySummaryOut
    period: str = "weekly"
    period_label: str = "Semanal"
    daily_activity: List[DailyActivityPoint]
    sessions: List[SessionLogOut]
    completed_orders: List[CompletedOrderSummaryOut] = []
    audit_logs: List[AuditLogOut] = []


# ─── Helpers de período, tiempo, visibilidad y cálculo ───────────────────────

def _display_name(user: User) -> str:
    return (user.full_name or "").strip() or user.email.split("@")[0]


def _visible_users(db: Session, viewer: User) -> list[User]:
    q = db.query(User)
    if viewer.role != "admin":
        q = q.filter(User.role.in_(["supervisor", "operario"]))
    return q.order_by(User.full_name.asc(), User.email.asc()).all()


def _shift_months(year: int, month: int, delta_months: int) -> tuple[int, int]:
    total = (year * 12 + (month - 1)) + delta_months
    return total // 12, (total % 12) + 1


def _resolve_period_window(
    period: Optional[PeriodType],
    days: Optional[int],
    now: datetime,
) -> dict[str, Any]:
    """
    Resuelve la ventana temporal activa, el período anterior equivalente y los buckets
    de la serie temporal. Mantiene compatibilidad exacta cuando se envía ?days=N sin ?period.
    """
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    if period is None and days is not None:
        window_start = today_start - timedelta(days=days - 1)
        prev_start = window_start - timedelta(days=days)
        prev_end = window_start
        buckets = []
        for offset in range(days - 1, -1, -1):
            b_start = today_start - timedelta(days=offset)
            b_end = min(b_start + timedelta(days=1), now) if offset == 0 else b_start + timedelta(days=1)
            buckets.append({
                "start": b_start,
                "end": b_end,
                "full_end": b_start + timedelta(days=1),
                "date": b_start.date().isoformat(),
                "label": b_start.strftime("%d/%m"),
            })
        key = "daily" if days == 1 else ("weekly" if days == 7 else ("monthly" if days == 30 else "custom"))
        return {
            "period": key,
            "label": f"Últimos {days} días",
            "window_start": window_start,
            "window_end": now,
            "prev_start": prev_start,
            "prev_end": prev_end,
            "buckets": buckets,
        }

    effective = period or "weekly"

    if effective == "daily":
        window_start = today_start
        prev_start = today_start - timedelta(days=1)
        prev_end = today_start
        buckets = []
        for block in range(12):
            b_start = today_start + timedelta(hours=block * 2)
            b_full_end = b_start + timedelta(hours=2)
            b_end = min(b_full_end, now) if b_start < now else b_start
            buckets.append({
                "start": b_start,
                "end": b_end,
                "full_end": b_full_end,
                "date": b_start.strftime("%Y-%m-%d %H:00"),
                "label": f"{block * 2:02d}h",
            })
        return {
            "period": "daily",
            "label": "Diario",
            "window_start": window_start,
            "window_end": now,
            "prev_start": prev_start,
            "prev_end": prev_end,
            "buckets": buckets,
        }

    if effective == "weekly":
        window_start = today_start - timedelta(days=6)
        prev_start = window_start - timedelta(days=7)
        prev_end = window_start
        buckets = []
        for offset in range(6, -1, -1):
            b_start = today_start - timedelta(days=offset)
            b_end = min(b_start + timedelta(days=1), now) if offset == 0 else b_start + timedelta(days=1)
            buckets.append({
                "start": b_start,
                "end": b_end,
                "full_end": b_start + timedelta(days=1),
                "date": b_start.date().isoformat(),
                "label": b_start.strftime("%d/%m"),
            })
        return {
            "period": "weekly",
            "label": "Semanal",
            "window_start": window_start,
            "window_end": now,
            "prev_start": prev_start,
            "prev_end": prev_end,
            "buckets": buckets,
        }

    if effective == "monthly":
        window_start = today_start - timedelta(days=29)
        prev_start = window_start - timedelta(days=30)
        prev_end = window_start
        buckets = []
        for offset in range(29, -1, -1):
            b_start = today_start - timedelta(days=offset)
            b_end = min(b_start + timedelta(days=1), now) if offset == 0 else b_start + timedelta(days=1)
            buckets.append({
                "start": b_start,
                "end": b_end,
                "full_end": b_start + timedelta(days=1),
                "date": b_start.date().isoformat(),
                "label": b_start.strftime("%d/%m"),
            })
        return {
            "period": "monthly",
            "label": "Mensual",
            "window_start": window_start,
            "window_end": now,
            "prev_start": prev_start,
            "prev_end": prev_end,
            "buckets": buckets,
        }

    # annual: 12 meses calendario incluyendo el mes actual
    start_year, start_month = _shift_months(now.year, now.month, -11)
    window_start = datetime(start_year, start_month, 1, tzinfo=timezone.utc)
    prev_start = datetime(start_year - 1, start_month, 1, tzinfo=timezone.utc)
    prev_end = window_start
    buckets = []
    for idx in range(12):
        y, m = _shift_months(start_year, start_month, idx)
        b_start = datetime(y, m, 1, tzinfo=timezone.utc)
        last_day = calendar.monthrange(y, m)[1]
        b_full_end = datetime(y, m, last_day, 23, 59, 59, tzinfo=timezone.utc) + timedelta(seconds=1)
        b_end = min(b_full_end, now)
        buckets.append({
            "start": b_start,
            "end": b_end,
            "full_end": b_full_end,
            "date": f"{y:04d}-{m:02d}",
            "label": f"{SPANISH_MONTHS[m - 1]} {str(y)[-2:]}",
        })
    return {
        "period": "annual",
        "label": "Anual",
        "window_start": window_start,
        "window_end": now,
        "prev_start": prev_start,
        "prev_end": prev_end,
        "buckets": buckets,
    }


def _overlap_seconds(
    start: datetime,
    end: datetime,
    window_start: datetime,
    window_end: datetime,
) -> int:
    s = max(start, window_start)
    e = min(end, window_end)
    if e <= s:
        return 0
    return int((e - s).total_seconds())


def _effective_session_bounds(
    sess: UserSession,
    now: datetime,
) -> tuple[datetime, datetime, int]:
    started = _as_utc(sess.started_at) or now
    duration = compute_session_duration_seconds(sess, now=now)
    if sess.ended_at is not None:
        ended = _as_utc(sess.ended_at) or started
    else:
        ended = started + timedelta(seconds=duration)
    if ended < started:
        ended = started
    return started, ended, duration


def _frequency_label(sessions_7d: int, active_days_30d: int) -> str:
    if sessions_7d == 0 and active_days_30d == 0:
        return "Sin actividad reciente"
    if sessions_7d >= 10:
        return f"Muy alta ({sessions_7d} ses./sem)"
    if sessions_7d >= 5:
        return f"Alta ({sessions_7d} ses./sem)"
    if sessions_7d >= 2:
        return f"Moderada ({sessions_7d} ses./sem)"
    if sessions_7d == 1:
        return "Baja (1 ses./sem)"
    return f"Esporádica ({active_days_30d} día(s)/30d)"


def _serialize_session(sess: UserSession, user: User, now: datetime) -> SessionLogOut:
    online = is_session_effectively_online(sess, now=now)
    duration = compute_session_duration_seconds(sess, now=now)
    return SessionLogOut(
        id=sess.id,
        user_id=user.id,
        user_name=_display_name(user),
        role=user.role,
        client_type=sess.client_type or "web",
        started_at=_as_utc(sess.started_at) or now,
        last_activity_at=_as_utc(sess.last_activity_at) or _as_utc(sess.started_at) or now,
        ended_at=_as_utc(sess.ended_at),
        duration_seconds=duration,
        status="active" if online else (sess.status if sess.status != "active" else "timeout"),
        disconnect_reason=sess.disconnect_reason,
        is_online=online,
    )


def _serialize_audit_log(entry: AuditLog) -> AuditLogOut:
    return AuditLogOut(
        id=entry.id,
        user_id=entry.user_id,
        user_name=entry.user_name,
        user_role=entry.user_role,
        user_role_label=format_role_label(entry.user_role),
        action_type=entry.action_type,
        action_label=ACTION_LABELS_ES.get(entry.action_type, entry.action_type),
        description=entry.description,
        entity_type=entry.entity_type,
        entity_id=entry.entity_id,
        entity_name=entry.entity_name,
        order_id=entry.order_id,
        order_code=entry.order_code,
        work_order_id=entry.work_order_id,
        work_order_number=entry.work_order_number,
        quantity_delta=entry.quantity_delta,
        created_at=_as_utc(entry.created_at) or datetime.now(timezone.utc),
    )


def _order_completed_timestamp(wo: WorkOrder, fallback: datetime) -> datetime:
    return _as_utc(wo.dispatched_at) or _as_utc(wo.created_at) or fallback


def _compute_order_prep_seconds(wo: WorkOrder, completed_at: datetime) -> int:
    """
    Calcula el tiempo real de preparación de un pedido completado:
    usa la primera transición a 'in_preparation'/'in_progress' en status_history si existe
    y ocurrió antes del despacho; de lo contrario usa created_at.
    """
    start_candidates: list[datetime] = []
    for h in (wo.status_history or []):
        if (h.to_status or "").lower() in ("in_preparation", "in_progress"):
            ts = _as_utc(h.created_at)
            if ts is not None and ts <= completed_at:
                start_candidates.append(ts)
    if start_candidates:
        start_dt = min(start_candidates)
    else:
        start_dt = _as_utc(wo.created_at) or completed_at
    return max(0, int((completed_at - start_dt).total_seconds()))


def _resolve_order_performer_id(
    wo: WorkOrder,
    email_to_user_id: dict[str, int],
) -> Optional[int]:
    """
    Identifica al usuario que efectivamente completó/realizó el pedido
    (prioriza dispatched_by y recurre a assigned_operario como respaldo).
    """
    if wo.dispatched_by_id is not None:
        return wo.dispatched_by_id
    if wo.dispatched_by_email:
        uid = email_to_user_id.get(wo.dispatched_by_email.strip().lower())
        if uid is not None:
            return uid
    if wo.assigned_operario_id is not None:
        return wo.assigned_operario_id
    if wo.assigned_operario_email:
        uid = email_to_user_id.get(wo.assigned_operario_email.strip().lower())
        if uid is not None:
            return uid
    return None


def _load_completed_work_orders(db: Session) -> list[WorkOrder]:
    """Carga únicamente pedidos reales completados/despachados (excluye cancelados o pendientes)."""
    return (
        db.query(WorkOrder)
        .options(
            joinedload(WorkOrder.items),
            joinedload(WorkOrder.status_history),
        )
        .filter(WorkOrder.status.in_(COMPLETED_ORDER_STATUSES))
        .order_by(WorkOrder.dispatched_at.desc(), WorkOrder.id.desc())
        .all()
    )


def _compute_product_demand(
    completed_orders: list[WorkOrder],
    period_cfg: dict[str, Any],
    sku_to_product_id: dict[str, int],
    now: datetime,
) -> tuple[ProductDemandOut, list[dict[str, Any]]]:
    """
    Calcula estadísticas de demanda de productos a partir exclusivamente de pedidos
    completados/despachados, preservando el nombre histórico snapshoteado en WorkOrderItem.
    Retorna (ProductDemandOut, granular_rows_for_export).
    """
    window_start: datetime = period_cfg["window_start"]
    window_end: datetime = period_cfg["window_end"]
    prev_start: datetime = period_cfg["prev_start"]
    prev_end: datetime = period_cfg["prev_end"]
    buckets: list[dict[str, Any]] = period_cfg["buckets"]

    prev_units_by_sku: dict[str, int] = defaultdict(int)
    agg: dict[str, dict[str, Any]] = {}
    period_orders_count = 0
    granular_rows: list[dict[str, Any]] = []

    bucket_units = [0 for _ in buckets]
    bucket_order_ids: list[set[int]] = [set() for _ in buckets]

    for wo in completed_orders:
        completed_at = _order_completed_timestamp(wo, now)
        if prev_start <= completed_at < prev_end:
            for item in (wo.items or []):
                prev_units_by_sku[item.sku] += int(item.quantity or 0)
            continue

        if not (window_start <= completed_at <= window_end):
            continue

        period_orders_count += 1

        # Ubicar bucket temporal del pedido para evolución de la demanda
        matched_bucket_idx: Optional[int] = None
        for idx, b in enumerate(buckets):
            if b["start"] <= completed_at < b["full_end"]:
                matched_bucket_idx = idx
                break
        if matched_bucket_idx is not None:
            bucket_order_ids[matched_bucket_idx].add(wo.id)

        for item in (wo.items or []):
            qty = int(item.quantity or 0)
            if qty <= 0:
                continue
            if matched_bucket_idx is not None:
                bucket_units[matched_bucket_idx] += qty

            sku = item.sku
            resolved_pid = item.product_id or sku_to_product_id.get(sku)
            # Preservar el nombre histórico guardado en la línea del pedido (NO sobrescribir con el catálogo actual)
            hist_name = (item.product_name or sku).strip()

            entry = agg.get(sku)
            if entry is None:
                agg[sku] = {
                    "product_id": resolved_pid,
                    "sku": sku,
                    "product_name": hist_name,
                    "total_units": qty,
                    "order_ids": {wo.id},
                    "last_requested_at": completed_at,
                }
            else:
                entry["total_units"] += qty
                entry["order_ids"].add(wo.id)
                if entry["product_id"] is None and resolved_pid is not None:
                    entry["product_id"] = resolved_pid
                if completed_at > entry["last_requested_at"]:
                    entry["last_requested_at"] = completed_at

            granular_rows.append({
                "product_id": resolved_pid,
                "sku": sku,
                "product_name": hist_name,
                "units_requested": qty,
                "order_number": wo.order_number,
                "source_order_code": wo.source_order_code or "",
                "order_id": wo.id,
                "requested_at": completed_at,
                "period_label": period_cfg["label"],
            })

    grand_total_units = sum(e["total_units"] for e in agg.values())

    demand_items: list[ProductDemandItemOut] = []
    for sku, entry in agg.items():
        units = entry["total_units"]
        orders_cnt = len(entry["order_ids"])
        share = round((units / grand_total_units) * 100.0, 2) if grand_total_units > 0 else 0.0
        prev_u = prev_units_by_sku.get(sku, 0)
        if prev_u > 0:
            evol = round(((units - prev_u) / prev_u) * 100.0, 1)
            if evol > 2.0:
                trend: Literal["up", "down", "stable", "new"] = "up"
            elif evol < -2.0:
                trend = "down"
            else:
                trend = "stable"
        else:
            evol = 100.0 if units > 0 else 0.0
            trend = "new" if units > 0 else "stable"

        demand_items.append(
            ProductDemandItemOut(
                product_id=entry["product_id"],
                sku=sku,
                product_name=entry["product_name"],
                total_units=units,
                orders_count=orders_cnt,
                share_percent=share,
                previous_period_units=prev_u,
                evolution_percent=evol,
                trend=trend,
                last_requested_at=entry["last_requested_at"],
            )
        )

    most_requested = sorted(
        demand_items,
        key=lambda x: (-x.total_units, -x.orders_count, x.product_name.lower()),
    )
    least_requested = sorted(
        demand_items,
        key=lambda x: (x.total_units, x.orders_count, x.product_name.lower()),
    )

    timeline = [
        DemandTimelinePointOut(
            date=b["date"],
            label=b["label"],
            units_requested=bucket_units[idx],
            orders_count=len(bucket_order_ids[idx]),
        )
        for idx, b in enumerate(buckets)
    ]

    # Enriquecer granular_rows con total de pedidos asociados del producto en el período
    orders_cnt_by_sku = {sku: len(entry["order_ids"]) for sku, entry in agg.items()}
    for row in granular_rows:
        row["orders_count_sku"] = orders_cnt_by_sku.get(row["sku"], 1)

    return (
        ProductDemandOut(
            period=period_cfg["period"],
            period_label=period_cfg["label"],
            window_start=window_start,
            window_end=window_end,
            total_units_requested=grand_total_units,
            total_completed_orders=period_orders_count,
            unique_products_count=len(demand_items),
            most_requested=most_requested,
            least_requested=least_requested,
            timeline=timeline,
        ),
        granular_rows,
    )


def _compute_user_summary(
    user: User,
    sessions: list[UserSession],
    user_orders_all: list[tuple[WorkOrder, datetime, int, int]],
    period_cfg: dict[str, Any],
    viewer_role: str,
    now: datetime,
) -> UserActivitySummaryOut:
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = now - timedelta(days=7)
    month_start = now - timedelta(days=30)
    window_start: datetime = period_cfg["window_start"]
    window_end: datetime = period_cfg["window_end"]

    total_duration = 0
    period_duration = 0
    period_sessions = 0
    today_duration = 0
    week_duration = 0
    sessions_7d = 0
    sessions_30d = 0
    active_days_30d: set[str] = set()
    has_online_session = False

    last_login: datetime | None = _as_utc(user.last_login_at)
    last_activity: datetime | None = _as_utc(user.last_seen_at)
    last_client_type: str | None = None

    for sess in sessions:
        started, ended, duration = _effective_session_bounds(sess, now)
        total_duration += duration
        today_duration += _overlap_seconds(started, ended, today_start, now)
        week_duration += _overlap_seconds(started, ended, week_start, now)

        ov_period = _overlap_seconds(started, ended, window_start, window_end)
        period_duration += ov_period
        if window_start <= started <= window_end or ov_period > 0:
            period_sessions += 1

        if started >= week_start or ended >= week_start:
            sessions_7d += 1
        if started >= month_start or ended >= month_start:
            sessions_30d += 1
            day_cursor = max(started, month_start).date()
            end_day = min(ended, now).date()
            while day_cursor <= end_day:
                active_days_30d.add(day_cursor.isoformat())
                day_cursor += timedelta(days=1)

        if is_session_effectively_online(sess, now=now):
            has_online_session = True

        if last_login is None or started > last_login:
            last_login = started
            last_client_type = sess.client_type or "web"
        elif last_client_type is None:
            last_client_type = sess.client_type or "web"

        sess_act = _as_utc(sess.last_activity_at) or ended
        if last_activity is None or sess_act > last_activity:
            last_activity = sess_act

    total_sessions = len(sessions)
    avg_session = int(round(total_duration / total_sessions)) if total_sessions > 0 else 0
    active_days_count = len(active_days_30d)
    avg_per_active_day = round(sessions_30d / active_days_count, 2) if active_days_count > 0 else 0.0
    is_online = has_online_session or compute_user_online(user, now=now)

    # Métricas de productividad de pedidos
    orders_all_cnt = len(user_orders_all)
    total_prep_all = sum(prep for _, _, prep, _ in user_orders_all)
    avg_prep_all = int(round(total_prep_all / orders_all_cnt)) if orders_all_cnt > 0 else 0

    period_orders = [
        (wo, dt, prep, units)
        for wo, dt, prep, units in user_orders_all
        if window_start <= dt <= window_end
    ]
    orders_period_cnt = len(period_orders)
    total_prep_period = sum(prep for _, _, prep, _ in period_orders)
    avg_prep_period = int(round(total_prep_period / orders_period_cnt)) if orders_period_cnt > 0 else 0
    units_period = sum(units for _, _, _, units in period_orders)

    return UserActivitySummaryOut(
        user_id=user.id,
        user_name=_display_name(user),
        full_name=user.full_name,
        email=user.email if viewer_role == "admin" else None,
        role=user.role,
        is_active=user.is_active,
        is_online=is_online,
        total_sessions=total_sessions,
        total_duration_seconds=total_duration,
        period_sessions_count=period_sessions,
        period_duration_seconds=period_duration,
        avg_session_seconds=avg_session,
        today_duration_seconds=today_duration,
        week_duration_seconds=week_duration,
        sessions_last_7_days=sessions_7d,
        sessions_last_30_days=sessions_30d,
        active_days_last_30_days=active_days_count,
        avg_sessions_per_active_day=avg_per_active_day,
        frequency_label=_frequency_label(sessions_7d, active_days_count),
        last_login_at=last_login,
        last_activity_at=last_activity,
        last_client_type=last_client_type,
        orders_completed_total=orders_all_cnt,
        orders_completed_period=orders_period_cnt,
        units_picked_period=units_period,
        avg_prep_seconds=avg_prep_period,
        total_prep_seconds=total_prep_period,
        avg_prep_seconds_all_time=avg_prep_all,
        total_prep_seconds_all_time=total_prep_all,
    )


def _build_activity_series(
    sessions: list[UserSession],
    completed_orders_meta: list[tuple[WorkOrder, datetime, int, int]],
    period_cfg: dict[str, Any],
    now: datetime,
) -> list[DailyActivityPoint]:
    points: list[DailyActivityPoint] = []
    for bucket in period_cfg["buckets"]:
        b_start: datetime = bucket["start"]
        b_end: datetime = bucket["end"]
        b_full_end: datetime = bucket["full_end"]

        b_duration = 0
        b_sessions = 0
        b_users: set[int] = set()

        for sess in sessions:
            started, ended, _ = _effective_session_bounds(sess, now)
            overlap = _overlap_seconds(started, ended, b_start, b_end)
            started_here = b_start <= started < b_full_end
            if overlap > 0 or started_here:
                b_duration += overlap
                if started_here:
                    b_sessions += 1
                b_users.add(sess.user_id)

        b_orders = 0
        b_units = 0
        for _, completed_at, _, units in completed_orders_meta:
            if b_start <= completed_at < b_full_end:
                b_orders += 1
                b_units += units

        points.append(
            DailyActivityPoint(
                date=bucket["date"],
                label=bucket["label"],
                duration_seconds=b_duration,
                sessions_count=b_sessions,
                active_users_count=len(b_users),
                orders_completed=b_orders,
                units_requested=b_units,
            )
        )
    return points


def _build_audit_log_query(
    db: Session,
    viewer: User,
    window_start: Optional[datetime] = None,
    action_type: Optional[str] = None,
    user_id: Optional[int] = None,
    search: Optional[str] = None,
    order_code: Optional[str] = None,
    work_order_number: Optional[str] = None,
):
    q = db.query(AuditLog)
    if viewer.role != "admin":
        q = q.filter(AuditLog.user_role != "admin")
    if window_start is not None:
        q = q.filter(AuditLog.created_at >= window_start)
    if action_type and action_type.strip().lower() != "all":
        q = q.filter(AuditLog.action_type == action_type.strip().lower())
    if user_id is not None:
        q = q.filter(AuditLog.user_id == user_id)
    if order_code and order_code.strip():
        q = q.filter(AuditLog.order_code.ilike(f"%{order_code.strip()}%"))
    if work_order_number and work_order_number.strip():
        q = q.filter(AuditLog.work_order_number.ilike(f"%{work_order_number.strip()}%"))
    if search and search.strip():
        like_term = f"%{search.strip()}%"
        q = q.filter(
            or_(
                AuditLog.description.ilike(like_term),
                AuditLog.user_name.ilike(like_term),
                AuditLog.entity_name.ilike(like_term),
                AuditLog.action_type.ilike(like_term),
                AuditLog.order_code.ilike(like_term),
                AuditLog.work_order_number.ilike(like_term),
            )
        )
    return q.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())


# ─── Endpoints ────────────────────────────────────────────────────────────────

@router.get(
    "/overview",
    response_model=ActivityOverviewOut,
    summary="Vista general de actividad, productividad, demanda y auditoría (Supervisor/Admin)",
)
def get_activity_overview(
    period: Optional[PeriodType] = Query(default=None, description="Período: daily | weekly | monthly | annual"),
    days: Optional[int] = Query(default=None, ge=1, le=365),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_supervisor_or_admin),
):
    now = datetime.now(timezone.utc)
    reconcile_stale_sessions(db, now=now)
    period_cfg = _resolve_period_window(period, days, now)

    users = _visible_users(db, current_user)
    user_by_id = {u.id: u for u in users}
    visible_ids = list(user_by_id.keys())
    email_to_user_id = {u.email.strip().lower(): u.id for u in users}

    sessions: list[UserSession] = []
    if visible_ids:
        sessions = (
            db.query(UserSession)
            .filter(UserSession.user_id.in_(visible_ids))
            .order_by(UserSession.started_at.desc())
            .all()
        )
    sessions_by_user: dict[int, list[UserSession]] = defaultdict(list)
    for sess in sessions:
        sessions_by_user[sess.user_id].append(sess)

    all_completed_orders = _load_completed_work_orders(db)
    orders_by_user: dict[int, list[tuple[WorkOrder, datetime, int, int]]] = defaultdict(list)
    visible_orders_meta: list[tuple[WorkOrder, datetime, int, int]] = []
    period_orders_meta: list[tuple[WorkOrder, datetime, int, int]] = []

    window_start: datetime = period_cfg["window_start"]
    window_end: datetime = period_cfg["window_end"]

    for wo in all_completed_orders:
        completed_at = _order_completed_timestamp(wo, now)
        prep_sec = _compute_order_prep_seconds(wo, completed_at)
        total_units = sum(int(it.quantity or 0) for it in (wo.items or []))
        performer_id = _resolve_order_performer_id(wo, email_to_user_id)

        meta = (wo, completed_at, prep_sec, total_units)
        if performer_id is not None and performer_id in user_by_id:
            orders_by_user[performer_id].append(meta)
            visible_orders_meta.append(meta)
        elif current_user.role == "admin":
            visible_orders_meta.append(meta)

        if window_start <= completed_at <= window_end:
            period_orders_meta.append(meta)

    user_summaries = [
        _compute_user_summary(
            u,
            sessions_by_user.get(u.id, []),
            orders_by_user.get(u.id, []),
            period_cfg,
            current_user.role,
            now,
        )
        for u in users
    ]
    user_summaries.sort(
        key=lambda u: (not u.is_online, -u.orders_completed_period, -u.total_duration_seconds, u.user_name.lower())
    )

    daily_activity = _build_activity_series(sessions, period_orders_meta, period_cfg, now)
    period_usage = sum(pt.duration_seconds for pt in daily_activity)

    sku_to_pid = {
        row.sku: row.id
        for row in db.query(ProductInventory.id, ProductInventory.sku).all()
    }
    product_demand, _ = _compute_product_demand(all_completed_orders, period_cfg, sku_to_pid, now)

    audit_q = _build_audit_log_query(db, current_user, window_start=window_start)
    audit_events_period = audit_q.count()
    recent_audit_rows = audit_q.limit(40).all()

    online_users = sum(1 for u in user_summaries if u.is_online)
    total_users = len(user_summaries)
    active_sessions_count = sum(1 for s in sessions if is_session_effectively_online(s, now=now))
    total_usage_seconds = sum(u.total_duration_seconds for u in user_summaries)

    total_orders_period = len(period_orders_meta)
    total_prep_period = sum(prep for _, _, prep, _ in period_orders_meta)
    avg_prep_period = int(round(total_prep_period / total_orders_period)) if total_orders_period > 0 else 0

    recent = [
        _serialize_session(s, user_by_id[s.user_id], now)
        for s in sessions[:25]
        if s.user_id in user_by_id
    ]

    return ActivityOverviewOut(
        summary=ActivityOverviewSummary(
            period=period_cfg["period"],
            period_label=period_cfg["label"],
            window_start=window_start,
            window_end=window_end,
            total_users=total_users,
            online_users=online_users,
            offline_users=max(0, total_users - online_users),
            active_sessions_count=active_sessions_count,
            total_sessions_count=len(sessions),
            total_usage_seconds=total_usage_seconds,
            period_usage_seconds=period_usage,
            session_timeout_seconds=SESSION_TIMEOUT_SECONDS,
            total_orders_completed_period=total_orders_period,
            total_orders_completed_all_time=len(all_completed_orders),
            avg_prep_seconds_period=avg_prep_period,
            total_prep_seconds_period=total_prep_period,
            total_units_requested_period=product_demand.total_units_requested,
            audit_events_period=audit_events_period,
        ),
        users=user_summaries,
        daily_activity=daily_activity,
        recent_activity=recent,
        product_demand=product_demand,
        recent_audit_logs=[_serialize_audit_log(r) for r in recent_audit_rows],
    )


@router.get(
    "/users/{user_id}",
    response_model=UserActivityDetailOut,
    summary="Detalle individual de actividad, productividad y auditoría de un usuario (Supervisor/Admin)",
)
def get_user_activity_detail(
    user_id: int,
    period: Optional[PeriodType] = Query(default=None),
    days: Optional[int] = Query(default=None, ge=1, le=365),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_supervisor_or_admin),
):
    now = datetime.now(timezone.utc)
    reconcile_stale_sessions(db, user_id=user_id, now=now)

    q = db.query(User).filter(User.id == user_id)
    if current_user.role != "admin":
        q = q.filter(User.role.in_(["supervisor", "operario"]))
    user = q.first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Usuario con id={user_id} no encontrado o sin permisos para consultarlo",
        )

    effective_days = days if (period is None and days is not None) else (None if period else 14)
    period_cfg = _resolve_period_window(period, effective_days, now)
    window_start: datetime = period_cfg["window_start"]
    window_end: datetime = period_cfg["window_end"]

    sessions = (
        db.query(UserSession)
        .filter(UserSession.user_id == user.id)
        .order_by(UserSession.started_at.desc())
        .all()
    )

    email_map = {user.email.strip().lower(): user.id}
    all_completed_orders = _load_completed_work_orders(db)
    user_orders_all: list[tuple[WorkOrder, datetime, int, int]] = []
    for wo in all_completed_orders:
        if _resolve_order_performer_id(wo, email_map) == user.id:
            completed_at = _order_completed_timestamp(wo, now)
            prep_sec = _compute_order_prep_seconds(wo, completed_at)
            units = sum(int(it.quantity or 0) for it in (wo.items or []))
            user_orders_all.append((wo, completed_at, prep_sec, units))

    user_orders_period = [
        m for m in user_orders_all if window_start <= m[1] <= window_end
    ]

    summary = _compute_user_summary(user, sessions, user_orders_all, period_cfg, current_user.role, now)
    daily_activity = _build_activity_series(sessions, user_orders_period, period_cfg, now)
    serialized_sessions = [_serialize_session(s, user, now) for s in sessions[:limit]]

    completed_orders_out = [
        CompletedOrderSummaryOut(
            id=wo.id,
            order_number=wo.order_number,
            source_order_id=wo.source_order_id,
            source_order_code=wo.source_order_code,
            status=wo.status,
            created_at=_as_utc(wo.created_at) or completed_at,
            dispatched_at=_as_utc(wo.dispatched_at),
            prep_seconds=prep_sec,
            total_units=units,
            items_count=len(wo.items or []),
            packages_count=wo.packages_count or 1,
        )
        for wo, completed_at, prep_sec, units in user_orders_period[:limit]
    ]

    user_audit_rows = (
        _build_audit_log_query(db, current_user, window_start=window_start, user_id=user.id)
        .limit(limit)
        .all()
    )

    return UserActivityDetailOut(
        user=summary,
        period=period_cfg["period"],
        period_label=period_cfg["label"],
        daily_activity=daily_activity,
        sessions=serialized_sessions,
        completed_orders=completed_orders_out,
        audit_logs=[_serialize_audit_log(r) for r in user_audit_rows],
    )


@router.get(
    "/sessions",
    response_model=List[SessionLogOut],
    summary="Listar log histórico de sesiones (Supervisor/Admin)",
)
def list_activity_sessions(
    user_id: Optional[int] = Query(default=None),
    session_status: Optional[str] = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_supervisor_or_admin),
):
    now = datetime.now(timezone.utc)
    reconcile_stale_sessions(db, user_id=user_id, now=now)

    users = _visible_users(db, current_user)
    user_by_id = {u.id: u for u in users}
    if user_id is not None and user_id not in user_by_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Usuario con id={user_id} no encontrado o sin permisos",
        )

    target_ids = [user_id] if user_id is not None else list(user_by_id.keys())
    if not target_ids:
        return []

    q = db.query(UserSession).filter(UserSession.user_id.in_(target_ids))
    if session_status:
        q = q.filter(UserSession.status == session_status.strip().lower())

    rows = q.order_by(UserSession.started_at.desc()).limit(limit).all()
    return [_serialize_session(s, user_by_id[s.user_id], now) for s in rows if s.user_id in user_by_id]


@router.get(
    "/audit-logs",
    response_model=List[AuditLogOut],
    summary="Consultar registro permanente de auditoría (LOG) (Supervisor/Admin)",
)
def list_audit_logs(
    period: Optional[Literal["daily", "weekly", "monthly", "annual", "all"]] = Query(default="weekly"),
    action_type: Optional[str] = Query(default=None),
    user_id: Optional[int] = Query(default=None),
    search: Optional[str] = Query(default=None),
    order_code: Optional[str] = Query(default=None, description="Filtrar eventos vinculados a un código de orden (ORD-XXXX)"),
    work_order_number: Optional[str] = Query(default=None, description="Filtrar eventos vinculados a un pedido (WO-XXXX)"),
    limit: int = Query(default=150, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_supervisor_or_admin),
):
    now = datetime.now(timezone.utc)
    window_start: Optional[datetime] = None
    if period and period != "all":
        window_start = _resolve_period_window(period, None, now)["window_start"]

    rows = (
        _build_audit_log_query(
            db,
            current_user,
            window_start=window_start,
            action_type=action_type,
            user_id=user_id,
            search=search,
            order_code=order_code,
            work_order_number=work_order_number,
        )
        .limit(limit)
        .all()
    )
    return [_serialize_audit_log(r) for r in rows]


@router.get(
    "/demand",
    response_model=ProductDemandOut,
    summary="Estadísticas de demanda de productos más y menos solicitados (Supervisor/Admin)",
)
def get_product_demand(
    period: PeriodType = Query(default="weekly"),
    db: Session = Depends(get_db),
    _: User = Depends(require_supervisor_or_admin),
):
    now = datetime.now(timezone.utc)
    period_cfg = _resolve_period_window(period, None, now)
    completed_orders = _load_completed_work_orders(db)
    sku_to_pid = {
        row.sku: row.id
        for row in db.query(ProductInventory.id, ProductInventory.sku).all()
    }
    demand, _ = _compute_product_demand(completed_orders, period_cfg, sku_to_pid, now)
    return demand


# ─── Exportación BI (EXCLUSIVA PARA SUPERVISOR) ───────────────────────────────

@router.get(
    "/export",
    summary="Exportar métricas de usuarios, productos, inventario y demanda en Excel o CSV para Power BI (EXCLUSIVO Supervisor)",
)
def export_activity_report(
    export_format: Literal["xlsx", "csv"] = Query(default="xlsx", alias="format"),
    period: PeriodType = Query(default="weekly"),
    dataset: Literal[
        "all",
        "usuarios",
        "pedidos",
        "metricas",
        "productos",
        "actividad",
        "inventario",
        "demanda",
        "demanda_detalle",
        "sesiones",
    ] = Query(default="all"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_supervisor_only),
):
    """
    Genera y descarga el reporte estructurado para Microsoft Power BI / Excel.
    Control de acceso estricto: SOLO usuarios con rol 'supervisor' pueden ejecutar esta descarga.
    """
    now = datetime.now(timezone.utc)
    reconcile_stale_sessions(db, now=now)
    period_cfg = _resolve_period_window(period, None, now)
    window_start: datetime = period_cfg["window_start"]
    window_end: datetime = period_cfg["window_end"]
    period_label: str = period_cfg["label"]

    users = _visible_users(db, current_user)
    user_by_id = {u.id: u for u in users}
    visible_ids = list(user_by_id.keys())
    email_to_user_id = {u.email.strip().lower(): u.id for u in users}
    user_by_email = {u.email.strip().lower(): u for u in users}

    sessions: list[UserSession] = []
    if visible_ids:
        sessions = (
            db.query(UserSession)
            .filter(UserSession.user_id.in_(visible_ids))
            .order_by(UserSession.started_at.desc())
            .all()
        )
    sessions_by_user: dict[int, list[UserSession]] = defaultdict(list)
    for s in sessions:
        sessions_by_user[s.user_id].append(s)

    all_completed_orders = _load_completed_work_orders(db)
    orders_by_user: dict[int, list[tuple[WorkOrder, datetime, int, int]]] = defaultdict(list)
    for wo in all_completed_orders:
        completed_at = _order_completed_timestamp(wo, now)
        prep_sec = _compute_order_prep_seconds(wo, completed_at)
        units = sum(int(it.quantity or 0) for it in (wo.items or []))
        performer_id = _resolve_order_performer_id(wo, email_to_user_id)
        if performer_id is not None and performer_id in user_by_id:
            orders_by_user[performer_id].append((wo, completed_at, prep_sec, units))

    user_summaries = [
        _compute_user_summary(
            u,
            sessions_by_user.get(u.id, []),
            orders_by_user.get(u.id, []),
            period_cfg,
            current_user.role,
            now,
        )
        for u in users
    ]

    # 1. Dataset: Usuarios
    usuarios_headers = [
        "ID Usuario",
        "Nombre",
        "Rol",
        "Estado Cuenta",
        "Conectado Ahora",
        "Total Sesiones Históricas",
        "Sesiones Período",
        "Tiempo Conectado Período (min)",
        "Tiempo Conectado Total (min)",
        "Último Inicio de Sesión",
        "Última Actividad",
        "Período de Análisis",
    ]
    usuarios_rows = [
        [
            u.user_id,
            u.user_name,
            format_role_label(u.role),
            "Activo" if u.is_active else "Inactivo",
            "Sí" if u.is_online else "No",
            u.total_sessions,
            u.period_sessions_count,
            round(u.period_duration_seconds / 60.0, 2),
            round(u.total_duration_seconds / 60.0, 2),
            format_iso_dt(u.last_login_at),
            format_iso_dt(u.last_activity_at),
            period_label,
        ]
        for u in user_summaries
    ]

    # 2. Dataset: Pedidos (todos los pedidos del período para trazabilidad)
    all_period_orders = (
        db.query(WorkOrder)
        .options(joinedload(WorkOrder.items), joinedload(WorkOrder.status_history))
        .filter(
            or_(
                WorkOrder.dispatched_at >= window_start,
                WorkOrder.created_at >= window_start,
            )
        )
        .order_by(WorkOrder.created_at.desc(), WorkOrder.id.desc())
        .all()
    )
    pedidos_headers = [
        "ID Pedido",
        "N° Pedido",
        "N° Orden Asociada",
        "Estado",
        "Responsable Completado",
        "Rol Responsable",
        "Operario Asignado",
        "Fecha Creación",
        "Fecha Completado",
        "Tiempo Preparación (seg)",
        "Tiempo Preparación (min)",
        "Total Unidades",
        "Cantidad Ítems",
        "Bultos",
        "Período de Análisis",
    ]
    pedidos_rows = []
    for wo in all_period_orders:
        is_completed = wo.status in COMPLETED_ORDER_STATUSES
        completed_at = _order_completed_timestamp(wo, now) if is_completed else None
        prep_sec = _compute_order_prep_seconds(wo, completed_at) if (is_completed and completed_at) else 0
        perf_id = _resolve_order_performer_id(wo, email_to_user_id) if is_completed else None
        perf_user = user_by_id.get(perf_id) if perf_id is not None else None
        assigned_user = (
            user_by_id.get(wo.assigned_operario_id)
            if wo.assigned_operario_id in user_by_id
            else (user_by_email.get((wo.assigned_operario_email or "").strip().lower()))
        )
        total_units = sum(int(it.quantity or 0) for it in (wo.items or []))
        pedidos_rows.append([
            wo.id,
            wo.order_number,
            wo.source_order_code or "",
            wo.status,
            _display_name(perf_user) if perf_user else ("—" if not is_completed else "Usuario del sistema"),
            format_role_label(perf_user.role) if perf_user else "—",
            _display_name(assigned_user) if assigned_user else "Sin asignar",
            format_iso_dt(_as_utc(wo.created_at)),
            format_iso_dt(_as_utc(wo.dispatched_at)),
            prep_sec,
            round(prep_sec / 60.0, 2),
            total_units,
            len(wo.items or []),
            wo.packages_count or 0,
            period_label,
        ])

    # 3. Dataset: Métricas de rendimiento
    metricas_headers = [
        "ID Usuario",
        "Nombre",
        "Rol",
        "Pedidos Completados (Período)",
        "Total Pedidos Históricos",
        "Unidades Preparadas (Período)",
        "Tiempo Promedio Preparación (seg)",
        "Tiempo Promedio Preparación (min)",
        "Tiempo Total Preparación (seg)",
        "Tiempo Total Preparación (min)",
        "Sesiones (Período)",
        "Tiempo Conectado Período (min)",
        "Período de Análisis",
    ]
    metricas_rows = [
        [
            u.user_id,
            u.user_name,
            format_role_label(u.role),
            u.orders_completed_period,
            u.orders_completed_total,
            u.units_picked_period,
            u.avg_prep_seconds,
            round(u.avg_prep_seconds / 60.0, 2),
            u.total_prep_seconds,
            round(u.total_prep_seconds / 60.0, 2),
            u.period_sessions_count,
            round(u.period_duration_seconds / 60.0, 2),
            period_label,
        ]
        for u in user_summaries
    ]

    # 4. Dataset: Actividad (LOG)
    audit_rows_db = (
        _build_audit_log_query(db, current_user, window_start=window_start)
        .limit(5000)
        .all()
    )
    actividad_headers = [
        "ID Log",
        "Fecha y Hora",
        "ID Usuario",
        "Usuario",
        "Rol",
        "Tipo Acción",
        "Acción",
        "Descripción",
        "N° Orden",
        "N° Pedido",
        "Tipo Elemento",
        "ID Elemento",
        "Elemento Afectado",
        "Cantidad Modificada",
        "Período de Análisis",
    ]
    actividad_rows = [
        [
            a.id,
            format_iso_dt(_as_utc(a.created_at)),
            a.user_id,
            a.user_name,
            format_role_label(a.user_role),
            a.action_type,
            ACTION_LABELS_ES.get(a.action_type, a.action_type),
            a.description,
            a.order_code or "",
            a.work_order_number or "",
            a.entity_type or "",
            a.entity_id or "",
            a.entity_name or "",
            a.quantity_delta if a.quantity_delta is not None else "",
            period_label,
        ]
        for a in audit_rows_db
    ]

    # 5. Dataset: Movimientos de inventario (Bajas de stock + Putaway + Recepciones)
    inventario_headers = [
        "ID Movimiento",
        "Tipo Movimiento",
        "Fecha y Hora",
        "SKU",
        "Producto",
        "Usuario",
        "Rol",
        "Cantidad Modificada",
        "Stock Anterior",
        "Stock Actual",
        "Origen",
        "Destino",
        "Motivo / Notas",
        "Período de Análisis",
    ]
    inventario_events: list[tuple[datetime, list[Any]]] = []

    adjustments_db = (
        db.query(InventoryStockAdjustment)
        .filter(
            InventoryStockAdjustment.created_at >= window_start,
            InventoryStockAdjustment.user_role != "admin",
        )
        .order_by(InventoryStockAdjustment.created_at.desc())
        .all()
    )
    for adj in adjustments_db:
        ts = _as_utc(adj.created_at) or now
        inventario_events.append((
            ts,
            [
                f"ADJ-{adj.id}",
                "Baja de stock",
                format_iso_dt(ts),
                adj.sku,
                adj.product_name,
                adj.user_name,
                format_role_label(adj.user_role),
                -adj.quantity_removed,
                adj.previous_stock,
                adj.resulting_stock,
                "Inventario físico",
                "Baja registrada",
                adj.reason_full,
                period_label,
            ],
        ))

    putaways_db = (
        db.query(PutawayMovement)
        .filter(PutawayMovement.created_at >= window_start)
        .order_by(PutawayMovement.created_at.desc())
        .all()
    )
    for mv in putaways_db:
        perf = user_by_id.get(mv.performed_by_id) if mv.performed_by_id else None
        if mv.performed_by_id and perf is None:
            continue
        ts = _as_utc(mv.created_at) or now
        inventario_events.append((
            ts,
            [
                f"PUT-{mv.id}",
                "Putaway / Traslado",
                format_iso_dt(ts),
                mv.sku,
                mv.product_name,
                _display_name(perf) if perf else "Usuario",
                format_role_label(perf.role) if perf else "—",
                mv.quantity,
                "",
                "",
                mv.source_location_code or "Sin ubicar",
                mv.destination_location_code,
                mv.notes or "",
                period_label,
            ],
        ))

    receptions_db = (
        db.query(PendingReception)
        .filter(
            PendingReception.status.in_(["completed", "partial"]),
            PendingReception.received_at.isnot(None),
            PendingReception.received_at >= window_start,
        )
        .order_by(PendingReception.received_at.desc())
        .all()
    )
    prod_name_by_sku = {
        row.sku: row.product_name
        for row in db.query(ProductInventory.sku, ProductInventory.product_name).all()
    }
    for rec in receptions_db:
        perf = user_by_id.get(rec.received_by_id) if rec.received_by_id else None
        if rec.received_by_id and perf is None:
            continue
        ts = _as_utc(rec.received_at) or now
        inventario_events.append((
            ts,
            [
                f"REC-{rec.id}",
                "Recepción de stock",
                format_iso_dt(ts),
                rec.sku,
                prod_name_by_sku.get(rec.sku, rec.sku),
                _display_name(perf) if perf else "Usuario",
                format_role_label(perf.role) if perf else "—",
                rec.received_quantity,
                "",
                "",
                "Proveedor",
                "Inventario físico",
                rec.notes or f"Esperado: {rec.expected_quantity}",
                period_label,
            ],
        ))

    inventario_events.sort(key=lambda item: item[0], reverse=True)
    inventario_rows = [row for _, row in inventario_events]

    # 6. Dataset: Demanda de productos (resumen + detalle por pedido para Power BI)
    sku_to_pid = {
        row.sku: row.id
        for row in db.query(ProductInventory.id, ProductInventory.sku).all()
    }
    demand_out, granular_demand = _compute_product_demand(all_completed_orders, period_cfg, sku_to_pid, now)

    demanda_headers = [
        "ID Producto",
        "SKU",
        "Nombre Producto",
        "Unidades Solicitadas",
        "N° Pedidos Asociados",
        "% Participación",
        "Unidades Período Anterior",
        "Evolución (%)",
        "Tendencia",
        "Fecha de Solicitud",
        "Período de Análisis",
    ]
    trend_labels_es = {
        "up": "En alza",
        "down": "A la baja",
        "stable": "Estable",
        "new": "Nuevo en período",
    }
    demanda_rows = [
        [
            d.product_id if d.product_id is not None else "",
            d.sku,
            d.product_name,
            d.total_units,
            d.orders_count,
            d.share_percent,
            d.previous_period_units,
            d.evolution_percent,
            trend_labels_es.get(d.trend, d.trend),
            format_iso_dt(d.last_requested_at),
            period_label,
        ]
        for d in demand_out.most_requested
    ]

    demanda_detalle_headers = [
        "ID Producto",
        "SKU",
        "Nombre Producto",
        "Unidades Solicitadas",
        "N° Pedido",
        "N° Orden Asociada",
        "N° Pedidos Asociados",
        "Fecha de Solicitud",
        "Período de Análisis",
    ]
    demanda_detalle_rows = [
        [
            r["product_id"] if r["product_id"] is not None else "",
            r["sku"],
            r["product_name"],
            r["units_requested"],
            r["order_number"],
            r.get("source_order_code", ""),
            r["orders_count_sku"],
            format_iso_dt(r["requested_at"]),
            r["period_label"],
        ]
        for r in granular_demand
    ]

    # 7. Dataset: Sesiones históricas del período
    sesiones_headers = [
        "ID Sesión",
        "ID Usuario",
        "Usuario",
        "Rol",
        "Cliente",
        "Inicio",
        "Última Actividad",
        "Término",
        "Duración (seg)",
        "Duración (min)",
        "Estado",
        "Motivo Desconexión",
        "Período de Análisis",
    ]
    sesiones_rows = []
    for s in sessions:
        started, ended, dur = _effective_session_bounds(s, now)
        if ended < window_start:
            continue
        u = user_by_id.get(s.user_id)
        if not u:
            continue
        sesiones_rows.append([
            s.id,
            u.id,
            _display_name(u),
            format_role_label(u.role),
            s.client_type or "web",
            format_iso_dt(started),
            format_iso_dt(_as_utc(s.last_activity_at)),
            format_iso_dt(_as_utc(s.ended_at)),
            dur,
            round(dur / 60.0, 2),
            s.status,
            s.disconnect_reason or "",
            period_label,
        ])

    # 8. Dataset: Métricas completas de productos (catálogo + stock + valorización + demanda + rotación)
    ACTIVE_RESERVED_STATUSES = [
        "pending",
        "waiting_stock",
        "por_asignar",
        "assigned",
        "in_preparation",
        "in_progress",
    ]
    reserved_rows = db.execute(
        select(WorkOrderItem.sku, func.coalesce(func.sum(WorkOrderItem.quantity), 0).label("reserved"))
        .join(WorkOrder, WorkOrder.id == WorkOrderItem.work_order_id)
        .where(WorkOrder.status.in_(ACTIVE_RESERVED_STATUSES))
        .group_by(WorkOrderItem.sku)
    ).all()
    reserved_by_sku = {r.sku: int(r.reserved or 0) for r in reserved_rows}

    all_time_units_by_sku: dict[str, int] = defaultdict(int)
    all_time_orders_by_sku: dict[str, set[int]] = defaultdict(set)
    for wo in all_completed_orders:
        for item in (wo.items or []):
            all_time_units_by_sku[item.sku] += int(item.quantity or 0)
            all_time_orders_by_sku[item.sku].add(wo.id)

    demand_by_sku = {d.sku: d for d in demand_out.most_requested}
    deducted_period_by_sku: dict[str, int] = defaultdict(int)
    for adj in adjustments_db:
        deducted_period_by_sku[adj.sku] += int(adj.quantity_removed or 0)
    received_period_by_sku: dict[str, int] = defaultdict(int)
    for rec in receptions_db:
        received_period_by_sku[rec.sku] += int(rec.received_quantity or 0)

    stock_status_labels_es = {
        "healthy": "Saludable",
        "warning": "Advertencia",
        "critical": "Crítico",
    }

    productos_headers = [
        "ID Producto",
        "SKU",
        "Nombre Producto",
        "Ubicación Bodega",
        "Stock Físico",
        "Stock Reservado",
        "Stock Disponible",
        "Por Llegar",
        "Punto de Reorden",
        "Umbral Advertencia",
        "Estado Stock",
        "Precio Unitario",
        "Valorización Stock Físico",
        "Valorización Disponible",
        "Unidades Solicitadas (Período)",
        "Pedidos Completados (Período)",
        "Ingresos Estimados (Período)",
        "% Participación Demanda",
        "Evolución Demanda (%)",
        "Unidades Solicitadas (Histórico)",
        "Pedidos Completados (Histórico)",
        "Bajas de Stock (Período)",
        "Recepciones Confirmadas (Período)",
        "Rotación Estimada (%)",
        "Peso Unitario (kg)",
        "Volumen Estimado",
        "Última Actualización",
        "Período de Análisis",
    ]
    all_products_db = db.query(ProductInventory).order_by(ProductInventory.sku.asc()).all()
    productos_rows = []
    for p in all_products_db:
        res_qty = reserved_by_sku.get(p.sku, 0)
        avail_qty = max(0, int(p.stock_quantity or 0) - res_qty)
        st_code = compute_stock_status(avail_qty, p.reorder_point)
        warn_th = get_warning_threshold(p.reorder_point)
        u_price = float(p.unit_price or 0)
        dem = demand_by_sku.get(p.sku)
        period_u = dem.total_units if dem else 0
        period_ord = dem.orders_count if dem else 0
        share_pct = dem.share_percent if dem else 0.0
        evol_pct = dem.evolution_percent if dem else 0.0
        hist_u = all_time_units_by_sku.get(p.sku, 0)
        hist_ord = len(all_time_orders_by_sku.get(p.sku, set()))
        ded_u = deducted_period_by_sku.get(p.sku, 0)
        rec_u = received_period_by_sku.get(p.sku, 0)
        denom = max(1, int(p.stock_quantity or 0) + period_u)
        rotation_pct = round((period_u / denom) * 100.0, 2) if period_u > 0 else 0.0
        est_vol = float(p.estimated_volume) if p.estimated_volume is not None else (
            round(float(p.length) * float(p.width) * float(p.height), 2)
            if p.length and p.width and p.height else ""
        )
        productos_rows.append([
            p.id,
            p.sku,
            p.product_name,
            p.warehouse_location or "Sin ubicación",
            int(p.stock_quantity or 0),
            res_qty,
            avail_qty,
            int(p.pending_quantity or 0),
            int(p.reorder_point or 0),
            warn_th,
            stock_status_labels_es.get(st_code, st_code),
            round(u_price, 2),
            round(int(p.stock_quantity or 0) * u_price, 2),
            round(avail_qty * u_price, 2),
            period_u,
            period_ord,
            round(period_u * u_price, 2),
            share_pct,
            evol_pct,
            hist_u,
            hist_ord,
            ded_u,
            rec_u,
            rotation_pct,
            float(p.weight) if p.weight is not None else "",
            est_vol,
            format_iso_dt(_as_utc(p.updated_at)),
            period_label,
        ])

    all_datasets = {
        "usuarios": (usuarios_headers, usuarios_rows),
        "pedidos": (pedidos_headers, pedidos_rows),
        "metricas": (metricas_headers, metricas_rows),
        "productos": (productos_headers, productos_rows),
        "actividad": (actividad_headers, actividad_rows),
        "inventario": (inventario_headers, inventario_rows),
        "demanda": (demanda_headers, demanda_rows),
        "demanda_detalle": (demanda_detalle_headers, demanda_detalle_rows),
        "sesiones": (sesiones_headers, sesiones_rows),
    }

    # Registrar auditoría de la exportación
    record_audit_log(
        db,
        current_user,
        action_type="export_bi",
        description=(
            f"El usuario {format_user_display_name(current_user)} ({format_role_label(current_user.role)}) "
            f"exportó reporte BI en formato {export_format.upper()} (período: {period_label}, dataset: {dataset})."
        ),
        entity_type="bi_export",
        entity_name=f"{export_format.upper()} — {period_label}",
        metadata={"format": export_format, "period": period, "dataset": dataset},
        commit=True,
    )

    stamp = now.strftime("%Y%m%d_%H%M")
    if export_format == "xlsx":
        if dataset == "productos":
            selected_xlsx = {
                k: all_datasets[k]
                for k in ("productos", "demanda", "demanda_detalle", "inventario")
            }
            content = build_excel_workbook(selected_xlsx)
            filename = f"SmartWMS_Productos_{period}_{stamp}.xlsx"
        else:
            content = build_excel_workbook(all_datasets)
            filename = f"SmartWMS_BI_{period}_{stamp}.xlsx"
        return Response(
            content=content,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Access-Control-Expose-Headers": "Content-Disposition",
            },
        )

    if dataset == "all":
        content = build_csv_zip_bundle(all_datasets)
        filename = f"SmartWMS_BI_CSV_{period}_{stamp}.zip"
        return Response(
            content=content,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Access-Control-Expose-Headers": "Content-Disposition",
            },
        )

    headers_csv, rows_csv = all_datasets[dataset]
    csv_name = DATASET_DEFINITIONS[dataset][1].replace(".csv", f"_{period}_{stamp}.csv")
    content = build_csv_bytes(headers_csv, rows_csv)
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{csv_name}"',
            "Access-Control-Expose-Headers": "Content-Disposition",
        },
    )
