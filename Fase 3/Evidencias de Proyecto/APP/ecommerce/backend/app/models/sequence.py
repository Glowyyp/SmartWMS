"""
models/sequence.py — Tabla de secuencias monotónicas persistentes para códigos cortos.

Garantiza numeración progresiva, única y sin reutilización incluso si se eliminan o
cancelan órdenes o pedidos, de forma segura bajo concurrencia (PostgreSQL y SQLite).
"""

from __future__ import annotations

from sqlalchemy import Column, DateTime, Integer, String, func

from app.database import Base


class CodeSequence(Base):
    __tablename__ = "code_sequences"

    key = Column(String(50), primary_key=True)
    last_value = Column(Integer, nullable=False, default=0)
    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    def __repr__(self) -> str:
        return f"<CodeSequence key={self.key} last_value={self.last_value}>"
