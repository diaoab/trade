"""Corps de requete du portefeuille."""

from datetime import date
from typing import Optional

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
