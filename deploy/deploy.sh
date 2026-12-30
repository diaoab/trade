#!/usr/bin/env bash
# ============================================================
#  Trade API — Mise a jour sur le VPS, avec retour arriere
#  Usage : bash deploy/deploy.sh [commit]   (par defaut : origin/main)
#  Le workflow GitHub .github/workflows/deploy.yml lance ce meme script avec
#  le commit valide par la CI.
#
#  1. sauvegarde de la base  2. build (l'ancienne version tourne encore)
#  3. bascule  4. si l'API ne repond pas : base et image precedentes
# ============================================================
set -euo pipefail

APP_DIR="${APP_DIR:-/var/www/trade-api}"
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8000/health}"
HEALTH_ATTEMPTS="${HEALTH_ATTEMPTS:-45}"   # 2 s entre deux essais
COMPOSE="docker compose -f docker-compose.prod.yml"
IMAGE="trade-api"

wait_healthy() {
    for _ in $(seq 1 "${HEALTH_ATTEMPTS}"); do
        curl -fs --max-time 5 "${HEALTH_URL}" > /dev/null && return 0
        sleep 2
    done
    return 1
}

rollback() {
    local revision="$1"

    echo "[deploy] ERREUR : la nouvelle version ne repond pas. Logs :"
    ${COMPOSE} logs --tail=50 backend || true

    if [ -z "${revision}" ]; then
        echo "[deploy] Pas de version precedente en ligne : aucun retour arriere possible."
        return
    fi

    echo "[deploy] Retour a la version precedente (base : ${revision})..."
    ${COMPOSE} stop backend
    # L'ancienne image ne connait pas les nouvelles migrations : c'est la
    # nouvelle qui les annule.
    ${COMPOSE} run --rm --no-deps -T backend python -m alembic downgrade "${revision}" \
        || echo "[deploy] Migrations non annulees (aucune appliquee, ou nouvelle image inutilisable)."
    docker tag "${IMAGE}:previous" "${IMAGE}:latest"
    ${COMPOSE} up -d --no-build --force-recreate backend

    if wait_healthy; then
        echo "[deploy] Version precedente remise en ligne."
    else
        echo "[deploy] ECHEC du retour arriere : intervention manuelle necessaire (deploy/restore.sh)."
    fi
}

# Tout est dans une fonction : bash l'a lue en entier avant que git ne
# remplace ce fichier.
main() {
    local target="${1:-origin/main}" revision=""

    cd "${APP_DIR}"

    if [ ! -f ".env" ]; then
        echo "[deploy] ERREUR : fichier .env manquant dans ${APP_DIR}"
        echo "         Copier .env.example vers .env et remplir toutes les valeurs."
        exit 1
    fi

    mkdir -p backups

    # Deux deploiements ne doivent pas se croiser.
    if command -v flock > /dev/null; then
        exec 9> backups/.deploy.lock
        flock -n 9 || { echo "[deploy] Un deploiement est deja en cours."; exit 1; }
    fi

    echo "[deploy] Code : ${target}"
    git fetch --quiet origin main
    git merge --ff-only "${target}"

    if curl -fs --max-time 5 "${HEALTH_URL}" > /dev/null; then
        revision="$(${COMPOSE} exec -T backend python -m alembic current 2> /dev/null | awk 'NF {print $1}' | tail -1)"
        echo "[deploy] Sauvegarde avant mise a jour (base : ${revision})..."
        APP_DIR="${APP_DIR}" bash deploy/backup-postgres.sh
        docker tag "${IMAGE}:latest" "${IMAGE}:previous"
    fi

    echo "[deploy] Build..."
    ${COMPOSE} build backend

    echo "[deploy] Bascule..."
    ${COMPOSE} up -d --remove-orphans postgres backend

    if ! wait_healthy; then
        rollback "${revision}"
        exit 1
    fi

    ${COMPOSE} ps
    docker image prune -f > /dev/null
    echo "[deploy] API en ligne — $(git rev-parse --short HEAD) — $(date '+%Y-%m-%d %H:%M:%S')"
}

main "$@"
