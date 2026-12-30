#!/usr/bin/env bash
# ============================================================
#  Verifie une configuration de site avec les versions de Nginx livrees par
#  Ubuntu 22.04 (1.18) et 24.04 (1.24). Demande Docker.
#  Usage : bash deploy/test-nginx.sh deploy/nginx.conf
# ============================================================
set -euo pipefail

SITE="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"

for version in 1.18 1.24; do
    echo "== nginx ${version}"
    docker run --rm -v "${SITE}:/site.conf:ro" "nginx:${version}" sh -c '
        set -e
        for domain in YOUR_DOMAIN admin.exemple.com; do
            mkdir -p "/etc/letsencrypt/live/$domain"
            openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=test" \
                -keyout "/etc/letsencrypt/live/$domain/privkey.pem" \
                -out "/etc/letsencrypt/live/$domain/fullchain.pem" 2> /dev/null
        done
        cp /site.conf /etc/nginx/conf.d/default.conf
        nginx -t'
done

# Une IP envoyee par le client ne doit jamais atteindre l'API.
if grep -E '^[^#]*proxy_add_x_forwarded_for' "${SITE}"; then
    echo "ERREUR : X-Forwarded-For doit valoir \$remote_addr (IP falsifiable sinon)."
    exit 1
fi
