"""Tests de l'API du service en ligne (api/), sur une base SQLite en
memoire et un historique synthetique : rien n'est lu ni ecrit dans le vrai
projet."""

import hashlib
from datetime import date
import json
import os

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from api import main
from api.config import settings
from api.config.db import get_db
from api.middlewares import rate_limit
from api.models import Base
from api.services import assistant_service, market_service, paydunya, quotes_feed
from core.engine import market_data


V1 = settings.API_PREFIX


@pytest.fixture
def client(tmp_path, monkeypatch):

    rng = np.random.default_rng(0)

    sessions = 150

    pd.DataFrame({
        "Date": pd.bdate_range("2025-01-01", periods=sessions),
        "Close": 1000 + np.cumsum(rng.normal(0, 10, sessions)),
        "Volume": rng.integers(1, 500, sessions)
    }).to_excel(tmp_path / "TEST.xlsx", index=False)

    monkeypatch.setattr(market_data, "DATA_DIR", tmp_path)
    monkeypatch.setattr(market_data, "REGISTRY_PATH", tmp_path / "structures.json")

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool
    )

    Base.metadata.create_all(engine)

    Session = sessionmaker(bind=engine, expire_on_commit=False)

    def override():
        session = Session()
        try:
            yield session
        finally:
            session.close()

    main.app.dependency_overrides[get_db] = override

    rate_limit.reset_all()

    monkeypatch.setattr(settings, "WARM_CACHE", False)

    # Historique synthetique de 2025 : pas de controle de fraicheur ni de
    # lecture des cours du jour sur le reseau.
    monkeypatch.setattr(settings, "MAX_QUOTE_AGE_DAYS", None)
    monkeypatch.setattr(settings, "AUTO_REFRESH_QUOTES", False)

    with TestClient(main.app) as test_client:
        yield test_client

    main.app.dependency_overrides.clear()


def _register(client, email="a@example.com"):

    response = client.post(
        f"{V1}/auth/register",
        json={"email": email, "password": "motdepasse1"}
    )

    assert response.status_code == 201

    return response.json()["data"]


def _signup(client, email="a@example.com"):
    return {"Authorization": f"Bearer {_register(client, email)['token']}"}


def _data(response):

    body = response.json()

    assert body["success"] is True, body

    return body["data"]


# =========================================================
# FORMAT DES REPONSES
# =========================================================

def test_health(client):
    assert client.get("/health").json() == {"status": "ok", "db": "connected"}


def test_errors_share_one_format(client):

    unknown = client.get(f"{V1}/inconnu")

    assert unknown.status_code == 404
    assert unknown.json() == {"success": False, "message": "Route introuvable"}

    invalid = client.post(f"{V1}/auth/register", json={"email": "a@example.com"})

    assert invalid.status_code == 422
    assert invalid.json()["success"] is False
    assert invalid.json()["details"]


def test_security_headers(client):

    response = client.get("/health")

    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"


# =========================================================
# COMPTE ET SESSIONS
# =========================================================

def test_register_login_and_me(client):

    registered = _register(client)

    assert registered["user"]["plan"] == "free"
    assert registered["refresh_token"]

    conflict = client.post(
        f"{V1}/auth/register",
        json={"email": "A@example.com", "password": "motdepasse1"}
    )

    assert conflict.status_code == 409
    assert conflict.json()["message"] == "Un compte existe déjà avec cette adresse."

    assert client.post(
        f"{V1}/auth/login",
        json={"email": "a@example.com", "password": "mauvais"}
    ).status_code == 401

    token = _data(client.post(
        f"{V1}/auth/login",
        json={"email": "a@example.com", "password": "motdepasse1"}
    ))["token"]

    me = client.get(f"{V1}/account/me", headers={"Authorization": f"Bearer {token}"})

    assert _data(me)["plan"] == "free"
    assert "password_hash" not in _data(me)


def test_requires_token(client):

    assert client.get(f"{V1}/market").status_code == 401

    assert client.get(
        f"{V1}/market",
        headers={"Authorization": "Bearer faux"}
    ).status_code == 401


def test_refresh_token_rotates_and_detects_reuse(client):

    first = _register(client)["refresh_token"]

    rotated = client.post(f"{V1}/auth/refresh", json={"refresh_token": first})

    second = _data(rotated)["refresh_token"]

    assert second != first

    assert client.get(
        f"{V1}/account/me",
        headers={"Authorization": f"Bearer {_data(rotated)['token']}"}
    ).status_code == 200

    # Le refresh token ne sert pas de jeton d'acces.
    assert client.get(
        f"{V1}/account/me",
        headers={"Authorization": f"Bearer {second}"}
    ).status_code == 401

    # Ancien jeton presente de nouveau : fuite supposee, toutes les sessions
    # du compte sont fermees, y compris la plus recente.
    assert client.post(f"{V1}/auth/refresh", json={"refresh_token": first}).status_code == 401
    assert client.post(f"{V1}/auth/refresh", json={"refresh_token": second}).status_code == 401


def test_logout_closes_the_session(client):

    refresh_token = _register(client)["refresh_token"]

    assert client.post(f"{V1}/auth/logout", json={"refresh_token": refresh_token}).status_code == 200

    assert client.post(
        f"{V1}/auth/refresh",
        json={"refresh_token": refresh_token}
    ).status_code == 401


def test_change_password_closes_other_sessions(client):

    registered = _register(client)

    headers = {"Authorization": f"Bearer {registered['token']}"}

    assert client.put(
        f"{V1}/auth/password",
        headers=headers,
        json={"current_password": "mauvais", "new_password": "nouveau-mdp"}
    ).status_code == 401

    session = _data(client.put(
        f"{V1}/auth/password",
        headers=headers,
        json={"current_password": "motdepasse1", "new_password": "nouveau-mdp"}
    ))

    assert client.post(
        f"{V1}/auth/refresh",
        json={"refresh_token": registered["refresh_token"]}
    ).status_code == 401

    assert client.post(
        f"{V1}/auth/refresh",
        json={"refresh_token": session["refresh_token"]}
    ).status_code == 200

    assert client.post(
        f"{V1}/auth/login",
        json={"email": "a@example.com", "password": "nouveau-mdp"}
    ).status_code == 200


def test_login_is_rate_limited(client, monkeypatch):

    monkeypatch.setattr(rate_limit.auth_limiter, "max_requests", 2)

    credentials = {"email": "x@example.com", "password": "mauvais-mdp"}

    for _ in range(2):
        assert client.post(f"{V1}/auth/login", json=credentials).status_code == 401

    blocked = client.post(f"{V1}/auth/login", json=credentials)

    assert blocked.status_code == 429
    assert blocked.json()["success"] is False
    assert "Retry-After" in blocked.headers


def test_delete_account(client):

    headers = _signup(client)

    assert client.delete(f"{V1}/account/me", headers=headers).status_code == 200

    assert client.get(f"{V1}/account/me", headers=headers).status_code == 401


def test_preferences(client):

    headers = _signup(client)

    updated = _data(client.put(
        f"{V1}/account/preferences",
        headers=headers,
        json={"selected_parameters": ["RSI"], "round_trip_fee": 1.5}
    ))

    assert updated["selected_parameters"] == ["RSI"]
    assert updated["round_trip_fee"] == 1.5

    assert client.put(
        f"{V1}/account/preferences",
        headers=headers,
        json={"selected_parameters": ["Inconnu"]}
    ).status_code == 422


