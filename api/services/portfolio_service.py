"""Portefeuille d'un utilisateur, valorise au dernier cours connu.

Deux facons d'ajouter une ligne : un achat du jour, au cours actuel fixe par
le serveur, ou un titre deja detenu, avec son prix et sa date d'achat reels.
Tous les titres de la BRVM sont acceptes : un titre sans historique est
valorise au cours de la cote (cf. board_service), sans dividendes, que
l'application ne connait pas pour lui.

Une vente retire tout ou partie d'une ligne et fige son resultat.
"""

import logging
from datetime import date

import pandas as pd

from core.engine import market_data
from core.engine.portfolio import value_position

from api.config import settings as app_settings
from api.errors.app_error import NotFoundError, PlanLimitError, ServiceUnavailableError, ValidationError
from api.models import Position, Sale
from api.services import board_service, market_service
from api.utils.format_user import plan_limits


logger = logging.getLogger(__name__)

# Ouverture de la BRVM : aucun achat ne peut la preceder.
BRVM_OPENING = date(1998, 9, 16)

# Quantites en nombres flottants : tolerance pour "tout vendre".
EPSILON = 1e-9


def require_structure(symbol):

    if symbol not in market_data.get_structures():
        raise NotFoundError(f"Titre inconnu : {symbol}")


def _last_quote(symbol, settings, structures):
    """Dernier cours d'un titre : {"name", "close", "date", "previous",
    "dividends", "analysed"}, ou None. previous : cours de la seance d'avant,
    None s'il est inconnu."""

    stock = board_service.find(symbol)

    symbol = stock["symbol"] if stock else symbol

    if symbol in structures:

        try:
            prepared = market_service.load_prepared(symbol, settings["adjust_dividends"])
        except (FileNotFoundError, ValueError):
            return None

        quote = market_service._quote(prepared)

        day, pct = pd.Timestamp(quote["date"]), quote["pct"]

        # Trou dans l'historique : la cote connait la variation du jour.
        if pct is None and stock and pd.Timestamp(stock["date"]) == day:
            pct = stock["pct"]

        close, dividends = quote["close"], structures[symbol]["dividends"]

    elif stock:

        day, close, pct, dividends = pd.Timestamp(stock["date"]), stock["close"], stock["pct"], []

    else:
        return None

    return {
        "name": structures[symbol]["name"] if symbol in structures else stock["name"],
        "close": close,
        "date": day,
        "previous": close / (1 + pct / 100) if pct is not None and pct > -100 else None,
        "dividends": dividends,
        "ticker": stock["ticker"] if stock else None,
        "analysed": symbol in structures
    }


def _position_out(position, settings, structures):

    out = {
        "id": position.id,
        "symbol": board_service.canonical(position.symbol) or position.symbol,
        "name": position.symbol,
        "ticker": None,
        "quantity": position.quantity,
        "buy_price": position.buy_price,
        "buy_date": position.buy_date.isoformat(),
        "last_close": None,
        "last_date": None,
        "analysed": False,
        "awaiting_quote": False,
        "day_change": None,
        "day_pct": None,
        "valuation": None
    }

    quote = _last_quote(position.symbol, settings, structures)

    if quote is None:
        return out

    last_close, last_date = quote["close"], quote["date"]

    out["name"] = quote["name"]

    out["ticker"] = quote["ticker"]

    out["analysed"] = quote["analysed"]

    out["last_close"] = last_close

    out["last_date"] = last_date.strftime("%Y-%m-%d")

    # Achat posterieur au dernier cours connu : aucun cours ne dit encore ce
    # que vaut la position, la chiffrer au cours d'avant l'achat donnerait un
    # resultat sans rapport avec la realite.
    # (Un achat fait au dernier cours, a la date du jour, reste valorise :
    # son cours d'achat est ce dernier cours.)
    if _awaiting(position.buy_date, last_date):
        out["awaiting_quote"] = True
        return out

    out["valuation"] = value_position(
        {
            "quantity": position.quantity,
            "buy_price": position.buy_price,
            "buy_date": position.buy_date.isoformat()
        },
        last_close,
        last_date,
        quote["dividends"],
        settings["round_trip_fee"]
    )

    # Gain de la seance : depuis la veille, ou depuis l'achat s'il est du jour.
    base = position.buy_price if pd.Timestamp(position.buy_date) >= last_date else quote["previous"]

    if base:
        out["day_change"] = (last_close - base) * position.quantity
        out["day_pct"] = (last_close / base - 1) * 100

    return out


