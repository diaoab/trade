#!/usr/bin/env bash
# ============================================================
#  Trade API — Controle de l'etat du serveur (toutes les 5 min, crontab)
#  Sort en erreur si l'API, le disque ou les sauvegardes posent probleme ;
#  deploy/cron-job.sh transmet le resultat au service de surveillance.
# ============================================================
set -uo pipefail

APP_DIR="${APP_DIR:-/var/www/trade-api}"
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8000/health}"
MAX_DISK_PERCENT="${MAX_DISK_PERCENT:-85}"
problems=0

problem() { echo "[monitor] $(date '+%Y-%m-%d %H:%M:%S') $1"; problems=1; }

curl -fs --max-time 10 "${HEALTH_URL}" > /dev/null || problem "l'API ou sa base ne repond pas"

disk="$(df -P "${APP_DIR}" | awk 'NR == 2 {sub("%", "", $5); print $5}')"
[ "${disk}" -lt "${MAX_DISK_PERCENT}" ] || problem "disque rempli a ${disk} %"

# Sauvegarde quotidienne : une de moins de 26 h doit exister.
[ -n "$(find "${APP_DIR}/backups" -name 'tradeapp_*.sql.gz' -mmin -1560 2> /dev/null | head -1)" ] \
    || problem "aucune sauvegarde de moins de 26 h"

exit "${problems}"