# =========================================================
# MARCHE, PORTEFEUILLE, ASSISTANT
# =========================================================

def test_market_and_analysis(client):

    headers = _signup(client)

    overview = _data(client.get(f"{V1}/market", headers=headers))

    assert [entry["symbol"] for entry in overview] == ["TEST"]

    assert overview[0]["decision"] in ("ACHETER", "CONSERVER", "VENDRE")

    # Signal de la seance precedente, pour reperer les bascules.
    assert overview[0]["previous_decision"] in ("ACHETER", "CONSERVER", "VENDRE")

    body = _data(client.get(f"{V1}/structures/TEST/analysis", headers=headers))

    assert body["result"]["decision"] == overview[0]["decision"]

    assert len(body["chart"]["dates"]) == len(body["chart"]["Close"])

    assert client.get(
        f"{V1}/structures/INCONNU/analysis",
        headers=headers
    ).status_code == 404


def test_market_is_revalidated_with_etag(client, tmp_path):

    headers = _signup(client)

    first = client.get(f"{V1}/market", headers=headers)

    etag = first.headers["etag"]

    assert etag.startswith('W/"')

    # Meme version : 304 sans corps.
    again = client.get(f"{V1}/market", headers={**headers, "If-None-Match": etag})

    assert again.status_code == 304
    assert again.content == b""

    analysis = client.get(f"{V1}/structures/TEST/analysis", headers=headers)

    assert client.get(
        f"{V1}/structures/TEST/analysis",
        headers={**headers, "If-None-Match": analysis.headers["etag"]}
    ).status_code == 304

    # D'autres reglages ou de nouveaux cours changent la version.
    client.put(f"{V1}/account/preferences", json={"selected_parameters": ["RSI"]}, headers=headers)

    changed = client.get(f"{V1}/market", headers={**headers, "If-None-Match": etag})

    assert changed.status_code == 200
    assert changed.headers["etag"] != etag

    etag = changed.headers["etag"]

    workbook = tmp_path / "TEST.xlsx"
    workbook.write_bytes(workbook.read_bytes())
    os.utime(workbook, ns=(1, 1))

    assert client.get(f"{V1}/market", headers={**headers, "If-None-Match": etag}).status_code == 200


def test_market_is_computed_once_for_same_settings(client, monkeypatch):

    calls = []

    original = market_service._market_overview

    def counting(preferences):
        calls.append(preferences)
        return original(preferences)

    monkeypatch.setattr(market_service, "_market_overview", counting)

    for email in ("a@example.com", "b@example.com"):
        assert client.get(f"{V1}/market", headers=_signup(client, email)).status_code == 200

    # Deux comptes aux reglages par defaut : un seul calcul.
    assert len(calls) == 1


def test_portfolio_is_private_to_each_user(client):

    alice = _signup(client, "alice@example.com")
    bob = _signup(client, "bob@example.com")

    added = _data(client.post(
        f"{V1}/portfolio/positions",
        headers=alice,
        json={
            "symbol": "TEST",
            "quantity": 10,
            "buy_price": 900,
            "buy_date": "2025-02-03"
        }
    ))

    assert len(added["positions"]) == 1

    # Achat au dernier cours, date du jour : prix et date envoyes ignores.
    bought = added["positions"][0]

    assert bought["buy_price"] == pytest.approx(bought["last_close"])

    assert bought["buy_price"] != 900

    assert bought["buy_date"] == date.today().isoformat()

    assert bought["valuation"]["cost"] == pytest.approx(10 * bought["last_close"])

    # Date de la seance utilisee pour valoriser, reprise au total.
    last_date = added["positions"][0]["last_date"]

    assert len(last_date) == 10 and last_date[4] == "-"

    assert added["totals"]["as_of"] == last_date

    assert _data(client.get(f"{V1}/portfolio", headers=bob))["positions"] == []

    position_id = added["positions"][0]["id"]

    assert client.delete(
        f"{V1}/portfolio/positions/{position_id}",
        headers=bob
    ).status_code == 404

    assert _data(client.delete(
        f"{V1}/portfolio/positions/{position_id}",
        headers=alice
    ))["positions"] == []


def test_purchase_refused_when_todays_quote_is_missing(client, monkeypatch):

    headers = _signup(client)

    # Les cours de TEST s'arretent en 2025 : plus de 5 jours, achat refuse.
    monkeypatch.setattr(settings, "MAX_QUOTE_AGE_DAYS", 5)

    refused = client.post(f"{V1}/portfolio/positions", headers=headers, json={"symbol": "TEST", "quantity": 10})

    assert refused.status_code == 503

    assert "cours du jour" in refused.json()["message"]

    assert _data(client.get(f"{V1}/portfolio", headers=headers))["positions"] == []


def test_free_plan_limits(client, monkeypatch):

    headers = _signup(client)

    monkeypatch.setitem(settings.FREE_LIMITS, "positions", 2)
    monkeypatch.setitem(settings.FREE_LIMITS, "favorites", 0)

    me = _data(client.get(f"{V1}/account/me", headers=headers))

    assert me["limits"] == {"positions": 2, "favorites": 0}

    for _ in range(2):
        assert client.post(f"{V1}/portfolio/positions", headers=headers, json={"symbol": "TEST", "quantity": 1}).status_code == 201

    third = client.post(f"{V1}/portfolio/positions", headers=headers, json={"symbol": "TEST", "quantity": 1})

    assert third.status_code == 402 and "offre gratuite" in third.json()["message"]

    assert client.put(f"{V1}/account/favorites/TEST", headers=headers).status_code == 402


def test_assistant_quota(client, monkeypatch):

    headers = _signup(client)

    monkeypatch.setattr(
        assistant_service,
        "stream_answer",
        lambda context, history: iter(["Réponse ", "simulée"])
    )

    monkeypatch.setitem(settings.ASSISTANT_DAILY_LIMITS, "free", 1)

    question = {"messages": [{"role": "user", "content": "Pourquoi ?"}]}

    first = _data(client.post(
        f"{V1}/structures/TEST/assistant",
        headers=headers,
        json=question
    ))

    assert first["answer"] == "Réponse simulée"

    assert first["assistant"] == {"used": 1, "limit": 1}

    assert client.post(
        f"{V1}/structures/TEST/assistant",
        headers=headers,
        json=question
    ).status_code == 429


def _events(response):
    """Evenements Server-Sent Events d'une reponse : [(nom, donnees)]."""

    events = []

    for block in response.text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        events.append((lines["event"], json.loads(lines["data"])))

    return events


def test_assistant_streams_the_answer(client, monkeypatch):

    headers = _signup(client)

    monkeypatch.setattr(
        assistant_service,
        "stream_answer",
        lambda context, history: iter(["Réponse ", "simulée"])
    )

    monkeypatch.setitem(settings.ASSISTANT_DAILY_LIMITS, "free", 1)

    question = {"messages": [{"role": "user", "content": "Pourquoi ?"}]}

    response = client.post(f"{V1}/structures/TEST/assistant/stream", headers=headers, json=question)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")

    assert _events(response) == [
        ("delta", {"text": "Réponse "}),
        ("delta", {"text": "simulée"}),
        ("done", {"assistant": {"used": 1, "limit": 1}})
    ]

    # Quota atteint : refuse avant le flux, en JSON.
    refused = client.post(f"{V1}/structures/TEST/assistant/stream", headers=headers, json=question)

    assert refused.status_code == 429
    assert refused.json()["success"] is False