def _sale_out(sale):

    quote = board_service.find(sale.symbol)

    structure = market_data.get_structures().get(sale.symbol)

    cost = sale.quantity * sale.buy_price

    net = sale.quantity * sale.sell_price - cost + sale.dividends - sale.fees

    return {
        "id": sale.id,
        "symbol": quote["symbol"] if quote else sale.symbol,
        "name": structure["name"] if structure else quote["name"] if quote else sale.symbol,
        "quantity": sale.quantity,
        "buy_price": sale.buy_price,
        "buy_date": sale.buy_date.isoformat(),
        "sell_price": sale.sell_price,
        "sell_date": sale.sell_date.isoformat(),
        "dividends": sale.dividends,
        "fees": sale.fees,
        "net": net,
        "net_pct": net / cost * 100
    }


def _awaiting(buy_date, last_date):

    gap = (pd.Timestamp(buy_date) - pd.Timestamp(last_date)).days

    if gap <= 0:
        return False

    return app_settings.MAX_QUOTE_AGE_DAYS is not None and gap > app_settings.MAX_QUOTE_AGE_DAYS


def _is_stale(last_date, today):

    if app_settings.MAX_QUOTE_AGE_DAYS is None:
        return False

    return (pd.Timestamp(today) - pd.Timestamp(last_date)).days > app_settings.MAX_QUOTE_AGE_DAYS


def current_quote(symbol, settings, today=None):
    """(cours, date de seance) du dernier cours connu du titre. Si une
    seance plus recente existe, relit d'abord les cours du jour
    (AUTO_REFRESH_QUOTES) ; ServiceUnavailableError si le cours reste trop
    ancien (MAX_QUOTE_AGE_DAYS)."""

    from api.services import quotes_feed, sika_feed

    today = today or date.today()

    def last():
        quote = _last_quote(symbol, settings, market_data.get_structures())
        if quote is None:
            raise ServiceUnavailableError("Aucun cours disponible pour ce titre, réessaie plus tard.")
        return quote["close"], quote["date"]

    price, day = last()

    missing = []

    # Flux d'un prestataire : relu seulement si le cours est trop ancien (il
    # est livre le soir). Sika Finance suit la seance en cours : relu des
    # qu'il manque la derniere seance, meme si le cours date de la veille.
    outdated = _is_stale(day, today) or (
        not quotes_feed.QUOTES_FEED_URL and day < sika_feed.session_date()
    )

    if outdated and app_settings.AUTO_REFRESH_QUOTES:

        try:
            if quotes_feed.QUOTES_FEED_URL:
                quotes_feed.refresh()
            else:
                # Lecture partagee, au plus toutes les 10 minutes : des essais
                # d'achat repetes ne relisent pas la page a chaque fois.
                missing = sika_feed.refresh().get("missing", [])
            price, day = last()
        except Exception as error:  # flux indisponible : refus plus bas
            logger.warning("Cours du jour indisponibles : %s", error)

    if _is_stale(day, today):

        quote = _last_quote(symbol, settings, market_data.get_structures())

        name = quote["name"] if quote else symbol

        if name in missing:
            raise ServiceUnavailableError(
                f"{name} n'est pas coté sur Sika Finance : son cours du jour ne peut pas être récupéré "
                f"(dernier cours connu : {day.strftime('%d/%m/%Y')}). Achat impossible tant que son "
                "historique n'est pas mis à jour depuis le back-office."
            )

        raise ServiceUnavailableError(
            f"Le cours du jour de {name} n'est pas disponible (dernier cours : {day.strftime('%d/%m/%Y')}). "
            "Achat impossible pour l'instant, réessaie plus tard."
        )

    return price, day


def portfolio(user):

    settings = market_service.user_settings(user.preferences)

    structures = market_data.get_structures()

    positions = [
        _position_out(position, settings, structures)
        for position in user.positions
    ]

    valued = [p["valuation"] for p in positions if p["valuation"]]

    totals = {
        key: sum(v[key] for v in valued)
        for key in ("cost", "value", "dividends", "fees", "net")
    }

    totals["net_pct"] = totals["net"] / totals["cost"] * 100 if totals["cost"] else None

    # Seance la plus ancienne parmi les cours utilises : la valorisation
    # n'est pas plus recente que celle-ci.
    dates = [p["last_date"] for p in positions if p["valuation"]]

    totals["as_of"] = min(dates) if dates else None

    # Positions achetees apres le dernier cours : exclues des totaux.
    totals["awaiting_quote"] = sum(1 for p in positions if p["awaiting_quote"])

    totals["day"] = _day_total(positions)

    sales = [_sale_out(sale) for sale in user.sales]

    totals["realized"] = sum(sale["net"] for sale in sales)

    return market_service.to_json({"positions": positions, "sales": sales, "totals": totals})


def _day_total(positions):
    """Gain du portefeuille sur la derniere seance : {"date", "amount",
    "pct"}, ou None. Un titre dont le cours date d'une seance plus ancienne
    n'est pas compte."""

    moved = [p for p in positions if p["day_change"] is not None]

    if not moved:
        return None

    day = max(p["last_date"] for p in moved)

    moved = [p for p in moved if p["last_date"] == day]

    amount = sum(p["day_change"] for p in moved)

    before = sum(p["valuation"]["value"] for p in moved) - amount

    return {"date": day, "amount": amount, "pct": amount / before * 100}


