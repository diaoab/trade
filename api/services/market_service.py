"""Analyses calculees pour l'API, sans Streamlit.

Meme enchainement que ui/loaders.py de trade_admin (lecture du classeur, indicateurs,
moteur de decision), mais les reglages viennent du compte de l'utilisateur
et non de st.session_state. Le cache est invalide quand le classeur ou le
registre des structures change sur disque.
"""

import hashlib
import json
import threading
from collections import OrderedDict
from functools import lru_cache

import numpy as np
import pandas as pd

from core.constants import (
    DEFAULT_ADJUST_DIVIDENDS,
    DEFAULT_ROUND_TRIP_FEE,
    DEFAULT_WEIGHTS,
    INDICATOR_DEFAULTS,
    INDICATOR_OPTIONS
)
from core.engine import market_data, predictor
from core.engine.analysis import (
    analyse_history,
    latest_sessions,
    next_dividend_cutoff,
    session_changes
)
from core.engine.indicators import MM_LONG, calculate_indicators
from core.engine.narration import build_narration
from core.engine.predictor import load_model_metadata


# Seances renvoyees pour le graphique : environ un an de bourse.
CHART_SESSIONS = 250

# Seances du mini-graphique de la liste des titres : environ trois mois.
SPARK_SESSIONS = 63

CHART_COLUMNS = [
    "Close",
    "MM20",
    "MM50",
    "Bollinger_Upper",
    "Bollinger_Lower",
    "RSI",
    "MACD",
    "MACD_Signal"
]


def refresh_quotes():
    """Cours du jour pour l'app : {"date", "updated", "structures",
    "missing"}. date : derniere seance connue apres la mise a jour."""

    from api.errors.app_error import BadGatewayError
    from api.services import quotes_feed, sika_feed

    try:
        if quotes_feed.QUOTES_FEED_URL:
            report = {"structures": quotes_feed.refresh(), "missing": []}
        else:
            report = sika_feed.refresh()
    except Exception as error:
        raise BadGatewayError(f"Cours du jour indisponibles : {error}")

    dates = []

    for symbol in market_data.get_structures():
        try:
            dates.append(load_prepared(symbol)["Date"].iloc[-1])
        except (FileNotFoundError, ValueError):
            continue

    return to_json({
        "date": max(dates).strftime("%Y-%m-%d") if dates else None,
        "updated": sum(1 for item in report["structures"].values() if "error" not in item),
        "structures": report["structures"],
        "missing": report.get("missing", [])
    })


def user_settings(preferences):
    """Reglages d'analyse d'un compte, valeurs par defaut comprises."""

    preferences = preferences or {}

    selected = [
        name
        for name in preferences.get("selected_parameters", INDICATOR_DEFAULTS)
        if name in INDICATOR_OPTIONS
    ]

    return {
        "selected_parameters": selected,
        "adjust_dividends": bool(
            preferences.get("adjust_dividends", DEFAULT_ADJUST_DIVIDENDS)
        ),
        "round_trip_fee": float(
            preferences.get("round_trip_fee", DEFAULT_ROUND_TRIP_FEE)
        )
    }


def _mtime(path):

    try:
        return path.stat().st_mtime
    except OSError:
        return None


@lru_cache(maxsize=64)
def _prepared(symbol, adjust_dividends, file_mtime, registry_mtime):

    df = market_data.load_structure(symbol, adjust_dividends=adjust_dividends)

    return calculate_indicators(df)


def load_prepared(symbol, adjust_dividends=True):
    """Historique d'un titre avec ses indicateurs (FileNotFoundError si le
    titre n'existe pas)."""

    structures = market_data.get_structures()

    if symbol not in structures:
        raise FileNotFoundError(symbol)

    return _prepared(
        symbol,
        adjust_dividends,
        _mtime(structures[symbol]["path"]),
        _mtime(market_data.REGISTRY_PATH)
    )


def to_json(value):
    """Rend une valeur issue de pandas/numpy serialisable en JSON."""

    if isinstance(value, dict):
        return {key: to_json(item) for key, item in value.items()}

    if isinstance(value, (list, tuple)):
        return [to_json(item) for item in value]

    if isinstance(value, pd.Timestamp):
        return None if pd.isna(value) else value.strftime("%Y-%m-%d")

    if isinstance(value, np.integer):
        return int(value)

    if isinstance(value, (float, np.floating)):
        return None if np.isnan(value) else float(value)

    if value is pd.NaT:
        return None

    return value


