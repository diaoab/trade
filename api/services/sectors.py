"""Secteur de chaque titre de la cote, selon le classement de la BRVM
(brvm.org, page des cours par secteur, releve le 31/12/2026)."""

SECTORS = {
    "Consommation de base": ("NTLC", "PALC", "SCRC", "SICC", "SLBC", "SOGC", "SPHC", "STBC", "UNLC"),
    "Consommation discrétionnaire": ("ABJC", "BNBC", "CFAC", "LNBB", "NEIC", "PRSC", "UNXC"),
    "Énergie": ("SHEC", "SMBC", "TTLC", "TTLS"),
    "Industriels": ("CABC", "FTSC", "SDSC", "SEMC", "SIVC", "STAC"),
    "Services financiers": (
        "BBGC", "BICB", "BICC", "BOAB", "BOABF", "BOAC", "BOAM", "BOAN", "BOAS",
        "CBIBF", "ECOC", "ETIT", "NSBC", "ORGT", "SAFC", "SGBC", "SIBC"
    ),
    "Services publics": ("CIEC", "SDCC"),
    "Télécommunications": ("ONTBF", "ORAC", "SNTS")
}

_BY_TICKER = {ticker: sector for sector, tickers in SECTORS.items() for ticker in tickers}


def sector_of(ticker):
    """Secteur d'un code BRVM, ou None s'il n'est pas classe."""

    return _BY_TICKER.get(ticker)
