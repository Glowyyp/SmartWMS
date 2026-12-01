"""
models/stock_adjustment.py — Registro permanente de disminuciones (bajas) de stock físico.

Cada operación de "Restar stock" exige un motivo obligatorio, valida disponibilidad bajo
bloqueo transaccional, soporta clave de idempotencia anti-duplicados y genera un AuditLog.
"""

from __future__ import annotations

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Integer, String, Text, func

from app.database import Base


class InventoryStockAdjustment(Base):
    __tablename__ = "inventory_stock_adjustments"
    __table_args__ = (
        CheckConstraint("quantity_removed > 0", name="chk_adjustment_qty_positive"),
        CheckConstraint("previous_stock >= 0", name="chk_adjustment_prev_non_negative"),
        CheckConstraint("resulting_stock >= 0", name="chk_adjustment_result_non_negative"),
    )

    id = Column(Integer, primary_key=True, index=True)

    product_id = Column(
        Integer,
        ForeignKey("product_inventory.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    sku = Column(String(100), nullable=False, index=True)
    product_name = Column(String(300), nullable=False)

    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    user_name = Column(String(200), nullable=False)
    user_email = Column(String(254), nullable=True)
    user_role = Column(String(50), nullable=False)

    quantity_removed = Column(Integer, nullable=False)
    previous_stock = Column(Integer, nullable=False)
    resulting_stock = Column(Integer, nullable=False)

    reason_category = Column(String(100), nullable=False)
    reason_detail = Column(Text, nullable=True)
    reason_full = Column(Text, nullable=False)

    # Clave única opcional enviada por el cliente para evitar ejecuciones duplicadas
    idempotency_key = Column(String(100), unique=True, nullable=True, index=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)

    def __repr__(self) -> str:
        return (
            f"<InventoryStockAdjustment id={self.id} sku={self.sku} "
            f"-{self.quantity_removed} ({self.previous_stock}->{self.resulting_stock})>"
        )
