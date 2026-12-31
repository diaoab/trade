"""Resume d'un portefeuille, depuis l'origine et sur l'annee en cours, et
historique de ses operations.

Annee en cours : une ligne deja detenue au 1er janvier est comptee depuis son
cours de fin d'annee, une ligne achetee depuis, a son prix d'achat. Si ce
cours de fin d'annee est inconnu, le gain et le TRIC de l'annee valent None :
un chiffre faux serait pire que pas de chiffre.

TRIC (enrichissement total) : gain net rapporte au capital moyen investi,
chaque versement ou retrait comptant au prorata du temps (Dietz modifie,
approximation usuelle du taux de rentabilite interne sur la periode).
"""

from datetime import date

import pandas as pd


# Un cours plus ancien que cela avant le 1er janvier ne dit pas ce que
# valait le titre a la fin de l'annee.
MAX_YEAR_END_GAP_DAYS = 15


def year_start_price(symbol, start, structures, stock, prepared=None):
    """Dernier cours cote avant `start` (1er janvier), ou None.

    prepared : historique du titre s'il est suivi ; stock : sa ligne de la
    cote, qui garde le cours de fin d'annee (cf. board_service.save)."""

    limit = pd.Timestamp(start)

    if prepared is not None:

        before = prepared[prepared["Date"] < limit]

        if len(before) and (limit - before["Date"].iloc[-1]).days <= MAX_YEAR_END_GAP_DAYS:
            return float(before.get("Close_Raw", before["Close"]).iloc[-1])

    if stock:

        kept = stock.get("year_close")

        if kept and kept["year"] == start.year:
            return kept["close"]

        gap = (limit - pd.Timestamp(stock["date"])).days

        if 0 < gap <= MAX_YEAR_END_GAP_DAYS:
            return stock["close"]

    return None


def dividends_between(lot, after, until):
    """Dividendes detaches apres `after` et jusqu'a `until` (inclus)."""

    return sum(
        dividend["amount"] * lot["quantity"]
        for dividend in lot["dividend_list"]
        if pd.Timestamp(after) < pd.Timestamp(dividend["ex_date"]) <= pd.Timestamp(until)
    )


def _year_part(lot, start, base_price):
    """(gain, dividendes, frais) d'une ligne depuis le 1er janvier ; gain
    None si son cours de fin d'annee est inconnu."""

    if lot["buy_date"] >= start:
        return lot["net"], lot["dividends"], lot["fees"]

    received = dividends_between(lot, start - pd.Timedelta(days=1), lot["end_date"])

    base = base_price(lot["symbol"])

    # Les frais ont ete comptes a l'ouverture de la ligne.
    gain = None if base is None else lot["value"] - lot["quantity"] * base + received

    return gain, received, 0


def _tric(gain, opening, flows, start, today):

    if gain is None or opening is None:
        return None

    days = (today - start).days

    capital = opening + sum(
        amount * (today - day).days / days if days else max(amount, 0)
        for day, amount in flows
    )

    return gain / capital * 100 if capital > 0 else None


def _sum(values):

    values = list(values)

    return None if any(value is None for value in values) else sum(values)


def _flows(movements, lots):
    """Argent et titres apportes ou sortis du portefeuille, (jour, montant)."""

    flows = [(m.day, -m.amount if m.kind == "withdrawal" else m.amount) for m in movements]

    for lot in lots:

        if not lot["funded"]:
            flows.append((lot["buy_date"], lot["quantity"] * lot["buy_price"]))

        if lot["sold"] and not lot["credited"]:
            flows.append((lot["end_date"], lot["fees"] - lot["value"]))

    return flows


def _opening(movements, lots, start, base_price):
    """Valeur du portefeuille au 1er janvier : liquidites et lignes alors
    detenues. None si un cours manque."""

    value = sum(
        -m.amount if m.kind == "withdrawal" else m.amount
        for m in movements if m.day < start
    )

    for lot in lots:

        if lot["buy_date"] >= start:
            continue

        if lot["funded"]:
            value += dividends_between(lot, lot["buy_date"], min(lot["end_date"], start - pd.Timedelta(days=1)))
            value -= lot["quantity"] * lot["buy_price"]

        if lot["sold"] and lot["end_date"] < start:
            value += lot["value"] - lot["fees"] if lot["credited"] else 0
            continue

        base = base_price(lot["symbol"])

        if base is None:
            return None

        value += lot["quantity"] * base

    return value


