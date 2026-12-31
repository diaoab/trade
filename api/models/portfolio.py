from datetime import datetime
from typing import List, Optional

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from api.models.base import Base, utcnow


class Portfolio(Base):
    """Portefeuille d'un utilisateur, qui peut en tenir plusieurs."""

    __tablename__ = "portfolios"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True
    )

    name: Mapped[str] = mapped_column(String(60))

    notes: Mapped[str] = mapped_column(Text, default="", server_default="")

    # Frais d'un aller-retour en %, ou None : reglage du compte.
    round_trip_fee: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    user: Mapped["User"] = relationship(back_populates="portfolios")

    positions: Mapped[List["Position"]] = relationship(
        cascade="all, delete-orphan",
        order_by="Position.buy_date"
    )

    sales: Mapped[List["Sale"]] = relationship(
        cascade="all, delete-orphan",
        order_by="Sale.sell_date.desc(), Sale.id.desc()"
    )

    cash_movements: Mapped[List["CashMovement"]] = relationship(
        cascade="all, delete-orphan",
        order_by="CashMovement.day.desc(), CashMovement.id.desc()"
    )
