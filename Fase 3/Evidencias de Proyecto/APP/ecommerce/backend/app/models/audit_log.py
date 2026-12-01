"""
models/audit_log.py — Registro de Auditoría (LOG) permanente de acciones del sistema.

Almacena de forma inmutable cada acción relevante ejecutada por los usuarios:
  - Bajas de stock físico (con motivo, stock anterior y resultante)
  - Creación, edición, despacho y cancelación de pedidos
  - Creación, edición y eliminación de productos
  - Recepciones, movimientos Putaway, cambios de Layout, inicio/cierre de sesión y exportaciones BI
"""

from __future__ import annotations

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text, func

from app.database import Base


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(Integer, primary_key=True, index=True)

    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    user_name = Column(String(200), nullable=False)
    user_email = Column(String(254), nullable=True)
    user_role = Column(String(50), nullable=False, index=True)

    # Tipo de acción normalizado (ej: stock_deduction, work_order_dispatched, product_updated, etc.)
    action_type = Column(String(60), nullable=False, index=True)

    # Descripción legible completa de la acción
    description = Column(Text, nullable=False)

    # Elemento afectado
    entity_type = Column(String(50), nullable=True, index=True)
    entity_id = Column(String(100), nullable=True, index=True)
    entity_name = Column(String(300), nullable=True)

    # Cantidad modificada (cuando corresponda, ej. -5 para baja de stock, +20 para recepción)
    quantity_delta = Column(Integer, nullable=True)

    # Vínculos explícitos con Órdenes y Pedidos para consultas de trazabilidad y análisis
    order_id = Column(Integer, nullable=True, index=True)
    order_code = Column(String(100), nullable=True, index=True)
    work_order_id = Column(Integer, nullable=True, index=True)
    work_order_number = Column(String(30), nullable=True, index=True)

    # Metadatos adicionales en formato JSON (stock anterior/resultante, motivo, etc.)
    metadata_json = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)

    def __repr__(self) -> str:
        return f"<AuditLog id={self.id} action={self.action_type} user={self.user_name}>"
