"""Garde-fous de production : secrets d'exemple refuses, tache du soir qui
signale un echec, fichiers de cours remplaces d'un coup."""

import os
import subprocess
import sys

import pytest

from api.jobs import refresh_market
from core.constants import BASE_DIR
from core.engine import market_data


VALID = {
    "ENV": "production",
    "DATABASE_URL": "postgresql://user:motdepasse@base/tradeapp",
    "JWT_SECRET": "a" * 64,
    "JWT_REFRESH_SECRET": "b" * 64,
    "CORS_ORIGINS": "https://admin.exemple.com",
    "PUBLIC_API_URL": "https://api.exemple.com",
    "ADMIN_API_KEY": ""
}


def _start(**changes):

    return subprocess.run(
        [sys.executable, "-c", "import api.config.settings"],
        cwd=BASE_DIR,
        env={**os.environ, **VALID, **changes},
        capture_output=True,
        text=True
    )


def test_valid_production_config_starts():

    result = _start()

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("changes", [
    {"JWT_SECRET": "CHANGE_MOI_SECRET_JWT_64_CHARS_MIN"},
    {"JWT_REFRESH_SECRET": "court"},
    {"DATABASE_URL": "postgresql://user:CHANGE_MOI_MOT_DE_PASSE_FORT@base/tradeapp"},
    {"PUBLIC_API_URL": "https://YOUR_DOMAIN"},
    {"ADMIN_API_KEY": "admin"}
])
def test_example_values_are_refused_in_production(changes):

    result = _start(**changes)

    assert result.returncode != 0
    assert "Configuration de production invalide" in result.stderr


@pytest.mark.parametrize("report, code", [
    ({"TEST": {"symbol": "TEST", "rows_added": 1}}, 0),
    ({"TEST": {"error": "illisible"}}, 1),
    ({}, 1)
])
def test_evening_job_fails_when_no_stock_is_updated(monkeypatch, report, code):

    monkeypatch.setattr(refresh_market, "configure_logging", lambda: None)
    monkeypatch.setattr(refresh_market.quotes_feed, "refresh", lambda: report)

    assert refresh_market.main([]) == code


def test_interrupted_write_keeps_the_previous_history(tmp_path, monkeypatch):

    path = tmp_path / "TEST.xlsx"
    path.write_bytes(b"ancien contenu")

    def crash(*args):
        raise OSError("coupure")

    monkeypatch.setattr(market_data.os, "replace", crash)

    with pytest.raises(OSError):
        market_data._replace_file(path, b"nouveau")

    assert path.read_bytes() == b"ancien contenu"
    assert list(tmp_path.glob("*.tmp")) == []