def test_assistant_stream_error_gives_the_question_back(client, monkeypatch):

    from core.engine.assistant_chat import AssistantUnavailable

    headers = _signup(client)

    def failing(context, history):
        yield "Début"
        raise AssistantUnavailable("Service injoignable.")

    monkeypatch.setattr(assistant_service, "stream_answer", failing)

    question = {"messages": [{"role": "user", "content": "Pourquoi ?"}]}

    events = _events(client.post(f"{V1}/structures/TEST/assistant/stream", headers=headers, json=question))

    assert events[-1] == ("error", {"message": "Service injoignable."})

    me = _data(client.get(f"{V1}/account/me", headers=headers))

    assert me["assistant"]["used"] == 0


# =========================================================
# PAIEMENT PAYDUNYA
# =========================================================

@pytest.fixture
def paydunya_sandbox(monkeypatch):
    """PayDunya simule : les factures creees sont payees des que le test
    met leur etat a "completed"."""

    invoices = {}

    def create_invoice(user, client=None):
        token = f"test_{len(invoices) + 1}"
        invoices[token] = {"status": "pending", "amount": 5000, "user_id": user.id}
        return token, f"https://paydunya.com/sandbox-checkout/invoice/{token}"

    monkeypatch.setattr(paydunya, "create_invoice", create_invoice)
    monkeypatch.setattr(paydunya, "confirm_invoice", lambda token, client=None: invoices[token])
    monkeypatch.setattr(paydunya, "configured", lambda: True)
    monkeypatch.setattr(settings, "PAYDUNYA_MASTER_KEY", "cle-test")

    return invoices


def test_payment_extends_pro_once(client, paydunya_sandbox):

    headers = _signup(client)

    token = _data(client.post(
        f"{V1}/billing/checkout",
        headers=headers,
        json={"redirect_url": "finadvisor://settings"}
    ))["token"]

    pending = _data(client.post(f"{V1}/billing/confirm", headers=headers, json={"token": token}))

    assert pending["user"]["plan"] == "free"

    paydunya_sandbox[token]["status"] = "completed"

    returned = client.get(
        f"{V1}/billing/return",
        params={"token": token},
        follow_redirects=False
    )

    assert returned.headers["location"].startswith("finadvisor://settings?billing=completed")

    me = _data(client.get(f"{V1}/account/me", headers=headers))

    assert me["plan"] == "pro"
    assert me["assistant"]["limit"] == settings.ASSISTANT_DAILY_LIMITS["pro"]

    first_until = me["pro_until"]

    # Notification arrivee apres le retour : pas de second mois offert.
    client.post(f"{V1}/billing/confirm", headers=headers, json={"token": token})

    assert _data(client.get(f"{V1}/account/me", headers=headers))["pro_until"] == first_until


def test_checkout_rejects_foreign_redirect(client, paydunya_sandbox):

    headers = _signup(client)

    assert client.post(
        f"{V1}/billing/checkout",
        headers=headers,
        json={"redirect_url": "https://site-pirate.example/"}
    ).status_code == 422


def test_ipn_requires_paydunya_hash(client, paydunya_sandbox):

    headers = _signup(client)

    token = _data(client.post(f"{V1}/billing/checkout", headers=headers, json={}))["token"]

    paydunya_sandbox[token]["status"] = "completed"

    form = {"data[invoice][token]": token, "data[hash]": "faux"}

    assert client.post(f"{V1}/billing/ipn", data=form).status_code == 403

    form["data[hash]"] = hashlib.sha512(b"cle-test").hexdigest()

    assert client.post(f"{V1}/billing/ipn", data=form).status_code == 200

    assert _data(client.get(f"{V1}/account/me", headers=headers))["plan"] == "pro"


def test_confirm_other_users_payment_is_refused(client, paydunya_sandbox):

    alice = _signup(client, "alice@example.com")
    bob = _signup(client, "bob@example.com")

    token = _data(client.post(f"{V1}/billing/checkout", headers=alice, json={}))["token"]

    assert client.post(
        f"{V1}/billing/confirm",
        headers=bob,
        json={"token": token}
    ).status_code == 404


# =========================================================
# ADMINISTRATION ET FLUX DE COURS
# =========================================================

def _admin(client, email="admin@example.com"):
    """Compte promu admin directement en base (comme grant_admin)."""

    headers = _signup(client, email)

    db = next(main.app.dependency_overrides[get_db]())

    from api.models import User

    db.query(User).filter(User.email == email).update({"role": "admin"})
    db.commit()

    return headers


def test_admin_requires_key_or_admin_account(client, monkeypatch):

    monkeypatch.setattr(settings, "ADMIN_API_KEY", "secret-admin")

    assert client.post(f"{V1}/admin/structures?name=X", content=b"").status_code == 403

    assert client.post(
        f"{V1}/admin/structures?name=X",
        content=b"",
        headers={"X-Admin-Key": "mauvais"}
    ).status_code == 403

    # Un compte ordinaire n'entre pas ; un jeton invalide rend 401 (a
    # rafraichir), pas 403.
    assert client.get(f"{V1}/admin/stats", headers=_signup(client)).status_code == 403

    assert client.get(
        f"{V1}/admin/stats",
        headers={"Authorization": "Bearer pas-un-jeton"}
    ).status_code == 401

    assert client.get(f"{V1}/admin/stats", headers={"X-Admin-Key": "secret-admin"}).status_code == 200

    assert client.get(f"{V1}/admin/stats", headers=_admin(client)).status_code == 200


def test_role_is_never_set_by_the_public_api(client):

    response = client.post(
        f"{V1}/auth/register",
        json={"email": "pirate@example.com", "password": "motdepasse1", "role": "admin"}
    )

    assert _data(response)["user"]["role"] == "user"


def test_admin_stats_and_structures(client):

    headers = _admin(client)

    _signup(client, "b@example.com")

    stats = _data(client.get(f"{V1}/admin/stats", headers=headers))

    assert stats["users"]["total"] == 2
    assert stats["users"]["admins"] == 1
    assert stats["structures"] == 1
    assert len(stats["signups"]) == 30
    assert stats["signups"][-1]["count"] == 2

    structures = _data(client.get(f"{V1}/admin/structures", headers=headers))

    assert structures[0]["symbol"] == "TEST"
    assert structures[0]["rows"] == 150

    assert "training" in _data(client.get(f"{V1}/admin/model", headers=headers))


def test_admin_manages_users(client):

    headers = _admin(client)

    for index in range(3):
        _signup(client, f"user{index}@example.com")

    page = _data(client.get(f"{V1}/admin/users?limit=2", headers=headers))

    assert page["pagination"] == {"total": 4, "page": 1, "limit": 2, "pages": 2}
    assert all("password_hash" not in user for user in page["items"])

    found = _data(client.get(f"{V1}/admin/users?search=USER1", headers=headers))["items"]

    assert [user["email"] for user in found] == ["user1@example.com"]

    user_id = found[0]["id"]

    updated = _data(client.patch(f"{V1}/admin/users/{user_id}", json={"plan": "pro"}, headers=headers))

    assert updated["effective_plan"] == "pro"

    assert _data(client.get(f"{V1}/admin/users?plan=pro", headers=headers))["pagination"]["total"] == 1

    assert client.patch(
        f"{V1}/admin/users/{user_id}",
        json={"plan": "platinum"},
        headers=headers
    ).status_code == 422

    detail = _data(client.get(f"{V1}/admin/users/{user_id}", headers=headers))

    assert detail["email"] == "user1@example.com"
    assert detail["payments"] == []

    assert client.get(f"{V1}/admin/users/9999", headers=headers).status_code == 404


