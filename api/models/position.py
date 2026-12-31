from datetime import date

from sqlalchemy import Boolean, Date, Float, ForeignKey, Integer, String, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from api.models.base import Base


class Position(Base):
    """Ligne du portefeuille d'un utilisateur."""

    __tablename__ = "positions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True
    )

    portfolio_id: Mapped[int] = mapped_column(
        ForeignKey("portfolios.id", ondelete="CASCADE"),
        index=True
    )

    symbol: Mapped[str] = mapped_column(String(50))

    quantity: Mapped[float] = mapped_column(Float)

    buy_price: Mapped[float] = mapped_column(Float)

    buy_date: Mapped[date] = mapped_column(Date)

    # Achetee avec les liquidites du portefeuille ; false pour un titre deja
    # detenu, dont l'achat ne les debite pas.
    cash_funded: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())

    user: Mapped["User"] = relationship(back_populates="positions")