# Au-dela de cet ecart entre deux seances, l'historique a un trou (cours
# manquants) : la variation, les changements et les bascules de signal
# entre ces deux seances ne veulent rien dire et ne sont pas annonces.
MAX_SESSION_GAP_DAYS = 10


def is_gap(previous_date, date):
    """Vrai si deux seances consecutives de l'historique sont separees par
    un trou de cours."""

    if previous_date is None or date is None:
        return False

    return (pd.Timestamp(date) - pd.Timestamp(previous_date)).days > MAX_SESSION_GAP_DAYS


class IncompleteHistoryError(ValueError):
    """Trou de cours trop recent : aucun signal fiable n'est calculable."""


def incomplete_history(prepared):
    """Trou de cours qui fausse encore les indicateurs, {"from", "to",
    "sessions_left"}, ou None. Le signal est masque tant qu'il ne s'est pas
    tenu, depuis le trou, assez de seances pour la plus longue moyenne
    mobile et les seances relues par les alertes ; il revient aussi des que
    les cours manquants sont importes."""

    if "Date" not in prepared.columns:
        return None

    needed = MM_LONG + HISTORY_SESSIONS

    dates = [pd.Timestamp(date) for date in prepared["Date"].tail(needed + 1)]

    for index in range(len(dates) - 1, 0, -1):
        if is_gap(dates[index - 1], dates[index]):
            return {
                "from": dates[index - 1],
                "to": dates[index],
                "sessions_left": needed - (len(dates) - index) + 1
            }

    return None


def _incomplete_message(gap):

    return (
        f"Historique incomplet : il manque les cours entre le {gap['from'].strftime('%d/%m/%Y')} "
        f"et le {gap['to'].strftime('%d/%m/%Y')}. Aucun signal n'est calculé en attendant."
    )


def _quote(prepared):
    """Dernier cours reellement cote, variation, date de seance. Pas de
    variation apres un trou de cours (cf. MAX_SESSION_GAP_DAYS) ; "gap_from"
    donne alors la seance d'avant le trou."""

    quoted = prepared.get("Close_Raw", prepared["Close"])

    close = float(quoted.iloc[-1])

    previous = float(quoted.iloc[-2]) if len(quoted) > 1 else None

    dates = prepared["Date"] if "Date" in prepared.columns else None

    date = dates.iloc[-1] if dates is not None else None

    previous_date = dates.iloc[-2] if dates is not None and len(dates) > 1 else None

    gap = is_gap(previous_date, date)

    return {
        "close": close,
        "pct": (close / previous - 1) * 100 if previous and not gap else None,
        "date": date,
        "gap_from": previous_date if gap else None
    }


# =========================================================
# CACHE DES RESULTATS
# =========================================================
# Les cours ne changent qu'a l'import du soir : le resultat d'une analyse
# est le meme pour tous les comptes aux memes reglages, jusqu'a ce qu'un
# classeur, le registre ou le modele change sur disque.

RESULT_CACHE_SIZE = 256


def _file_stamp(path):

    try:
        stat = path.stat()
    except OSError:
        return None

    return (stat.st_mtime_ns, stat.st_size)


def data_version():
    """Empreinte de tout ce dont dependent les analyses : classeurs,
    registre des structures, modele. Change des qu'un fichier change."""

    parts = [
        (symbol, str(structure["path"]), _file_stamp(structure["path"]))
        for symbol, structure in sorted(market_data.get_structures().items())
    ]

    parts += [
        _file_stamp(path)
        for path in (
            market_data.REGISTRY_PATH,
            predictor.MODEL_PATH,
            predictor.FEATURES_PATH,
            predictor.MODEL_METADATA_PATH,
            predictor.PROBA_REFERENCE_PATH
        )
    ]

    return hashlib.sha1(repr(parts).encode("utf-8")).hexdigest()[:16]


def result_key(kind, preferences, symbol=""):
    """Cle d'un resultat : sert au cache et d'ETag a l'API (meme cle =
    meme reponse)."""

    settings = json.dumps(user_settings(preferences), sort_keys=True)

    raw = f"{kind}|{symbol}|{settings}|{data_version()}"

    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]