def test_admin_cannot_demote_itself(client):

    headers = _admin(client)

    me = _data(client.get(f"{V1}/admin/users", headers=headers))["items"][0]

    response = client.patch(f"{V1}/admin/users/{me['id']}", json={"role": "user"}, headers=headers)

    assert response.status_code == 422


def test_admin_revokes_sessions(client):

    headers = _admin(client)

    session = _register(client, "victime@example.com")

    user_id = session["user"]["id"]

    assert client.post(f"{V1}/admin/users/{user_id}/revoke-sessions", headers=headers).status_code == 200

    assert client.post(
        f"{V1}/auth/refresh",
        json={"refresh_token": session["refresh_token"]}
    ).status_code == 401


def test_account_actions_need_an_admin_account_not_the_key(client, monkeypatch):

    monkeypatch.setattr(settings, "ADMIN_API_KEY", "secret-admin")

    user_id = _register(client)["user"]["id"]

    assert client.patch(
        f"{V1}/admin/users/{user_id}",
        json={"plan": "pro"},
        headers={"X-Admin-Key": "secret-admin"}
    ).status_code == 403


def test_admin_edits_identity(client):

    headers = _admin(client)

    user_id = _register(client, "awa@example.com")["user"]["id"]

    updated = _data(client.patch(
        f"{V1}/admin/users/{user_id}",
        json={"first_name": " Awa ", "last_name": "Diop", "phone": "+221770000000"},
        headers=headers
    ))

    assert (updated["first_name"], updated["last_name"]) == ("Awa", "Diop")
    assert updated["plan"] == "free"

    found = _data(client.get(f"{V1}/admin/users?search=diop", headers=headers))["items"]

    assert [user["id"] for user in found] == [user_id]

    # null efface, un champ absent reste.
    cleared = _data(client.patch(f"{V1}/admin/users/{user_id}", json={"phone": None}, headers=headers))

    assert cleared["phone"] is None
    assert cleared["last_name"] == "Diop"


def test_admin_deactivates_and_reactivates(client):

    headers = _admin(client)

    session = _register(client, "b@example.com")

    user_id = session["user"]["id"]

    user_headers = {"Authorization": f"Bearer {session['token']}"}

    off = _data(client.post(f"{V1}/admin/users/{user_id}/deactivate", headers=headers))

    assert off["is_active"] is False

    # Jeton d'acces refuse, sessions fermees, connexion impossible.
    assert client.get(f"{V1}/account/me", headers=user_headers).status_code == 403

    assert client.post(
        f"{V1}/auth/refresh",
        json={"refresh_token": session["refresh_token"]}
    ).status_code == 401

    login = {"email": "b@example.com", "password": "motdepasse1"}

    assert client.post(f"{V1}/auth/login", json=login).status_code == 403

    assert client.post(
        f"{V1}/auth/login",
        json={**login, "password": "mauvais-mdp"}
    ).status_code == 401

    assert _data(client.get(f"{V1}/admin/users?status=inactive", headers=headers))["pagination"]["total"] == 1
    assert _data(client.get(f"{V1}/admin/stats", headers=headers))["users"]["inactive"] == 1

    assert _data(client.post(f"{V1}/admin/users/{user_id}/activate", headers=headers))["is_active"] is True

    assert client.post(f"{V1}/auth/login", json=login).status_code == 200


def test_admin_cannot_deactivate_or_delete_itself(client):

    headers = _admin(client)

    me = _data(client.get(f"{V1}/admin/users", headers=headers))["items"][0]

    assert client.post(f"{V1}/admin/users/{me['id']}/deactivate", headers=headers).status_code == 422
    assert client.delete(f"{V1}/admin/users/{me['id']}", headers=headers).status_code == 422


def test_admin_deletes_user(client):

    headers = _admin(client)

    user_headers = _signup(client, "b@example.com")

    user_id = _data(client.get(f"{V1}/account/me", headers=user_headers))["id"]

    assert client.delete(f"{V1}/admin/users/{user_id}", headers=headers).status_code == 200

    assert client.get(f"{V1}/admin/users/{user_id}", headers=headers).status_code == 404
    assert client.delete(f"{V1}/admin/users/{user_id}", headers=headers).status_code == 404


def test_admin_creates_admin_with_provisional_password(client):

    headers = _admin(client)

    body = {"email": " New@Example.com ", "password": "Provisoire1", "first_name": "Moussa"}

    admin = _data(client.post(f"{V1}/admin/users/admins", json=body, headers=headers))

    assert admin["email"] == "new@example.com"
    assert admin["role"] == "admin"
    assert admin["is_active"] is True
    assert admin["must_change_password"] is True

    assert client.post(f"{V1}/admin/users/admins", json=body, headers=headers).status_code == 409

    # Mot de passe d'admin : majuscule et chiffre exiges.
    assert client.post(
        f"{V1}/admin/users/admins",
        json={"email": "x@example.com", "password": "motdepasse1"},
        headers=headers
    ).status_code == 422

    login = _data(client.post(f"{V1}/auth/login", json={"email": "new@example.com", "password": "Provisoire1"}))

    assert login["user"]["must_change_password"] is True

    new_headers = {"Authorization": f"Bearer {login['token']}"}

    # Back-office ferme tant que le mot de passe provisoire n'est pas change.
    assert client.get(f"{V1}/admin/stats", headers=new_headers).status_code == 403

    changed = _data(client.put(
        f"{V1}/auth/password",
        json={"current_password": "Provisoire1", "new_password": "Personnel2"},
        headers=new_headers
    ))

    assert client.get(
        f"{V1}/admin/stats",
        headers={"Authorization": f"Bearer {changed['token']}"}
    ).status_code == 200


def test_admin_exports_users_csv(client):

    headers = _admin(client)

    _signup(client, "b@example.com")

    response = client.get(f"{V1}/admin/users/export?role=user", headers=headers)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]

    lines = response.content.decode("utf-8-sig").splitlines()

    assert lines[0].startswith("E-mail,Prénom,Nom")
    assert len(lines) == 2
    assert lines[1].startswith("b@example.com,")


# =========================================================
# MOT DE PASSE OUBLIE ET PROFIL
# =========================================================

@pytest.fixture
def outbox(monkeypatch):
    """E-mails envoyes, captures au lieu de partir chez Resend."""

    from api.services import mailer

    sent = []

    monkeypatch.setattr(mailer, "send", lambda to, subject, body: sent.append({"to": to, "body": body}))

    return sent


def _code(mail):
    import re

    return re.search(r"\b(\d{6})\b", mail["body"]).group(1)


