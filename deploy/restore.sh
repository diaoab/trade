#!/usr/bin/env bash
# ============================================================
#  Trade API — Restauration d'une sauvegarde
#  Usage : bash deploy/restore.sh backups/tradeapp_X.sql.gz [backups/tradedata_X.tar.gz]
#
#  REMPLACE la base actuelle. En une seule transaction : si la restauration
#  echoue, la base reste telle qu'elle etait.
# ============================================================
set -euo pipefail

APP_DIR="${APP_DIR:-/var/www/trade-api}"
COMPOSE="docker compose -f ${APP_DIR}/docker-compose.prod.yml"
DB_FILE="${1:?Usage : restore.sh <base.sql.gz> [donnees.tar.gz]}"
DATA_FILE="${2:-}"

setting() {
    grep -E "^$1=" "${APP_DIR}/.env" 2> /dev/null | tail -1 | cut -d= -f2- || true
}

DB_NAME="$(setting DB_NAME)"; DB_NAME="${DB_NAME:-tradeapp}"
DB_USER="$(setting DB_USER)"; DB_USER="${DB_USER:-tradeuser}"

gzip -t "${DB_FILE}"
if [ -n "${DATA_FILE}" ]; then gzip -t "${DATA_FILE}"; fi

echo "La base ${DB_NAME} va etre REMPLACEE par ${DB_FILE}."
read -r -p "Taper RESTAURER pour continuer : " answer
[ "${answer}" = "RESTAURER" ] || { echo "Annule."; exit 1; }

${COMPOSE} stop backend
# Quoi qu'il arrive, l'API redemarre.
trap '${COMPOSE} up -d --no-build backend' EXIT

{ echo "DROP SCHEMA public CASCADE; CREATE SCHEMA public;"; gzip -dc "${DB_FILE}"; } \
    | ${COMPOSE} exec -T postgres psql -q -U "${DB_USER}" -d "${DB_NAME}" \
        -v ON_ERROR_STOP=1 --single-transaction > /dev/null
echo "[restore] Base restauree."

if [ -n "${DATA_FILE}" ]; then
    ${COMPOSE} run --rm --no-deps -T jobs tar -xzf - -C /var/data < "${DATA_FILE}"
    echo "[restore] Donnees de marche restaurees."
fi
