"""Corps de requete du portefeuille."""

from datetime import date
from typing import Literal, Optional

from pydantic import BaseModel, Field


class PositionIn(BaseModel):
    """Deux saisies :

    - achat du jour (par defaut) : le serveur fixe le prix (cours actuel) et
      la date ; buy_price et buy_date, envoyes par les anciennes versions de
      l'app, sont ignores ;
    - titre deja detenu (owned) : prix et date d'achat reels, obligatoires."""

    symbol: str = Field(max_length=50)
    quantity: float = Field(gt=0, allow_inf_nan=False)
    owned: bool = False
    buy_price: Optional[float] = Field(default=None, allow_inf_nan=False)
    buy_date: Optional[date] = None


class SaleIn(BaseModel):
    """Vente de quantity actions d'une position, au prix reel."""

    quantity: float = Field(gt=0, allow_inf_nan=False)
    price: float = Field(gt=0, allow_inf_nan=False)
    date: date


class CashIn(BaseModel):
    """Versement ou retrait de liquidites."""

    kind: Literal["deposit", "withdrawal"]
    amount: float = Field(gt=0, le=1e12, allow_inf_nan=False)
    date: date


class PortfolioIn(BaseModel):
    """Nouveau portefeuille ; capital : premier versement, facultatif."""

    name: str = Field(min_length=1, max_length=60)
    capital: Optional[float] = Field(default=None, ge=0, le=1e12, allow_inf_nan=False)
    round_trip_fee: Optional[float] = Field(default=None, ge=0, le=20, allow_inf_nan=False)


class PortfolioUpdateIn(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=60)
    notes: Optional[str] = Field(default=None, max_length=10_000)
    round_trip_fee: Optional[float] = Field(default=None, ge=0, le=20, allow_inf_nan=False)