class _ResultCache:
    """LRU partage entre les requetes. Une seule requete calcule une cle
    donnee ; les autres attendent son resultat au lieu de refaire le meme
    calcul (cas du premier /market apres l'import du soir)."""

    def __init__(self, size):

        self.size = size
        self._items = OrderedDict()
        self._lock = threading.Lock()
        self._computing = {}

    def get_or_compute(self, key, compute):

        with self._lock:

            if key in self._items:
                self._items.move_to_end(key)
                return self._items[key]

            key_lock = self._computing.setdefault(key, threading.Lock())

        with key_lock:

            with self._lock:
                if key in self._items:
                    return self._items[key]

            try:
                value = compute()
            except Exception:
                with self._lock:
                    self._computing.pop(key, None)
                raise

            with self._lock:

                self._items[key] = value

                while len(self._items) > self.size:
                    self._items.popitem(last=False)

                self._computing.pop(key, None)

        return value

    def clear(self):

        with self._lock:
            self._items.clear()


results_cache = _ResultCache(RESULT_CACHE_SIZE)


def market_overview(preferences, key=None):
    """Derniere seance de chaque titre, avec le signal du moteur (cf.
    ui.loaders.market_overview, version Streamlit). Mis en cache ; key :
    result_key("market", preferences), si l'appelant l'a deja calculee."""

    return results_cache.get_or_compute(
        key or result_key("market", preferences),
        lambda: _market_overview(preferences)
    )


def _market_overview(preferences):

    settings = user_settings(preferences)

    overview = []

    for symbol, structure in market_data.get_structures().items():

        try:
            prepared = load_prepared(symbol, settings["adjust_dividends"])
        except (FileNotFoundError, ValueError):
            continue

        if prepared.empty:
            continue

        quote = _quote(prepared)

        entry = {
            "symbol": symbol,
            "name": structure["name"],
            **quote,
            "decision": None,
            # Signal de la seance precedente : l'app signale les bascules.
            "previous_decision": None,
            "score": None,
            "confidence": None,
            "changes": [],
            # Trou de cours recent : pas de signal (cf. incomplete_history).
            "incomplete": incomplete_history(prepared),
            "dividend": next_dividend_cutoff(
                structure["dividends"],
                quote["date"]
            ),
            "spark": list(
                prepared.get("Close_Raw", prepared["Close"]).tail(SPARK_SESSIONS)
            )
        }

        history = decision_history(symbol, preferences)[-2:]

        if history:

            sessions = [session for session, _, _, _ in history]

            results = [result for _, result, _, _ in history]

            entry.update({
                "decision": results[-1]["decision"],
                "score": results[-1]["score"],
                "confidence": results[-1]["confidence"]
            })

            if len(sessions) == 2 and not is_gap(sessions[0]["Date"], sessions[1]["Date"]):
                entry["previous_decision"] = results[0]["decision"]
                entry["changes"] = session_changes(
                    sessions[0],
                    sessions[1],
                    results[0],
                    results[1]
                )

        overview.append(entry)

    return to_json(overview)


# Seances dont le signal stabilise est garde en cache : la derniere pour
# l'ecran Analyse, les deux dernieres pour le Marche, toutes pour les
# alertes (cf. alerts_service.ALERT_SESSIONS).
HISTORY_SESSIONS = 11


def decision_history(symbol, preferences):
    """Signal stabilise des HISTORY_SESSIONS dernieres seances d'un titre
    (cf. core.engine.stability) : [(seance, resultat, resultat ML, poids)],
    de la plus ancienne a la plus recente ; [] si rien n'est calculable ou
    si l'historique est incomplet (cf. incomplete_history).
    Source unique du signal : Marche, Analyse et alertes concordent."""

    return results_cache.get_or_compute(
        result_key("history", preferences, symbol),
        lambda: _decision_history(symbol, preferences)
    )


def _decision_history(symbol, preferences):

    settings = user_settings(preferences)

    if not settings["selected_parameters"]:
        return []

    try:
        prepared = load_prepared(symbol, settings["adjust_dividends"])
    except (FileNotFoundError, ValueError):
        return []

    if incomplete_history(prepared):
        return []

    return analyse_history(
        prepared,
        HISTORY_SESSIONS,
        settings["selected_parameters"],
        DEFAULT_WEIGHTS,
        load_model_metadata()
    )


