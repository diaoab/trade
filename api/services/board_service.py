"""Cote de la BRVM : dernier cours de toutes les actions et des indices.

Une seule seance est gardee (data/brvm.json), ecrite a chaque lecture de la
page Sika Finance (cf. sika_feed.refresh). Elle suffit pour afficher le
marche et valoriser un portefeuille ; l'analyse et les signaux restent
reserves aux titres suivis, qui ont un historique.

Symbole d'un titre : celui de l'app s'il est suivi ("PALM_CI"), sinon son
code BRVM ("SNTS"). Un titre suivi plus tard garde ses positions : son code
est ramene a son nouveau symbole (cf. canonical).
"""

import datetime
import json
import logging
import threading
import time
from functools import lru_cache

import httpx
import pandas as pd

from core.engine import market_data

from api.config import settings


logger = logging.getLogger(__name__)

FILENAME = "brvm.json"

# Apres cette heure (Abidjan = UTC), les cours de la seance sont definitifs.
MARKET_CLOSE_UTC = datetime.time(16, 0)

# Pendant la seance, la cote est relue au plus toutes les 10 minutes.
MAX_AGE = datetime.timedelta(minutes=10)

# Page indisponible : nouvel essai au plus toutes les 5 minutes.
RETRY_SECONDS = 5 * 60

# Les indices sectoriels de la page ont des variations fausses (+244 %) :
# seuls ceux-ci sont repris.
INDICES = {
    "BRVM COMPOSITE": "BRVM Composite",
    "BRVM 30": "BRVM 30",
    "BRVM - PRESTIGE": "BRVM Prestige",
    "BRVM - PRINCIPAL": "BRVM Principal"
}

EMPTY = {"date": None, "fetched_at": None, "stocks": [], "indices": []}

_refreshing = threading.Lock()
_tried = {"at": None}


def _path():
    return market_data.DATA_DIR / FILENAME


@lru_cache(maxsize=4)
def _read(path, stamp):

    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return EMPTY


def _stamp():

    try:
        stat = _path().stat()
    except OSError:
        return None

    return (stat.st_mtime_ns, stat.st_size)


def load():

    stamp = _stamp()

    return _read(_path(), stamp) if stamp else EMPTY


def save(page, day, now=None):
    """page : {"stocks", "indices"} (cf. sika_feed.parse_board). Un titre
    absent de la page garde son dernier cours, a sa date.

    year_close : dernier cours de l'annee precedente, garde au passage a la
    nouvelle annee ; il chiffre le gain de l'annee en cours."""

    date = day.strftime("%Y-%m-%d")

    known = {stock["ticker"]: stock for stock in load()["stocks"]}

    stocks = [
        {**stock, "date": date, "year_close": _year_close(known.get(stock["ticker"]), day)}
        for stock in page["stocks"]
    ]

    present = {stock["ticker"] for stock in stocks}

    stocks += [stock for stock in load()["stocks"] if stock["ticker"] not in present]

    now = now or datetime.datetime.now(datetime.timezone.utc)

    market_data._replace_file(_path(), json.dumps({
        "date": date,
        "fetched_at": now.isoformat(),
        "stocks": stocks,
        "indices": page["indices"]
    }, ensure_ascii=False).encode("utf-8"))


def _year_close(previous, day):

    if previous is None:
        return None

    if pd.Timestamp(previous["date"]).year < day.year:
        # Trop ancien, ce cours n'est pas celui de la fin de l'annee.
        gap = (pd.Timestamp(day.year, 1, 1) - pd.Timestamp(previous["date"])).days
        return {"year": day.year, "close": previous["close"]} if gap <= 15 else None

    return previous.get("year_close")


def is_stale(snapshot, now, session):
    """Vrai si une lecture donnerait des cours plus recents."""

    if not snapshot["date"]:
        return True

    fetched = datetime.datetime.fromisoformat(snapshot["fetched_at"])

    if now - fetched <= MAX_AGE:
        return False

    day = pd.Timestamp(snapshot["date"])

    close = datetime.datetime.combine(day.date(), MARKET_CLOSE_UTC, datetime.timezone.utc)

    return day < session or fetched < close


def refresh_if_stale():
    """Relit la cote si besoin. Une seule requete s'en charge, les autres
    recoivent la derniere connue ; un echec ne prive de rien."""

    from api.services import quotes_feed, sika_feed

    # Flux d'un prestataire : c'est lui la source, pas Sika Finance.
    if not settings.AUTO_REFRESH_QUOTES or quotes_feed.QUOTES_FEED_URL:
        return

    now = datetime.datetime.now(datetime.timezone.utc)

    if not is_stale(load(), now, sika_feed.session_date()):
        return

    if _tried["at"] is not None and time.monotonic() - _tried["at"] < RETRY_SECONDS:
        return

    if not _refreshing.acquire(blocking=False):
        return

    try:
        _tried["at"] = time.monotonic()
        with httpx.Client(timeout=8, follow_redirects=True) as client:
            sika_feed.refresh(client)
        _tried["at"] = None
    except Exception as error:
        logger.warning("Cote de la BRVM indisponible : %s", error)
    finally:
        _refreshing.release()


def version():
    """Change des que board() changerait (ETag)."""

    from api.services import market_service

    return market_service.hashlib.sha1(
        f"board|{_stamp()}|{market_service.data_version()}".encode("utf-8")
    ).hexdigest()[:24]


def _entry(stock, structures, keys):

    symbol = keys.get(market_data._name_key(stock["name"]))

    return {
        **stock,
        "symbol": symbol or stock["ticker"],
        "name": structures[symbol]["name"] if symbol else stock["name"],
        # Titre suivi : analyse, signal et favori disponibles.
        "analysed": symbol is not None
    }


def _entries():

    structures = market_data.get_structures()

    keys = market_data.structure_keys(structures)

    return [_entry(stock, structures, keys) for stock in load()["stocks"]]


def board():
    """Cote affichee : actions de la derniere seance, plus les titres suivis
    que la page ne donne pas (cours de leur historique)."""

    from api.services import market_service

    snapshot = load()

    stocks = [stock for stock in _entries() if stock["date"] == snapshot["date"]]

    present = {stock["symbol"] for stock in stocks}

    for symbol, structure in market_data.get_structures().items():

        if symbol in present:
            continue

        try:
            quote = market_service._quote(market_service.load_prepared(symbol))
        except (FileNotFoundError, ValueError):
            continue

        stocks.append({
            "symbol": symbol,
            "ticker": None,
            "name": structure["name"],
            "close": quote["close"],
            "pct": quote["pct"],
            "open": None,
            "high": None,
            "low": None,
            "volume": None,
            "date": market_service.to_json(quote["date"]),
            "analysed": True
        })

    dates = [stock["date"] for stock in stocks if stock["date"]]

    return {
        "date": snapshot["date"] or (max(dates) if dates else None),
        "indices": snapshot["indices"],
        "stocks": sorted(stocks, key=lambda stock: stock["name"])
    }


def find(symbol):
    """Titre de la cote par symbole ou par code BRVM, ou None."""

    for stock in _entries():
        if symbol in (stock["symbol"], stock["ticker"]):
            return stock

    return None


def canonical(symbol):
    """Symbole actuel d'un titre : un code BRVM devient celui de l'app quand
    le titre est suivi. None si le titre est inconnu."""

    if symbol in market_data.get_structures():
        return symbol

    stock = find(symbol)

    return stock["symbol"] if stock else None
