#!/usr/bin/env bash
# ============================================================
#  Trade API — Setup initial VPS Ubuntu 22.04 / 24.04
#  Usage  : sudo bash deploy/setup-server.sh --domain api.example.com \
#             [--admin-domain admin.example.com] [--email moi@example.com]
#  Lancer UNE SEULE FOIS apres le premier login root sur le VPS
# ============================================================
set -euo pipefail

# ── Parametres configurables ─────────────────────────────────────────────────
APP_USER="tradeapp"
APP_DIR="/var/www/trade-api"
DOMAIN="${DOMAIN:-YOUR_DOMAIN}"   # ou : DOMAIN=api.example.com sudo bash setup-server.sh
ADMIN_DOMAIN="${ADMIN_DOMAIN:-}"      # back-office (facultatif)
EMAIL="${EMAIL:-}"                    # contact Let's Encrypt (facultatif)
ADMIN_DIR="/var/www/trade-admin"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --domain) DOMAIN="$2"; shift 2 ;;
        --admin-domain) ADMIN_DOMAIN="$2"; shift 2 ;;
        --email) EMAIL="$2"; shift 2 ;;
        *) echo "Option inconnue : $1"; exit 1 ;;
    esac
done

if [[ "$DOMAIN" == "YOUR_DOMAIN" ]]; then
    echo "ATTENTION : DOMAIN non defini."
    echo "  Usage : sudo bash deploy/setup-server.sh --domain api.example.com"
    exit 1
fi

echo "==> [1/8] Mise a jour des paquets"
apt-get update -qq && apt-get upgrade -y -qq

echo "==> [2/8] Installation des dependances systeme"
apt-get install -y -qq \
    curl git ufw cron \
    nginx certbot python3-certbot-nginx \
    ca-certificates \
    fail2ban unattended-upgrades \
    docker.io docker-compose-v2

systemctl enable --now docker cron fail2ban

# Correctifs de securite installes automatiquement
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'APT'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT

echo "==> [3/8] Creation de l'utilisateur applicatif '${APP_USER}'"
id "${APP_USER}" &>/dev/null || useradd -m -s /bin/bash "${APP_USER}"
usermod -aG docker "${APP_USER}"

echo "==> [4/8] Creation de l'arborescence de l'application"
# APP_DIR reste vide : git clone refuse un dossier qui contient deja des
# fichiers. backups/ est cree par deploy.sh.
mkdir -p "${APP_DIR}" "${ADMIN_DIR}" /var/www/certbot
chown "${APP_USER}:${APP_USER}" "${APP_DIR}" "${ADMIN_DIR}"
chmod 750 "${APP_DIR}"
# Lisible par nginx ; ecrit par l'utilisateur applicatif, sans passer par root.
chmod 755 "${ADMIN_DIR}"

echo "==> [5/8] Configuration du pare-feu (UFW)"
# Port SSH reellement utilise : ne pas se couper l'acces au serveur.
SSH_PORTS="$(sshd -T 2>/dev/null | awk '$1 == "port" {print $2}' || true)"
ufw --force reset
ufw default deny incoming
ufw default allow outgoing
for port in ${SSH_PORTS:-22}; do ufw allow "${port}/tcp"; done
ufw allow 80/tcp
ufw allow 443/tcp
ufw --force enable

echo "==> [6/8] Certificat SSL via Certbot (webroot)"
# Le site HTTPS reference des certificats encore absents : un site HTTP
# provisoire sert d'abord le challenge ACME.
cat > /etc/nginx/sites-available/trade-api <<NGINX
server {
    listen 80;
    server_name ${DOMAIN} ${ADMIN_DOMAIN};
    location /.well-known/acme-challenge/ { root /var/www/certbot; }
}
NGINX
ln -sf /etc/nginx/sites-available/trade-api /etc/nginx/sites-enabled/trade-api
rm -f /etc/nginx/sites-enabled/default
nginx -t && systemctl reload nginx

if [[ -n "${EMAIL}" ]]; then
    CONTACT=(--email "${EMAIL}")
else
    CONTACT=(--register-unsafely-without-email)
fi

for name in "${DOMAIN}" ${ADMIN_DOMAIN:+"${ADMIN_DOMAIN}"}; do
    certbot certonly --webroot -w /var/www/certbot \
        -d "${name}" \
        --non-interactive --agree-tos --keep-until-expiring \
        "${CONTACT[@]}"
done

echo "==> [7/8] Configuration Nginx definitive"
cp "${SCRIPT_DIR}/nginx.conf" /etc/nginx/sites-available/trade-api
sed -i "s/YOUR_DOMAIN/${DOMAIN}/g" /etc/nginx/sites-available/trade-api
nginx -t && systemctl reload nginx

echo "==> [8/8] Renouvellement automatique des certificats"
# Le paquet certbot renouvelle deja (certbot.timer) ; nginx doit seulement
# relire le nouveau certificat.
mkdir -p /etc/letsencrypt/renewal-hooks/deploy
cat > /etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh <<'HOOK'
#!/bin/sh
systemctl reload nginx
HOOK
chmod +x /etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh
systemctl enable --now certbot.timer

echo ""
echo "============================================"
echo " Setup termine pour ${DOMAIN} !"
echo ""
echo " Etapes suivantes (en tant que ${APP_USER}) :"
echo "   1. git clone <repo> ${APP_DIR}"
echo "   2. cd ${APP_DIR}"
echo "   3. cp .env.example .env && nano .env   (remplir TOUTES les valeurs)"
echo "      chmod 600 .env"
echo "   4. bash deploy/deploy.sh"
echo "   5. crontab deploy/crontab              (cours du soir, purge, sauvegardes)"
echo "   6. importer les historiques et entrainer le modele (voir README)"
echo "============================================"
