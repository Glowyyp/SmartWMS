"""
core/sequences.py — Generación atómica y segura de identificadores secuenciales (ORD-XXXX, WO-XXXX).

Características:
- Monotónica y persistente en `code_sequences`: nunca reutiliza números de órdenes o pedidos
  eliminados o cancelados.
- Segura bajo concurrencia simultánea:
  - En PostgreSQL bloquea la fila de secuencia con `SELECT ... FOR UPDATE`.
  - En SQLite utiliza bloqueo en proceso + transacción atómica separada o en sesión con reintentos
    para evitar colisiones bajo hilos simultáneos.
- Compatible con registros históricos (ignora IDs largos antiguos como ORD-1796094550733-0001
  al inicializar el piso de la secuencia corta ORD-0001).
"""

from __future__ import annotations

import re
import threading
from typing import Callable

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.models.order import Order
from app.models.sequence import CodeSequence
from app.models.work_order import WorkOrder

_SHORT_ORD_RE = re.compile(r"^ORD-(\d{1,6})$", re.IGNORECASE)
_WO_NUM_RE = re.compile(r"^WO-(\d+)$", re.IGNORECASE)

# Lock intra-proceso por clave para serializar SQLite cuando múltiples hilos crean órdenes simultáneamente
_SEQ_LOCKS: dict[str, threading.Lock] = {
    "order": threading.Lock(),
    "work_order": threading.Lock(),
}
_GLOBAL_LOCK = threading.Lock()


def _get_lock(key: str) -> threading.Lock:
    with _GLOBAL_LOCK:
        lock = _SEQ_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _SEQ_LOCKS[key] = lock
        return lock


def _compute_existing_order_floor(db: Session) -> int:
    max_num = 0
    rows = db.execute(select(Order.external_order_id)).scalars().all()
    for code in rows:
        if not code:
            continue
        m = _SHORT_ORD_RE.match(code.strip())
        if m:
            val = int(m.group(1))
            if val > max_num:
                max_num = val
    return max_num


def _compute_existing_work_order_floor(db: Session) -> int:
    max_num = 0
    rows = db.execute(select(WorkOrder.order_number)).scalars().all()
    for code in rows:
        if not code:
            continue
        m = _WO_NUM_RE.match(code.strip())
        if m:
            val = int(m.group(1))
            if val > max_num:
                max_num = val
    return max_num


def _next_sequence_value(
    db: Session,
    key: str,
    floor_fn: Callable[[Session], int],
    exists_fn: Callable[[Session, int], bool],
) -> int:
    """
    Obtiene e incrementa atómicamente el contador persistente `key`.
    Usa una transacción independiente sobre `engine` para garantizar que el incremento
    sea inmediatamente visible a otras sesiones concurrentes y que nunca se pierda ni duplique
    incluso si dos hilos operan al mismo tiempo.
    """
    from app.database import SessionLocal

    lock = _get_lock(key)
    with lock:
        for _ in range(12):
            seq_db = SessionLocal()
            try:
                dialect = seq_db.bind.dialect.name if seq_db.bind is not None else ""
                if dialect == "sqlite":
                    seq_db.execute(text("BEGIN IMMEDIATE"))

                row = seq_db.execute(
                    select(CodeSequence)
                    .where(CodeSequence.key == key)
                    .with_for_update()
                ).scalar_one_or_none()

                if row is None:
                    initial_floor = floor_fn(seq_db)
                    row = CodeSequence(key=key, last_value=initial_floor)
                    seq_db.add(row)
                    seq_db.flush()

                # Garantizar que nunca colisione con ningún código ya existente
                candidate = max(row.last_value, floor_fn(seq_db)) + 1
                while exists_fn(seq_db, candidate) or exists_fn(db, candidate):
                    candidate += 1

                row.last_value = candidate
                seq_db.commit()
                return candidate
            except (IntegrityError, OperationalError):
                seq_db.rollback()
            finally:
                seq_db.close()

        # Fallback extremo dentro de la sesión actual si hubiese contención extrema
        row = db.execute(
            select(CodeSequence).where(CodeSequence.key == key).with_for_update()
        ).scalar_one_or_none()
        if row is None:
            row = CodeSequence(key=key, last_value=floor_fn(db))
            db.add(row)
            db.flush()
        candidate = max(row.last_value, floor_fn(db)) + 1
        while exists_fn(db, candidate):
            candidate += 1
        row.last_value = candidate
        db.flush()
        return candidate


def format_order_code(num: int) -> str:
    return f"ORD-{num:04d}"


def format_work_order_number(num: int) -> str:
    return f"WO-{num:04d}"


def next_order_code(db: Session) -> str:
    """Genera el próximo código único de orden con formato ORD-0001, ORD-0002, ..."""
    val = _next_sequence_value(
        db=db,
        key="order",
        floor_fn=_compute_existing_order_floor,
        exists_fn=lambda s, n: s.execute(
            select(Order.id).where(Order.external_order_id == format_order_code(n))
        ).first() is not None,
    )
    return format_order_code(val)


def next_work_order_number(db: Session) -> str:
    """Genera el próximo número único de pedido de bodega con formato WO-0001, WO-0002, ..."""
    val = _next_sequence_value(
        db=db,
        key="work_order",
        floor_fn=_compute_existing_work_order_floor,
        exists_fn=lambda s, n: s.execute(
            select(WorkOrder.id).where(WorkOrder.order_number == format_work_order_number(n))
        ).first() is not None,
    )
    return format_work_order_number(val)
