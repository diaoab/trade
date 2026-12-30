"""Point d'entree de l'API du service en ligne.

Lancer en local :
    python -m alembic upgrade head
    python -m uvicorn api.main:app --reload
Documentation interactive : http://127.0.0.1:8000/docs
"""

import logging
import threading
from contextlib import asynccontextmanager

from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.orm import Session

from api.config import settings
from api.config.db import engine, get_db
from api.config.security import CORS_CONFIG
from api.middlewares.error_handler import register_error_handlers
from api.middlewares.rate_limit import GlobalRateLimitMiddleware
from api.middlewares.request_logger import RequestLoggerMiddleware
from api.routes import api_router
from api.services import alerts_service, market_service
from api.utils.logger import configure_logging
from api.utils.response import fail


configure_logging()

logger = logging.getLogger("api.startup")


def missing_migration(bind):
    """Version attendue si le schema de la base est en retard, sinon None."""

    scripts = ScriptDirectory(str(settings.BASE_DIR / "api" / "migrations"))

    with bind.connect() as connection:
        current = MigrationContext.configure(connection).get_current_revision()

    head = scripts.get_current_head()

    return head if current != head else None


def check_schema():
    """Une base en retard d'une migration donne des erreurs 503 sans rapport
    apparent : le dire des le demarrage, avec la commande a lancer."""

    try:
        expected = missing_migration(engine)
    except Exception:
        logger.exception("Version du schema de la base illisible")
        return

    if expected:
        logger.error(
            "Base %s pas a jour (version %s attendue) : lancer "
            "python -m alembic upgrade head avec la meme DATABASE_URL",
            engine.url.render_as_string(hide_password=True), expected
        )


def warm_market_cache():
    """Calcule les indicateurs de tous les titres (reglages par defaut) :
    sans cela, le premier GET /market apres un demarrage prend plusieurs
    secondes."""

    try:
        market_service.market_overview(None)
    except Exception:
        logger.exception("Prechauffage du cache du marche en echec")

    # Alertes : une analyse par seance examinee, encore plus longue a froid.
    try:
        alerts_service.cached_events(None)
    except Exception:
        logger.exception("Prechauffage du cache des alertes en echec")


@asynccontextmanager
async def lifespan(app):

    check_schema()

    if settings.WARM_CACHE:
        # En arriere-plan : l'API repond (et /health passe) sans attendre.
        threading.Thread(target=warm_market_cache, daemon=True).start()

    yield


app = FastAPI(
    lifespan=lifespan,
    title="Financial AI Advisor",
    description=(
        "Analyse technique et modèle expérimental sur les titres de la "
        "BRVM. Outil d'aide à l'analyse, pas un conseil en investissement."
    ),
    docs_url="/docs" if settings.ENABLE_DOCS else None,
    redoc_url=None,
    openapi_url="/openapi.json" if settings.ENABLE_DOCS else None
)

# ── Middlewares (le dernier ajoute s'execute en premier) ───────────────────
app.add_middleware(GlobalRateLimitMiddleware)
app.add_middleware(CORSMiddleware, **CORS_CONFIG)
app.add_middleware(RequestLoggerMiddleware)

register_error_handlers(app)


# ── Health check (hors versioning : sonde Docker / Nginx) ──────────────────
@app.get("/health", include_in_schema=False)
def health(db: Session = Depends(get_db)):

    try:
        db.execute(text("SELECT 1"))
    except Exception:
        return fail("Base de données injoignable", 503)

    return {"status": "ok", "db": "connected"}


# ── Routes metier ──────────────────────────────────────────────────────────
app.include_router(api_router, prefix=settings.API_PREFIX)