def test_forgot_password_resets_with_emailed_code(client, outbox):

    session = _register(client, "b@example.com")

    response = client.post(f"{V1}/auth/forgot-password", json={"email": "B@example.com"})

    assert response.status_code == 200
    assert [mail["to"] for mail in outbox] == ["b@example.com"]

    code = _code(outbox[0])

    check = {"email": "b@example.com", "code": code}

    assert client.post(f"{V1}/auth/verify-reset-code", json=check).status_code == 200

    assert client.post(
        f"{V1}/auth/reset-password",
        json={**check, "new_password": "court"}
    ).status_code == 422

    assert client.post(
        f"{V1}/auth/reset-password",
        json={**check, "new_password": "nouveaumdp1"}
    ).status_code == 200

    # Code a usage unique, anciennes sessions fermees, nouveau mot de passe actif.
    assert client.post(
        f"{V1}/auth/reset-password",
        json={**check, "new_password": "encoreun1"}
    ).status_code == 400

    assert client.post(
        f"{V1}/auth/refresh",
        json={"refresh_token": session["refresh_token"]}
    ).status_code == 401

    assert client.post(
        f"{V1}/auth/login",
        json={"email": "b@example.com", "password": "nouveaumdp1"}
    ).status_code == 200


def test_forgot_password_does_not_reveal_accounts(client, outbox):

    unknown = client.post(f"{V1}/auth/forgot-password", json={"email": "inconnu@example.com"})

    assert unknown.status_code == 200
    assert outbox == []

    assert client.post(
        f"{V1}/auth/verify-reset-code",
        json={"email": "inconnu@example.com", "code": "123456"}
    ).status_code == 400


def test_reset_code_attempts_are_limited(client, outbox, monkeypatch):

    monkeypatch.setattr(settings, "RESET_CODE_MAX_ATTEMPTS", 2)

    _register(client, "b@example.com")

    client.post(f"{V1}/auth/forgot-password", json={"email": "b@example.com"})

    code = _code(outbox[0])

    wrong = "000000" if code != "000000" else "111111"

    for _ in range(2):
        assert client.post(
            f"{V1}/auth/verify-reset-code",
            json={"email": "b@example.com", "code": wrong}
        ).status_code == 400

    # Essais epuises : meme le bon code est refuse.
    assert client.post(
        f"{V1}/auth/verify-reset-code",
        json={"email": "b@example.com", "code": code}
    ).status_code == 400


def test_user_updates_profile(client):

    headers = _signup(client)

    profile = _data(client.patch(
        f"{V1}/account/me",
        json={"first_name": "Awa", "last_name": " Diop ", "phone": ""},
        headers=headers
    ))

    assert (profile["first_name"], profile["last_name"], profile["phone"]) == ("Awa", "Diop", None)

    # Le role et l'offre ne passent pas par le profil.
    profile = _data(client.patch(f"{V1}/account/me", json={"role": "admin", "plan": "pro"}, headers=headers))

    assert profile["role"] == "user"
    assert profile["plan"] == "free"
    assert profile["first_name"] == "Awa"


def test_admin_lists_payments(client):

    headers = _admin(client)

    page = _data(client.get(f"{V1}/admin/payments", headers=headers))

    assert page["items"] == []
    assert page["pagination"]["total"] == 0


def test_quotes_feed_appends_sessions(client):

    before = len(market_data.load_structure("TEST"))

    feed = quotes_feed.parse_feed(
        b"name,date,open,high,low,close,volume\n"
        b"test,2030-01-02,1000,1010,990,1005,12\n"
        b"test,2030-01-03,1005,1020,1000,1015,30\n"
    )

    report = quotes_feed.apply_feed(feed)

    assert report["test"] == {"symbol": "TEST", "rows_added": 2}

    history = market_data.load_structure("TEST")

    assert len(history) == before + 2

    assert history["Close"].iloc[-1] == 1015


# =========================================================
# MIGRATIONS
# =========================================================

