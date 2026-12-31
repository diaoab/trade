from datetime import date

from sqlalchemy import Date, Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from api.models.base import Base


class CashMovement(Base):
    """Versement ou retrait de liquidites saisi par l'utilisateur.

    kind : "initial" (capital de depart), "deposit" ou "withdrawal". amount
    est toujours positif. Achats et ventes n'ont pas de ligne ici : leur
    effet est calcule a partir des positions et des ventes
    (cf. portfolio_service.cash_balance)."""

    __tablename__ = "cash_movements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True
    )

    portfolio_id: Mapped[int] = mapped_column(
        ForeignKey("portfolios.id", ondelete="CASCADE"),
        index=True
    )

    kind: Mapped[str] = mapped_column(String(20))

    amount: Mapped[float] = mapped_column(Float)

    day: Mapped[date] = mapped_column(Date)

    user: Mapped["User"] = relationship(back_populates="cash_movements")
