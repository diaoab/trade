from typing import Optional

from fastapi import Depends
from sqlalchemy.orm import Session

from api.config.db import get_db
from api.middlewares.auth import current_user
from api.models import User
from api.services import portfolio_service
from api.utils.response import created, ok
from api.validations.portfolio_validation import CashIn, PortfolioIn, PortfolioUpdateIn, PositionIn, SaleIn


def get_portfolio(
    portfolio_id: Optional[int] = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db)
):
    """Sans portfolio_id : le premier portefeuille du compte."""

    return ok(portfolio_service.portfolio(db, user, portfolio_id))


def create_portfolio(
    body: PortfolioIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db)
):

    return created(
        portfolio_service.create_portfolio(db, user, body.name, body.capital, body.round_trip_fee),
        "Portefeuille créé"
    )


def update_portfolio(
    portfolio_id: int,
    body: PortfolioUpdateIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db)
):

    return ok(
        portfolio_service.update_portfolio(db, user, portfolio_id, body.model_dump(exclude_unset=True)),
        "Portefeuille modifié"
    )


def delete_portfolio(
    portfolio_id: int,
    user: User = Depends(current_user),
    db: Session = Depends(get_db)
):

    return ok(
        portfolio_service.delete_portfolio(db, user, portfolio_id),
        "Portefeuille supprimé"
    )


def add_position(
    body: PositionIn,
    portfolio_id: Optional[int] = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db)
):

    return created(
        portfolio_service.add_position(db, user, body.model_dump(), portfolio_id=portfolio_id),
        "Position ajoutée"
    )


def delete_position(
    position_id: int,
    user: User = Depends(current_user),
    db: Session = Depends(get_db)
):

    return ok(
        portfolio_service.delete_position(db, user, position_id),
        "Position supprimée"
    )


def sell_position(
    position_id: int,
    body: SaleIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db)
):

    return created(
        portfolio_service.sell(db, user, position_id, body.quantity, body.price, body.date),
        "Vente enregistrée"
    )


def cancel_sale(
    sale_id: int,
    user: User = Depends(current_user),
    db: Session = Depends(get_db)
):

    return ok(
        portfolio_service.cancel_sale(db, user, sale_id),
        "Vente annulée"
    )


def add_cash(
    body: CashIn,
    portfolio_id: Optional[int] = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db)
):

    return created(
        portfolio_service.add_cash(db, user, body.kind, body.amount, body.date, portfolio_id=portfolio_id),
        "Versement enregistré" if body.kind == "deposit" else "Retrait enregistré"
    )


def delete_cash(
    movement_id: int,
    user: User = Depends(current_user),
    db: Session = Depends(get_db)
):

    return ok(
        portfolio_service.delete_cash(db, user, movement_id),
        "Mouvement annulé"
    )