def _own_purchase(values, today):
    """(prix, date) d'un titre deja detenu, controles."""

    price, day = values.get("buy_price"), values.get("buy_date")

    if price is None or day is None:
        raise ValidationError("Indique le prix et la date de ton achat.")

    if price <= 0:
        raise ValidationError("Le prix d'achat doit être supérieur à zéro.")

    if day > today:
        raise ValidationError("La date d'achat ne peut pas être dans le futur.")

    if day < BRVM_OPENING:
        raise ValidationError("La BRVM n'existait pas à cette date (ouverture le 16/09/1998).")

    return price, day


def add_position(db, user, values, today=None):
    """Ajoute values["quantity"] actions de values["symbol"] : titre deja
    detenu (values["owned"], prix et date saisis) ou achat du jour au cours
    actuel (buy_price et buy_date recus sont alors ignores)."""

    today = today or date.today()

    symbol = board_service.canonical(values["symbol"])

    if symbol is None:
        raise NotFoundError(f"Titre inconnu : {values['symbol']}")

    limit = plan_limits(user)["positions"]

    if limit is not None and len(user.positions) >= limit:
        raise PlanLimitError(
            f"L'offre gratuite est limitée à {limit} lignes de portefeuille. "
            "Passe à l'offre Pro pour en ajouter davantage."
        )

    settings = market_service.user_settings(user.preferences)

    if values.get("owned"):
        price, day = _own_purchase(values, today)
    else:
        price, day = current_quote(symbol, settings, today)[0], today

    db.add(Position(
        user_id=user.id,
        symbol=symbol,
        quantity=values["quantity"],
        buy_price=price,
        buy_date=day
    ))

    db.commit()

    db.refresh(user)

    return portfolio(user)


def delete_position(db, user, position_id):

    position = db.get(Position, position_id)

    if position is None or position.user_id != user.id:
        raise NotFoundError("Position introuvable.")

    db.delete(position)

    db.commit()

    db.refresh(user)

    return portfolio(user)


def sell(db, user, position_id, quantity, price, day, today=None):
    """Vend quantity actions d'une position ; la ligne disparait quand il
    n'en reste plus."""

    # Verrou (PostgreSQL) : deux ventes simultanees ne vendent pas deux fois
    # les memes actions.
    position = db.get(Position, position_id, with_for_update=True, populate_existing=True)

    if position is None or position.user_id != user.id:
        raise NotFoundError("Position introuvable.")

    if quantity > position.quantity + EPSILON:
        raise ValidationError(f"Tu ne détiens que {position.quantity:g} actions sur cette ligne.")

    if day > (today or date.today()):
        raise ValidationError("La date de vente ne peut pas être dans le futur.")

    if day < position.buy_date:
        raise ValidationError(f"La vente ne peut pas précéder l'achat ({position.buy_date.strftime('%d/%m/%Y')}).")

    settings = market_service.user_settings(user.preferences)

    quote = _last_quote(position.symbol, settings, market_data.get_structures())

    result = value_position(
        {"quantity": quantity, "buy_price": position.buy_price, "buy_date": position.buy_date.isoformat()},
        price,
        pd.Timestamp(day),
        quote["dividends"] if quote else [],
        settings["round_trip_fee"]
    )

    db.add(Sale(
        user_id=user.id,
        symbol=position.symbol,
        quantity=quantity,
        buy_price=position.buy_price,
        buy_date=position.buy_date,
        sell_price=price,
        sell_date=day,
        dividends=result["dividends"],
        fees=result["fees"]
    ))

    if position.quantity - quantity <= EPSILON:
        db.delete(position)
    else:
        position.quantity -= quantity

    db.commit()

    db.refresh(user)

    return portfolio(user)


def cancel_sale(db, user, sale_id):
    """Annule une vente saisie par erreur : les actions reviennent dans leur
    ligne d'origine, ou dans une nouvelle si elle a disparu."""

    sale = db.get(Sale, sale_id, with_for_update=True, populate_existing=True)

    if sale is None or sale.user_id != user.id:
        raise NotFoundError("Vente introuvable.")

    origin = next((
        position for position in user.positions
        if (position.symbol, position.buy_price, position.buy_date) == (sale.symbol, sale.buy_price, sale.buy_date)
    ), None)

    if origin:
        origin.quantity += sale.quantity
    else:
        db.add(Position(
            user_id=user.id,
            symbol=sale.symbol,
            quantity=sale.quantity,
            buy_price=sale.buy_price,
            buy_date=sale.buy_date
        ))

    db.delete(sale)

    db.commit()

    db.refresh(user)

    return portfolio(user)
