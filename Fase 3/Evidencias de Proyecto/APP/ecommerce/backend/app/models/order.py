"""
models/order.py — Modelo ORM para la tabla de Órdenes y su historial de estados.

Estados canónicos de una Orden:
  - pending      → Pendiente (creada, sin pedidos en preparación)
  - processing   → En proceso (al menos un pedido en preparación o parcialmente completado)
  - completed    → Finalizada (todos los pedidos activos asociados completados)
  - with_issues  → Con inconvenientes (problema operativo/stock, motivo obligatorio)
  - delayed      → Demorada (retraso operativo, motivo obligatorio)
  - cancelled    → Cancelada (motivo obligatorio, historial conservado)

Compatibilidad histórica:
  - `external_order_id` almacena el nuevo código corto `ORD-0001` para órdenes nuevas,
    conservando intactos los códigos antiguos en registros históricos.
  - `source_external_id` conserva el ID crudo del webhook origen para idempotencia.
"""

from datetime import datetime
from sqlalchemy import Column, Integer, String, Numeric, DateTime, ForeignKey, Text, func
from sqlalchemy.orm import relationship
from app.database import Base


class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)

    # Código visible de la orden: ORD-0001, ORD-0002, ... (en históricas conserva el original)
    external_order_id = Column(String(100), unique=True, nullable=False, index=True)

    # Identificador externo original enviado por el emisor webhook (para idempotencia)
    source_external_id = Column(String(100), unique=True, nullable=True, index=True)

    # Datos del cliente
    customer_id = Column(String(100), nullable=False)
    customer_name = Column(String(200), nullable=False)
    customer_email = Column(String(254), nullable=False)

    # Financiero
    total = Column(Numeric(precision=12, scale=2), nullable=False)

    # Estado canónico de la orden:
    # pending | processing | completed | with_issues | delayed | cancelled
    # (compatibilidad con legados: received -> pending, rejected -> cancelled)
    status = Column(String(50), nullable=False, default="pending")

    # Motivo y auditoría del último cambio de estado (obligatorio para inconvenientes, demora y cancelación)
    status_reason = Column(Text, nullable=True)
    status_updated_by_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    status_updated_by_name = Column(String(200), nullable=True)
    status_updated_at = Column(DateTime(timezone=True), nullable=True)

    # Estado real de pago
    payment_status = Column(String(30), nullable=False, default="paid")

    # Timestamps
    received_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    event_timestamp = Column(DateTime(timezone=True), nullable=False)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    cancelled_at = Column(DateTime(timezone=True), nullable=True)

    # Relación 1:N con los items de la orden
    items = relationship(
        "OrderItem",
        back_populates="order",
        cascade="all, delete-orphan",
        lazy="selectin",
    )

    # Relación 1:N con los Pedidos de Bodega (WorkOrders) vinculados
    work_orders = relationship(
        "WorkOrder",
        back_populates="source_order",
        lazy="selectin",
        order_by="desc(WorkOrder.id)",
    )

    # Relación 1:N con historial de estados de la orden
    status_history = relationship(
        "OrderStatusHistory",
        back_populates="order",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="desc(OrderStatusHistory.id)",
    )

    def __repr__(self) -> str:
        return f"<Order id={self.id} code={self.external_order_id} status={self.status}>"


class OrderStatusHistory(Base):
    __tablename__ = "order_status_history"

    id = Column(Integer, primary_key=True, index=True)
    order_id = Column(
        Integer,
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    from_status = Column(String(50), nullable=True)
    to_status = Column(String(50), nullable=False)
    reason = Column(Text, nullable=True)
    changed_by_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    changed_by_name = Column(String(200), nullable=True)
    changed_by_email = Column(String(254), nullable=True)
    source = Column(String(30), nullable=False, default="manual")  # manual | auto_sync | system
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    order = relationship("Order", back_populates="status_history")

    def __repr__(self) -> str:
        return f"<OrderStatusHistory order_id={self.order_id} {self.from_status}->{self.to_status}>"
