#!/usr/bin/env bash
# Put the dashboard on your ngrok address, behind a password. Run as your normal user.
# Usage: deploy/install-ngrok.sh your-name.ngrok-free.dev
set -euo pipefail
cd "$(dirname "$0")/.."
domain="${1:-}"
domain="${domain#https://}"
domain="${domain%/}"
[[ "$domain" =~ ^[A-Za-z0-9.-]+$ ]] || { echo "Usage: $0 your-name.ngrok-free.dev"; exit 1; }
ngrok="$(command -v ngrok)" || { echo "Install ngrok first: https://ngrok.com/download"; exit 1; }
"$ngrok" config check >/dev/null || { echo "Save your token first: ngrok config add-authtoken ..."; exit 1; }
if systemctl is-active --quiet trading-ngrok; then
  echo "TradingSystem's tunnel is running, and a free ngrok account has only one address."
  echo "To use the address here instead: sudo systemctl disable --now trading-ngrok"
  exit 1
fi
port="$(sed -n 's/^DASHBOARD_PORT=//p' .env 2>/dev/null | tail -1 || true)"

policy=var/ngrok-policy.yml
mkdir -p var
if [ ! -f "$policy" ]; then
  password="$(od -An -N12 -tx1 /dev/urandom | tr -d ' \n')"
  (umask 077 && cat >"$policy") <<EOF
on_http_request:
  - actions:
      - type: basic-auth
        config:
          realm: CrudeoilHouse
          credentials:
            - "crude:$password"
EOF
fi

sed -e "s|@USER@|$(id -un)|" -e "s|@REPO@|$PWD|" -e "s|@NGROK@|$ngrok|" \
  -e "s|@PORT@|${port:-8050}|" -e "s|@DOMAIN@|$domain|" deploy/crudehouse-ngrok.service.in |
  sudo tee /etc/systemd/system/crudehouse-ngrok.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable crudehouse-ngrok
sudo systemctl restart crudehouse-ngrok
echo "Open https://$domain"
sed -n 's/^ *- "\(crude\):\(.*\)"$/User name: \1\nPassword:  \2/p' "$policy"
