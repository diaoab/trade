from datetime import date

from sqlalchemy import Date, Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from api.models.base import Base


class Sale(Base):
    """Vente de tout ou partie d'une position. Dividendes et frais sont
    figes a la vente : un reglage modifie plus tard ne change pas un
    resultat deja realise."""

    __tablename__ = "sales"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True
    )

    symbol: Mapped[str] = mapped_column(String(50))

    quantity: Mapped[float] = mapped_column(Float)

    buy_price: Mapped[float] = mapped_column(Float)

    buy_date: Mapped[date] = mapped_column(Date)

    sell_price: Mapped[float] = mapped_column(Float)

    sell_date: Mapped[date] = mapped_column(Date)

    dividends: Mapped[float] = mapped_column(Float)

    fees: Mapped[float] = mapped_column(Float)

    user: Mapped["User"] = relationship(back_populates="sales")