def analyse_raw(symbol, preferences):
    """Analyse de la derniere seance, objets pandas compris (non
    serialisee) : sert a l'ecran Analyse et au contexte de l'assistant."""

    settings = user_settings(preferences)

    structure = market_data.get_structures()[symbol]

    prepared = load_prepared(symbol, settings["adjust_dividends"])

    sessions = latest_sessions(prepared, count=1)

    if not sessions:
        raise ValueError(
            "Historique trop court pour calculer les indicateurs."
        )

    if not settings["selected_parameters"]:
        raise ValueError(
            "Aucun indicateur sélectionné dans les réglages."
        )

    gap = incomplete_history(prepared)

    if gap:
        raise IncompleteHistoryError(_incomplete_message(gap))

    model_metadata = load_model_metadata()

    session, result, ml_result, weights = decision_history(symbol, preferences)[-1]

    quote = _quote(prepared)

    session_date = session.get("Date")

    dividend = next_dividend_cutoff(structure["dividends"], session_date)

    return {
        "settings": settings,
        "structure": structure,
        "prepared": prepared,
        "quote": quote,
        "session_date": session_date,
        "result": result,
        "ml_result": ml_result,
        "weights": weights,
        "model_metadata": model_metadata,
        "dividend": dividend
    }


def analyse_structure(symbol, preferences, key=None):
    """Analyse complete de la derniere seance d'un titre, pour l'ecran
    Analyse : signal, detail des scores, raisons, graphique, resume lu.
    Mis en cache comme market_overview (une ValueError, titre sans analyse
    possible, ne l'est pas)."""

    return results_cache.get_or_compute(
        key or result_key("analysis", preferences, symbol),
        lambda: _analyse_structure(symbol, preferences)
    )


def _analyse_incomplete(symbol, preferences):
    """Analyse sans signal : cours, graphique et dividende seulement."""

    settings = user_settings(preferences)

    structure = market_data.get_structures()[symbol]

    prepared = load_prepared(symbol, settings["adjust_dividends"])

    gap = incomplete_history(prepared)

    quote = _quote(prepared)

    return to_json({
        "symbol": symbol,
        "name": structure["name"],
        **quote,
        "session_date": quote["date"],
        "incomplete": gap,
        "result": {
            "decision": None,
            "score": None,
            "confidence": None,
            "technical_score": None,
            "ml_score": None,
            "risk_score": None,
            "positive": 0,
            "negative": 0,
            "neutral": 0,
            "reasons": [],
            "details": [],
            "liquidity_warnings": []
        },
        "ml": {"probability_up": None, "counted": False, "horizon_days": None},
        "dividend": next_dividend_cutoff(structure["dividends"], quote["date"]),
        "narration": [_incomplete_message(gap)],
        "chart": _chart(prepared),
        "indicators": settings["selected_parameters"],
        "round_trip_fee": settings["round_trip_fee"]
    })


def _chart(prepared):

    chart = prepared.tail(CHART_SESSIONS)

    return {
        "dates": list(chart["Date"]) if "Date" in chart.columns else [],
        **{
            column: list(chart[column])
            for column in CHART_COLUMNS
            if column in chart.columns
        }
    }


def _analyse_structure(symbol, preferences):

    try:
        raw = analyse_raw(symbol, preferences)
    except IncompleteHistoryError:
        return _analyse_incomplete(symbol, preferences)

    structure = raw["structure"]
    result = raw["result"]
    ml_result = raw["ml_result"]
    weights = raw["weights"]
    model_metadata = raw["model_metadata"]
    session_date = raw["session_date"]
    dividend = raw["dividend"]
    quote = raw["quote"]

    return to_json({
        "symbol": symbol,
        "name": structure["name"],
        **quote,
        "session_date": session_date,
        "incomplete": None,
        "result": {
            key: value
            for key, value in result.items()
            if key != "indicative"
        },
        "ml": {
            "probability_up": (
                ml_result["probability_up"] if ml_result else None
            ),
            # Faux quand le modele ne bat pas la reference naive : son
            # poids est alors nul et sa probabilite seulement indicative.
            "counted": weights["Machine Learning"] > 0 and ml_result is not None,
            "horizon_days": (
                model_metadata.get("target_horizon_days")
                if model_metadata
                else None
            )
        },
        "dividend": dividend,
        "narration": build_narration(
            structure["name"],
            session_date,
            result,
            dividend
        ),
        "chart": _chart(raw["prepared"]),
        "indicators": raw["settings"]["selected_parameters"],
        # Frais d'un aller-retour (%), pour le simulateur d'achat de l'app.
        "round_trip_fee": raw["settings"]["round_trip_fee"]
    })
