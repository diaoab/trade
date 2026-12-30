#!/usr/bin/env bash
# ============================================================
#  Essai de la pile de production dans un dossier et un projet Docker jetables :
#  build, migrations PostgreSQL, inscription, sauvegarde, restauration.
#  Usage : bash deploy/test-production.sh   (Docker ; port 8000 libre)
#  Ne pas lancer sur le serveur : memes noms de conteneurs que la production.
# ============================================================
set -euo pipefail

SOURCE="$(cd "$(dirname "$0")/.." && pwd)"

if docker ps -a --format '{{.Names}}' | grep -E '^trade_(backend|postgres)$'; then
    echo "Des conteneurs trade_* existent deja : essai annule."
    exit 1
fi

APP_DIR="$(mktemp -d)/trade-api-essai"
export APP_DIR COMPOSE_PROJECT_NAME="trade-api-essai"
mkdir -p "${APP_DIR}/backups"
cd "${SOURCE}"
cp -R api core deploy alembic.ini Dockerfile .dockerignore requirements.txt requirements.lock \
    docker-compose.prod.yml "${APP_DIR}/"
mkdir "${APP_DIR}/data"
cp data/structures.json "${APP_DIR}/data/"
cd "${APP_DIR}"

COMPOSE="docker compose -f docker-compose.prod.yml"
URL="http://127.0.0.1:8000"
trap 'docker stop trade-nginx-essai > /dev/null 2>&1 || true; ${COMPOSE} logs --tail=30 backend; ${COMPOSE} --profile jobs down --volumes --remove-orphans' EXIT

secret() { od -An -N32 -tx1 /dev/urandom | tr -d ' \n'; }
cat > .env <<ENV
DB_NAME=tradeapp
DB_USER=tradeuser
DB_PASSWORD=$(secret)
JWT_SECRET=$(secret)
JWT_REFRESH_SECRET=$(secret)
CORS_ORIGINS=https://admin.test
PUBLIC_API_URL=https://api.test
ENV

wait_healthy() {
    for _ in $(seq 1 60); do
        curl -fs "${URL}/health" > /dev/null && return 0
        sleep 1
    done
    echo "ERREUR : l'API ne repond pas."
    return 1
}

post() { curl -s -o /dev/null -w '%{http_code}' -H 'Content-Type: application/json' -d "$2" "${URL}/trade/v1$1"; }
expect() { [ "$2" = "$3" ] && echo "ok : $1" || { echo "ERREUR : $1 ($2, attendu $3)"; exit 1; }; }

echo "== Build et demarrage"
${COMPOSE} build backend
${COMPOSE} up -d postgres backend
wait_healthy

echo "== Migrations a jour avec les modeles, sous PostgreSQL"
${COMPOSE} exec -T backend python -m alembic check
${COMPOSE} exec -T backend test -s /var/data/data/structures.json

ACCOUNT='{"email": "essai@example.com", "password": "motdepasse1"}'
expect "inscription" "$(post /auth/register "${ACCOUNT}")" 201

echo "== Sauvegarde, perte, restauration"
bash deploy/backup-postgres.sh
MAX_DISK_PERCENT=101 bash deploy/monitor.sh   # (le disque du poste n'est pas en cause)
${COMPOSE} exec -T postgres psql -q -U tradeuser -d tradeapp -c 'TRUNCATE users CASCADE'
expect "compte perdu" "$(post /auth/login "${ACCOUNT}")" 401
echo RESTAURER | bash deploy/restore.sh backups/tradeapp_*.sql.gz backups/tradedata_*.tar.gz
wait_healthy
expect "compte restaure" "$(post /auth/login "${ACCOUNT}")" 200

echo "== Fausse IP a travers Nginx : la limite de connexions doit tenir"
docker run -d --rm --name trade-nginx-essai --network container:trade_backend \
    -v "${APP_DIR}/deploy/nginx.conf:/site.conf:ro" nginx:1.24 sh -c '
        mkdir -p /etc/letsencrypt/live/YOUR_DOMAIN
        openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=test" \
            -keyout /etc/letsencrypt/live/YOUR_DOMAIN/privkey.pem \
            -out /etc/letsencrypt/live/YOUR_DOMAIN/fullchain.pem 2> /dev/null
        cp /site.conf /etc/nginx/conf.d/default.conf
        exec nginx -g "daemon off;"' > /dev/null
sleep 3
last=""
for i in $(seq 1 12); do
    last="$(docker exec trade-nginx-essai curl -sk -o /dev/null -w '%{http_code}' \
        -H "X-Forwarded-For: 10.0.0.${i}" -H 'Content-Type: application/json' \
        -d '{"email": "essai@example.com", "password": "mauvais-mdp"}' \
        https://127.0.0.1/trade/v1/auth/login)"
done
expect "12 mots de passe avec 12 fausses IP : bloque" "${last}" 429

echo "== Conteneur des taches planifiees"
${COMPOSE} run --rm -T jobs python -m api.jobs.cleanup_expired_tokens

echo "== Essai reussi"
