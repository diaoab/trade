#!/usr/bin/env bash
# ============================================================
#  Trade API — Sauvegarde PostgreSQL et donnees de marche
#  Usage : bash deploy/backup-postgres.sh   (planifie par deploy/crontab)
#
#   • pg_dump via le conteneur postgres, compresse en .gz
#   • archive du volume de donnees (historiques, modele, resultats)
#   • copie hors du serveur si BACKUP_REMOTE est defini dans .env (rclone)
#   • garde KEEP_DAYS jours sur le serveur, REMOTE_KEEP_DAYS a distance
#  Restaurer : bash deploy/restore.sh <base.sql.gz> [donnees.tar.gz]
# ============================================================
set -euo pipefail
umask 077   # comptes et adresses e-mail : lisibles par ce seul utilisateur

APP_DIR="${APP_DIR:-/var/www/trade-api}"
BACKUP_DIR="${APP_DIR}/backups"
TIMESTAMP=$(date +"%Y%m%d_%H%M%S")
KEEP_DAYS=7
REMOTE_KEEP_DAYS=30
COMPOSE="docker compose -f ${APP_DIR}/docker-compose.prod.yml"

setting() {
    grep -E "^$1=" "${APP_DIR}/.env" 2> /dev/null | tail -1 | cut -d= -f2- || true
}

DB_NAME="$(setting DB_NAME)"; DB_NAME="${DB_NAME:-tradeapp}"
DB_USER="$(setting DB_USER)"; DB_USER="${DB_USER:-tradeuser}"
BACKUP_REMOTE="$(setting BACKUP_REMOTE)"

mkdir -p "${BACKUP_DIR}"

echo "[backup] $(date '+%Y-%m-%d %H:%M:%S') — Debut"

# Ecrit sous un nom provisoire fixe (reecrit la fois suivante), renomme une
# fois verifie : une sauvegarde interrompue ne passe jamais pour une bonne.
DB_PARTIAL="${BACKUP_DIR}/.base-en-cours"
DB_FILE="${BACKUP_DIR}/tradeapp_${TIMESTAMP}.sql.gz"
${COMPOSE} exec -T postgres pg_dump -U "${DB_USER}" "${DB_NAME}" | gzip > "${DB_PARTIAL}"
# (grep lit tout le flux : avec -q il couperait gzip, et pipefail echouerait.)
gzip -dc "${DB_PARTIAL}" | grep "PostgreSQL database dump complete" > /dev/null
mv "${DB_PARTIAL}" "${DB_FILE}"
echo "[backup] Base : ${DB_FILE} ($(du -sh "${DB_FILE}" | cut -f1))"

DATA_PARTIAL="${BACKUP_DIR}/.donnees-en-cours"
DATA_FILE="${BACKUP_DIR}/tradedata_${TIMESTAMP}.tar.gz"
# tar sort en 1 si un fichier change pendant la lecture : archive utilisable.
${COMPOSE} exec -T backend sh -c 'tar -czf - -C /var/data .; code=$?; [ "$code" -le 1 ]' > "${DATA_PARTIAL}"
gzip -t < "${DATA_PARTIAL}"
mv "${DATA_PARTIAL}" "${DATA_FILE}"
echo "[backup] Donnees : ${DATA_FILE} ($(du -sh "${DATA_FILE}" | cut -f1))"

if [ -n "${BACKUP_REMOTE}" ]; then
    echo "[backup] Copie vers ${BACKUP_REMOTE}..."
    rclone copy "${DB_FILE}" "${BACKUP_REMOTE}"
    rclone copy "${DATA_FILE}" "${BACKUP_REMOTE}"
    rclone delete --min-age "${REMOTE_KEEP_DAYS}d" --include "trade*_*.gz" "${BACKUP_REMOTE}"
else
    echo "[backup] ATTENTION : BACKUP_REMOTE vide, sauvegarde sur ce serveur seulement."
fi

find "${BACKUP_DIR}" -name "trade*_*.gz" -mtime "+${KEEP_DAYS}" -delete
echo "[backup] Sauvegardes locales conservees : $(find "${BACKUP_DIR}" -name 'trade*_*.gz' | wc -l)"

echo "[backup] $(date '+%Y-%m-%d %H:%M:%S') — Termine"