def _cash(movements, start=None):

    sums = {
        kind: sum(m.amount for m in movements if m.kind == kind and (start is None or m.day >= start))
        for kind in ("initial", "deposit", "withdrawal")
    }

    return {
        "initial": sums["initial"],
        "deposits": sums["deposit"],
        "withdrawals": sums["withdrawal"],
        "net_deposits": sums["initial"] + sums["deposit"] - sums["withdrawal"]
    }


def summarize(movements, lots, base_price, today):
    """{"all": {...}, "year": {...}} (cf. le resume affiche par l'app).

    lots : lignes detenues et valorisees, puis ventes, en dictionnaires :
    symbol, quantity, buy_price, buy_date, end_date (vente ou aujourd'hui),
    value, dividends, fees, net, sold, funded, credited, dividend_list."""

    flows = _flows(movements, lots)

    start = date(today.year, 1, 1)

    parts = [
        (lot, *_year_part(lot, start, base_price))
        for lot in lots if not lot["sold"] or lot["end_date"] >= start
    ]

    unrealized = sum(lot["net"] for lot in lots if not lot["sold"])

    realized = sum(lot["net"] for lot in lots if lot["sold"])

    year_unrealized = _sum(gain for lot, gain, _, _ in parts if not lot["sold"])

    year_realized = _sum(gain for lot, gain, _, _ in parts if lot["sold"])

    year_gain = _sum([year_unrealized, year_realized])

    origin = min((day for day, _ in flows), default=today)

    # Rien avant le 1er janvier : l'annee commence avec le portefeuille.
    year_start = max(start, origin)

    return {
        "all": {
            **_cash(movements),
            "gain": unrealized + realized,
            "unrealized": unrealized,
            "realized": realized,
            "dividends": sum(lot["dividends"] for lot in lots),
            "fees": sum(lot["fees"] for lot in lots),
            "tric": _tric(unrealized + realized, 0, flows, origin, today)
        },
        "year": {
            **_cash(movements, start),
            "gain": year_gain,
            "unrealized": year_unrealized,
            "realized": year_realized,
            "dividends": sum(received for _, _, received, _ in parts),
            "fees": sum(fees for _, _, _, fees in parts),
            "tric": _tric(
                year_gain,
                _opening(movements, lots, start, base_price),
                [flow for flow in flows if flow[0] >= start],
                year_start,
                today
            )
        }
    }


def history(movements, lots):
    """Operations, de la plus recente a la plus ancienne : achats, ventes,
    dividendes, versements et retraits. Un achat vendu en partie reste une
    seule operation."""

    entries = [
        {"date": m.day, "kind": m.kind, "name": None, "price": None, "quantity": None, "fees": None, "amount": m.amount}
        for m in movements
    ]

    purchases, dividends = {}, {}

    for lot in lots:

        key = (lot["symbol"], lot["buy_date"], lot["buy_price"], lot["funded"])

        name, bought = purchases.get(key, (lot["name"], 0))

        purchases[key] = (name, bought + lot["quantity"])

        for dividend in lot["dividend_list"]:

            ex_date = pd.Timestamp(dividend["ex_date"]).date()

            if lot["buy_date"] < ex_date <= lot["end_date"]:
                key = (lot["symbol"], ex_date, dividend["amount"])
                name, held = dividends.get(key, (lot["name"], 0))
                dividends[key] = (name, held + lot["quantity"])

        if lot["sold"]:
            entries.append({
                "date": lot["end_date"], "kind": "sale", "name": lot["name"], "price": lot["value"] / lot["quantity"],
                "quantity": lot["quantity"], "fees": lot["fees"], "amount": lot["value"]
            })

    for (_, day, price, _), (name, quantity) in purchases.items():
        entries.append({
            "date": day, "kind": "purchase", "name": name, "price": price,
            "quantity": quantity, "fees": None, "amount": price * quantity
        })

    for (_, day, amount), (name, quantity) in dividends.items():
        entries.append({
            "date": day, "kind": "dividend", "name": name, "price": amount,
            "quantity": quantity, "fees": None, "amount": amount * quantity
        })

    # Le meme jour : la vente apres l'achat, l'achat apres le versement.
    order = {"initial": 0, "deposit": 1, "purchase": 2, "dividend": 3, "sale": 4, "withdrawal": 5}

    entries.sort(key=lambda entry: (entry["date"], order[entry["kind"]]), reverse=True)

    return [{**entry, "date": entry["date"].isoformat()} for entry in entries]