def test_migrations_match_models(tmp_path):
    """Les migrations Alembic produisent exactement le schema des modeles :
    un modele modifie sans migration fait echouer ce test."""

    from alembic import command
    from alembic.autogenerate import compare_metadata
    from alembic.config import Config
    from alembic.migration import MigrationContext

    url = f"sqlite:///{tmp_path / 'migrations.db'}"

    config = Config(str(settings.BASE_DIR / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)

    command.upgrade(config, "head")

    with create_engine(url).connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []

    command.downgrade(config, "base")


def test_outdated_database_is_reported(tmp_path):

    from alembic import command
    from alembic.config import Config

    from api.main import missing_migration

    url = f"sqlite:///{tmp_path / 'retard.db'}"

    config = Config(str(settings.BASE_DIR / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)

    command.upgrade(config, "0007")
    assert missing_migration(create_engine(url)) is not None

    command.upgrade(config, "head")
    assert missing_migration(create_engine(url)) is None


def test_alerts_signal_changes_and_seen(client, monkeypatch):

    from api.services import alerts_service, market_service

    market_service.results_cache.clear()

    # Historique stabilise factice : le signal bascule a chaque seance.
    def alternating(symbol, preferences):
        dates = pd.bdate_range("2025-06-02", periods=market_service.HISTORY_SESSIONS)
        return [
            ({"Date": day}, {"decision": "ACHETER" if index % 2 else "VENDRE"}, None, None)
            for index, day in enumerate(dates)
        ]

    monkeypatch.setattr(market_service, "decision_history", alternating)

    headers = _signup(client)

    body = _data(client.get(f"{V1}/alerts", headers=headers))

    signals = [a for a in body["alerts"] if a["kind"] == "signal"]

    assert len(signals) == alerts_service.ALERT_SESSIONS

    assert signals[0]["before"] != signals[0]["after"]

    # Plus recentes d'abord, identifiants uniques, toutes non lues.
    assert [a["date"] for a in signals] == sorted((a["date"] for a in signals), reverse=True)

    assert len({a["id"] for a in body["alerts"]}) == len(body["alerts"])

    assert body["unread"] == len(body["alerts"])

    seen = _data(client.post(f"{V1}/alerts/seen", headers=headers))

    assert seen["unread"] == 0

    assert _data(client.get(f"{V1}/alerts", headers=headers))["unread"] == 0

    market_service.results_cache.clear()


def test_market_analysis_and_alerts_share_the_stable_signal(client):

    from api.services import market_service

    market_service.results_cache.clear()

    headers = _signup(client)

    entry = _data(client.get(f"{V1}/market", headers=headers))[0]

    result = _data(client.get(f"{V1}/structures/TEST/analysis", headers=headers))["result"]

    # Meme signal sur le Marche et l'Analyse, fonde sur le score lisse.
    assert entry["decision"] == result["decision"]

    assert entry["score"] == result["score"]

    assert "session_score" in result and "session_decision" in result

    analysis = _data(client.get(f"{V1}/structures/TEST/analysis", headers=headers))

    assert analysis["round_trip_fee"] > 0


def test_favorites_and_targeted_alerts(client, monkeypatch):

    from api.services import market_service

    market_service.results_cache.clear()

    def alternating(symbol, preferences):
        dates = pd.bdate_range("2025-06-02", periods=market_service.HISTORY_SESSIONS)
        return [
            ({"Date": day}, {"decision": "ACHETER" if index % 2 else "VENDRE"}, None, None)
            for index, day in enumerate(dates)
        ]

    monkeypatch.setattr(market_service, "decision_history", alternating)

    headers = _signup(client)

    assert _data(client.get(f"{V1}/account/favorites", headers=headers)) == []

    # Sans favori ni position : alertes sur tous les titres.
    assert _data(client.get(f"{V1}/alerts", headers=headers))["alerts"]

    assert client.put(f"{V1}/account/favorites/INCONNU", headers=headers).status_code == 404

    assert _data(client.put(f"{V1}/account/favorites/TEST", headers=headers)) == ["TEST"]

    # Ajout idempotent.
    assert _data(client.put(f"{V1}/account/favorites/TEST", headers=headers)) == ["TEST"]

    alerts = _data(client.get(f"{V1}/alerts", headers=headers))["alerts"]

    assert alerts and all(a["favorite"] for a in alerts)

    assert _data(client.delete(f"{V1}/account/favorites/TEST", headers=headers)) == []

    market_service.results_cache.clear()


def test_demo_routes_are_public_and_read_only(client):

    # Sans jeton : Marche et Analyse en lecture.
    market = client.get(f"{V1}/demo/market")

    assert market.status_code == 200

    assert [entry["symbol"] for entry in _data(market)] == ["TEST"]

    analysis = client.get(f"{V1}/demo/structures/TEST/analysis")

    assert analysis.status_code == 200

    assert _data(analysis)["result"]["decision"] in ("ACHETER", "CONSERVER", "VENDRE")

    assert client.get(f"{V1}/demo/structures/INCONNU/analysis").status_code == 404

    # Le reste demande toujours un compte.
    for method, path in (
        ("get", "/market"),
        ("get", "/portfolio"),
        ("get", "/alerts"),
        ("get", "/account/favorites"),
        ("post", "/structures/TEST/assistant/stream")
    ):
        assert getattr(client, method)(f"{V1}{path}").status_code == 401


# =========================================================
# CORRECTIFS : COMPTES CREES PAR L'ADMIN, NOTIFICATIONS, SIKA FINANCE
# =========================================================

def test_admin_creates_app_user_who_must_change_password(client):

    headers = _admin(client)

    body = {"email": "client@example.com", "password": "provisoire1", "plan": "pro"}

    user = _data(client.post(f"{V1}/admin/users", json=body, headers=headers))

    assert user["role"] == "user" and user["must_change_password"] is True

    login = _data(client.post(f"{V1}/auth/login", json={"email": "client@example.com", "password": "provisoire1"}))

    assert login["user"]["must_change_password"] is True

    assert login["user"]["plan"] == "pro" and login["user"]["limits"]["positions"] is None

    changed = _data(client.put(
        f"{V1}/auth/password",
        json={"current_password": "provisoire1", "new_password": "personnel2"},
        headers={"Authorization": f"Bearer {login['token']}"}
    ))

    me = _data(client.get(f"{V1}/account/me", headers={"Authorization": f"Bearer {changed['token']}"}))

    assert me["must_change_password"] is False

    # Sans mot de passe provisoire si l'admin le decoche.
    free = _data(client.post(
        f"{V1}/admin/users",
        json={"email": "libre@example.com", "password": "provisoire1", "must_change_password": False},
        headers=headers
    ))

    assert free["must_change_password"] is False


def test_buy_and_sell_alerts_follow_notification_settings(client, monkeypatch):

    from api.services import market_service

    market_service.results_cache.clear()

    # ACHETER -> CONSERVER -> VENDRE -> CONSERVER -> ACHETER ...
    cycle = ["ACHETER", "CONSERVER", "VENDRE", "CONSERVER"]

    def history(symbol, preferences):
        dates = pd.bdate_range("2025-06-02", periods=market_service.HISTORY_SESSIONS)
        return [({"Date": day}, {"decision": cycle[i % 4]}, None, None) for i, day in enumerate(dates)]

    monkeypatch.setattr(market_service, "decision_history", history)

    headers = _signup(client)

    body = _data(client.get(f"{V1}/alerts", headers=headers))

    signals = [a for a in body["alerts"] if a["kind"] == "signal"]

    # Retours a CONSERVER : pas d'alerte.
    assert signals and {a["after"] for a in signals} == {"ACHETER", "VENDRE"}

    assert {a["action"] for a in signals} == {"buy", "sell"}

    prefs = _data(client.get(f"{V1}/account/preferences", headers=headers))

    assert prefs["notifications"] == {"enabled": True, "buy": True, "sell": True, "dividend": True}

    saved = _data(client.put(f"{V1}/account/preferences", json={"notifications": {"buy": False}}, headers=headers))

    assert saved["notifications"] == {"enabled": True, "buy": False, "sell": True, "dividend": True}

    body = _data(client.get(f"{V1}/alerts", headers=headers))

    assert {a["action"] for a in body["alerts"] if a["kind"] == "signal"} == {"sell"}

    assert body["unread"] > 0

    # Notifications coupees : liste consultable, aucune pastille.
    _data(client.put(f"{V1}/account/preferences", json={"notifications": {"enabled": False}}, headers=headers))

    body = _data(client.get(f"{V1}/alerts", headers=headers))

    assert body["alerts"] and body["unread"] == 0 and body["notifications"]["enabled"] is False

    market_service.results_cache.clear()


SIKA_PAGE = """
<table><tr><th>Nom</th><th>Ouverture</th><th>+Haut</th><th>+Bas</th><th>Dernier</th><th>Variation</th></tr>
<tr><td>BRVM COMPOSITE</td><td>512.94</td><td>512.94</td><td>512.94</td><td>512.94</td><td>0.02%</td></tr></table>
<table><tr><th>Nom</th><th>Ouverture</th><th>+Haut</th><th>+Bas</th><th>Volume (titres)</th>
<th>Volume (XOF)</th><th>Dernier</th><th>Variation</th></tr>
<tr><td class="allf"><a href="/marches/cotation_TST.ci">TEST</a></td><td>1&nbsp;010</td><td>1&nbsp;020</td>
<td>1&nbsp;000</td><td>1&nbsp;835</td><td>16&nbsp;698&nbsp;500</td><td><b>1&nbsp;015</b></td><td>-1.09%</td></tr>
<tr><td><a>AUTRE TITRE</a></td><td>50</td><td>50</td><td>50</td><td>10</td><td>500</td><td><b>50</b></td><td>0%</td></tr>
</table>
"""


def test_sika_page_updates_followed_stocks_only(client, monkeypatch):

    import datetime as dt

    from api.services import sika_feed

    page = sika_feed.parse_page(SIKA_PAGE)

    assert page.to_dict("records")[0] == {
        "name": "TEST", "open": 1010.0, "high": 1020.0, "low": 1000.0, "volume": 1835.0, "close": 1015.0
    }

    # Mercredi 18/11/2026 : avant 9 h, la page montre la seance de mardi.
    utc = dt.timezone.utc
    assert sika_feed.session_date(dt.datetime(2026, 11, 18, 8, 0, tzinfo=utc), []) == pd.Timestamp("2026-11-17")
    assert sika_feed.session_date(dt.datetime(2026, 11, 18, 10, 0, tzinfo=utc), []) == pd.Timestamp("2026-11-18")
    # Samedi : seance du vendredi.
    assert sika_feed.session_date(dt.datetime(2026, 11, 21, 12, 0, tzinfo=utc), []) == pd.Timestamp("2026-11-20")

    monkeypatch.setattr(sika_feed, "fetch", lambda client=None: SIKA_PAGE.encode())
    monkeypatch.setattr(sika_feed, "session_date", lambda now=None: pd.Timestamp("2026-11-18"))

    headers = _signup(client)

    body = _data(client.post(f"{V1}/market/refresh", headers=headers))

    # TEST mis a jour ; AUTRE TITRE, inconnu de l'app, n'est pas cree.
    assert body["date"] == "2026-11-18"
    assert body["updated"] == 1
    assert set(market_data.get_structures()) == {"TEST"}

    # Achat au cours du jour (fraicheur controlee).
    monkeypatch.setattr(settings, "MAX_QUOTE_AGE_DAYS", 5)

    from api.services import portfolio_service

    db = next(main.app.dependency_overrides[get_db]())

    from api.models import User

    user = db.query(User).one()

    added = portfolio_service.add_position(db, user, {"symbol": "TEST", "quantity": 2}, today=dt.date(2026, 11, 18))

    position = added["positions"][0]

    assert position["buy_price"] == 1015 and position["buy_date"] == "2026-11-18"
    assert position["awaiting_quote"] is False and position["valuation"] is not None

    sika_feed._last.update(at=0.0, report=None)


def test_no_variation_across_a_gap_in_quotes(client, tmp_path):

    from api.services import market_service

    market_service.results_cache.clear()

    # Une seance isolee onze mois apres la fin de l'historique.
    history = pd.read_excel(tmp_path / "TEST.xlsx")
    late = pd.DataFrame({"Date": [pd.Timestamp("2026-11-17")], "Close": [history["Close"].iloc[-1] * 1.3], "Volume": [10]})
    pd.concat([history, late]).to_excel(tmp_path / "TEST.xlsx", index=False)

    headers = _signup(client)

    entry = _data(client.get(f"{V1}/market", headers=headers))[0]

    assert entry["date"].startswith("2026-11-17")
    assert entry["pct"] is None and entry["gap_from"] is not None
    assert entry["changes"] == [] and entry["previous_decision"] is None

    assert market_service.is_gap("2025-12-31", "2026-11-17")
    assert not market_service.is_gap("2026-11-13", "2026-11-17")

    market_service.results_cache.clear()


def test_signal_hidden_while_history_is_incomplete(client, tmp_path):

    from api.services import market_service

    path = tmp_path / "TEST.xlsx"
    full = pd.read_excel(path)

    # Trou de deux mois juste avant les cinq dernieres seances.
    dates = pd.to_datetime(full["Date"])
    broken = full.copy()
    broken["Date"] = dates.where(dates.index >= len(full) - 5, dates - pd.Timedelta(days=60))
    broken.to_excel(path, index=False)
    market_service.results_cache.clear()

    headers = _signup(client)

    entry = _data(client.get(f"{V1}/market", headers=headers))[0]

    assert entry["decision"] is None and entry["score"] is None
    assert entry["incomplete"]["sessions_left"] > 0

    for url, auth in ((f"{V1}/structures/TEST/analysis", headers), (f"{V1}/demo/structures/TEST/analysis", {})):
        body = _data(client.get(url, headers=auth))
        assert body["result"]["decision"] is None and body["ml"]["probability_up"] is None
        assert body["incomplete"]["from"] < body["incomplete"]["to"]
        assert body["close"] and body["chart"]["Close"]
        assert not any(word in " ".join(body["narration"]) for word in ("achat", "vente", "conserver"))

    assert [a for a in _data(client.get(f"{V1}/alerts", headers=headers))["alerts"] if a["kind"] == "signal"] == []

    # L'assistant refuse, sans decompter de question.
    asked = client.post(
        f"{V1}/structures/TEST/assistant", headers=headers,
        json={"messages": [{"role": "user", "content": "Dois-je acheter ?"}]}
    )
    assert asked.status_code == 422 and "Historique incomplet" in asked.json()["message"]
    assert _data(client.get(f"{V1}/account/me", headers=headers))["assistant"]["used"] == 0

    # Cours manquants importes : le signal revient seul.
    full.to_excel(path, index=False)
    market_service.results_cache.clear()

    entry = _data(client.get(f"{V1}/market", headers=headers))[0]
    assert entry["incomplete"] is None and entry["decision"] in ("ACHETER", "CONSERVER", "VENDRE")


def test_purchase_of_stock_absent_from_sika_explains_why(client, monkeypatch):

    from api.services import sika_feed

    headers = _signup(client)

    monkeypatch.setattr(settings, "MAX_QUOTE_AGE_DAYS", 5)
    monkeypatch.setattr(settings, "AUTO_REFRESH_QUOTES", True)
    monkeypatch.setattr(sika_feed, "refresh", lambda *a, **k: {"structures": {}, "missing": ["TEST"]})

    refused = client.post(f"{V1}/portfolio/positions", headers=headers, json={"symbol": "TEST", "quantity": 1})

    assert refused.status_code == 503
    assert "pas coté sur Sika Finance" in refused.json()["message"]


def test_purchase_uses_todays_quote_even_when_yesterdays_is_known(client, monkeypatch):

    from api.services import portfolio_service, sika_feed

    monkeypatch.setattr(settings, "MAX_QUOTE_AGE_DAYS", 5)
    monkeypatch.setattr(settings, "AUTO_REFRESH_QUOTES", True)
    monkeypatch.setattr(sika_feed, "fetch", lambda client=None: SIKA_PAGE.encode())

    session = {"day": pd.Timestamp("2026-11-17")}
    monkeypatch.setattr(sika_feed, "session_date", lambda now=None: session["day"])

    try:
        sika_feed.refresh(force=True)
        sika_feed._last.update(at=0.0, report=None)

        # Le lendemain, le cours de la veille (1015) n'est plus le cours actuel.
        session["day"] = pd.Timestamp("2026-11-18")
        page = SIKA_PAGE.replace("1&nbsp;015", "1&nbsp;018")
        assert page != SIKA_PAGE
        monkeypatch.setattr(sika_feed, "fetch", lambda client=None: page.encode())

        price, day = portfolio_service.current_quote(
            "TEST", {"adjust_dividends": True}, today=date(2026, 11, 18)
        )

        assert price == 1018 and day == pd.Timestamp("2026-11-18")
    finally:
        sika_feed._last.update(at=0.0, report=None)


def test_sika_alias_links_a_stock_named_differently(client):

    from api.services import sika_feed

    # "BIBI CI" s'appelle "BICICI" sur Sika Finance.
    market_data._write_registry({"TEST": {"name": "BIBI CI", "aliases": ["BICICI"]}})

    page = pd.DataFrame([{"name": "BICICI", "open": 32495, "high": 32495, "low": 32200, "volume": 179, "close": 32200}])

    rows, missing = sika_feed.known_rows(page, pd.Timestamp("2026-11-17"))

    assert rows.to_dict("records")[0]["name"] == "BIBI CI" and missing == []

    assert market_data.match_structure_name("BICICI") == "BIBI CI"


# =========================================================
# TOUTE LA COTE, TITRES DEJA DETENUS, VENTES
# =========================================================

@pytest.fixture
def sika(client, monkeypatch):
    """Page Sika Finance du 18/11/2026, sans reseau."""

    from api.services import board_service, sika_feed

    calls = []

    def fetch(client=None):
        calls.append(1)
        return SIKA_PAGE.replace("<a>AUTRE", '<a href="/marches/cotation_AUTR.ci">AUTRE').encode()

    monkeypatch.setattr(sika_feed, "fetch", fetch)
    monkeypatch.setattr(sika_feed, "session_date", lambda now=None: pd.Timestamp("2026-11-18"))
    monkeypatch.setattr(settings, "AUTO_REFRESH_QUOTES", True)

    sika_feed._last.update(at=0.0, report=None)
    board_service._tried["at"] = None

    yield calls

    sika_feed._last.update(at=0.0, report=None)
    board_service._tried["at"] = None


def test_board_lists_every_brvm_stock(client, sika):

    headers = _signup(client)

    board = _data(client.get(f"{V1}/market/board", headers=headers))

    assert board["date"] == "2026-11-18"
    assert board["indices"] == [{"name": "BRVM Composite", "value": 512.94, "pct": 0.02}]

    by_symbol = {stock["symbol"]: stock for stock in board["stocks"]}

    assert set(by_symbol) == {"TEST", "AUTR"}
    assert by_symbol["TEST"]["analysed"] is True and by_symbol["TEST"]["pct"] == -1.09
    assert by_symbol["AUTR"]["analysed"] is False and by_symbol["AUTR"]["close"] == 50

    # Cote deja lue : la page n'est pas redemandee, et l'ETag suffit.
    again = client.get(f"{V1}/demo/market/board")
    assert again.status_code == 200 and len(sika) == 1
    assert client.get(f"{V1}/demo/market/board", headers={"If-None-Match": again.headers["etag"]}).status_code == 304


def test_board_survives_an_unavailable_page(client, sika, monkeypatch):

    from api.services import sika_feed

    def broken(client=None):
        sika.append(1)
        raise RuntimeError("hors ligne")

    monkeypatch.setattr(sika_feed, "fetch", broken)

    # Les titres suivis restent visibles, et l'echec n'est pas retente a
    # chaque requete.
    for _ in range(2):
        board = _data(client.get(f"{V1}/demo/market/board"))
        assert [stock["symbol"] for stock in board["stocks"]] == ["TEST"]

    assert len(sika) == 1


def test_board_freshness():

    import datetime as dt

    from api.services.board_service import is_stale

    utc = dt.timezone.utc
    friday, monday = pd.Timestamp("2026-11-20"), pd.Timestamp("2026-11-23")

    def snapshot(hour):
        return {"date": "2026-11-20", "fetched_at": dt.datetime(2026, 11, 20, hour, 0, tzinfo=utc).isoformat()}

    assert not is_stale(snapshot(11), dt.datetime(2026, 11, 20, 11, 5, tzinfo=utc), friday)
    assert is_stale(snapshot(11), dt.datetime(2026, 11, 20, 11, 30, tzinfo=utc), friday)
    # Lue apres la cloture : valable tout le week-end, plus le lundi.
    assert not is_stale(snapshot(17), dt.datetime(2026, 11, 22, 12, 0, tzinfo=utc), friday)
    assert is_stale(snapshot(17), dt.datetime(2026, 11, 23, 10, 0, tzinfo=utc), monday)


def test_stock_without_history_can_be_held(client, sika):

    headers = _signup(client)

    client.get(f"{V1}/market/board", headers=headers)

    added = client.post(f"{V1}/portfolio/positions", headers=headers, json={
        "symbol": "AUTR", "quantity": 10, "owned": True, "buy_price": 40, "buy_date": "2024-03-01"
    })

    assert added.status_code == 201

    position = _data(added)["positions"][0]

    assert (position["name"], position["analysed"]) == ("AUTRE TITRE", False)
    assert position["buy_price"] == 40 and position["buy_date"] == "2024-03-01"
    assert position["valuation"]["gain"] == pytest.approx(100)

    # Le titre devient suivi sous un autre symbole : la ligne le suit.
    market_data.save_uploaded_structure(
        _workbook(pd.DataFrame({"Date": pd.bdate_range("2025-01-01", periods=80), "Close": 60.0, "Volume": 1})), "AUTRE TITRE"
    )

    position = _data(client.get(f"{V1}/portfolio", headers=headers))["positions"][0]

    assert position["analysed"] is True and position["symbol"] != "AUTR" and position["last_close"] == 60


def _workbook(frame):

    import io

    buffer = io.BytesIO()
    frame.to_excel(buffer, index=False)
    buffer.seek(0)

    return buffer


@pytest.mark.parametrize("change", [
    {"buy_price": None}, {"buy_date": None}, {"buy_price": 0}, {"buy_date": "2999-01-01"}, {"buy_date": "1990-01-01"}
])
def test_own_purchase_is_checked(client, change):

    body = {"symbol": "TEST", "quantity": 1, "owned": True, "buy_price": 900, "buy_date": "2025-02-03", **change}

    response = client.post(f"{V1}/portfolio/positions", headers=_signup(client), json=body)

    assert response.status_code in (400, 422), response.json()


def test_unknown_stock_is_refused(client):

    response = client.post(f"{V1}/portfolio/positions", headers=_signup(client), json={
        "symbol": "INCONNU", "quantity": 1, "owned": True, "buy_price": 900, "buy_date": "2025-02-03"
    })

    assert response.status_code == 404


def test_portfolio_day_gain(client):

    headers = _signup(client)

    body = {"symbol": "TEST", "quantity": 10, "owned": True, "buy_price": 900}

    _data(client.post(f"{V1}/portfolio/positions", headers=headers, json={**body, "buy_date": "2025-02-03"}))

    closes = market_service.load_prepared("TEST")["Close"]

    day = _data(client.get(f"{V1}/portfolio", headers=headers))["totals"]["day"]

    assert day["amount"] == pytest.approx(10 * (closes.iloc[-1] - closes.iloc[-2]))
    assert day["pct"] == pytest.approx((closes.iloc[-1] / closes.iloc[-2] - 1) * 100)


def test_sell_part_then_all_then_cancel(client):

    alice, bob = _signup(client, "alice@example.com"), _signup(client, "bob@example.com")

    position = _data(client.post(f"{V1}/portfolio/positions", headers=alice, json={
        "symbol": "TEST", "quantity": 10, "owned": True, "buy_price": 1000, "buy_date": "2025-02-03"
    }))["positions"][0]

    url = f"{V1}/portfolio/positions/{position['id']}/sale"

    sale = {"quantity": 4, "price": 1200, "date": "2025-03-03"}

    # Trop d'actions, avant l'achat, dans le futur, position d'un autre.
    assert client.post(url, headers=alice, json={**sale, "quantity": 11}).status_code == 422
    assert client.post(url, headers=alice, json={**sale, "date": "2025-01-01"}).status_code == 422
    assert client.post(url, headers=alice, json={**sale, "date": "2999-01-01"}).status_code == 422
    assert client.post(url, headers=bob, json=sale).status_code == 404

    body = _data(client.post(url, headers=alice, json=sale))

    # 4 x 200 de gain, moins 2 % de frais sur 4 000 investis.
    assert body["positions"][0]["quantity"] == 6
    assert body["sales"][0]["net"] == pytest.approx(720)
    assert body["totals"]["realized"] == pytest.approx(720)
    assert body["totals"]["cost"] == pytest.approx(6000)

    body = _data(client.post(url, headers=alice, json={**sale, "quantity": 6}))

    assert body["positions"] == [] and len(body["sales"]) == 2

    first, second = body["sales"][1]["id"], body["sales"][0]["id"]

    assert client.delete(f"{V1}/portfolio/sales/{first}", headers=bob).status_code == 404

    client.delete(f"{V1}/portfolio/sales/{first}", headers=alice)
    body = _data(client.delete(f"{V1}/portfolio/sales/{second}", headers=alice))

    # Les deux ventes annulees reforment une seule ligne.
    assert [p["quantity"] for p in body["positions"]] == [10] and body["sales"] == []

    # Un compte avec des ventes se supprime entierement.
    _data(client.post(f"{V1}/portfolio/positions/{body['positions'][0]['id']}/sale", headers=alice, json=sale))
    assert client.delete(f"{V1}/account/me", headers=alice).status_code == 200
