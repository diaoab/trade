#!/usr/bin/env bash
# ============================================================
#  Trade API — Lance une tache planifiee et signale son resultat
#  Usage : bash deploy/cron-job.sh VARIABLE_DE_PING commande...
#
#  VARIABLE_DE_PING nomme une adresse du .env (ex. BACKUP_PING_URL), au
#  format healthchecks.io : appelee telle quelle si la tache reussit, avec
#  /fail sinon. Si rien n'arrive a l'heure (serveur eteint), le service
#  previent aussi. Adresse vide : la tache tourne sans surveillance.
# ============================================================
set -uo pipefail

APP_DIR="${APP_DIR:-/var/www/trade-api}"
url="$(grep -E "^$1=" "${APP_DIR}/.env" 2> /dev/null | tail -1 | cut -d= -f2-)"
shift

"$@"
code=$?

if [ -n "${url}" ]; then
    [ "${code}" -eq 0 ] || url="${url}/fail"
    curl -fsS --max-time 10 --retry 3 -o /dev/null "${url}" || echo "[cron] signal de surveillance non envoye"
fi

exit "${code}"
