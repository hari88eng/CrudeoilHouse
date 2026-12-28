#!/usr/bin/env bash
# Put the dashboard on your ngrok address. It has no login: anyone with the link can view it. Run as your normal user.
# Usage: deploy/install-ngrok.sh your-name.ngrok-free.dev [--with-timon [port]]
# With --with-timon, the address opens Timon's sign-in page and the dashboard moves to /crude/.
set -euo pipefail
cd "$(dirname "$0")/.."
domain="${1:-}"
domain="${domain#https://}"
domain="${domain%/}"
timon=""
[ "${2:-}" = "--with-timon" ] && timon="${3:-3100}"
if [[ ! "$domain" =~ ^[A-Za-z0-9.-]+$ || "$timon" =~ [^0-9] || ( -n "${2:-}" && -z "$timon" ) ]]; then
  echo "Usage: $0 your-name.ngrok-free.dev [--with-timon [port]]"
  exit 1
fi
ngrok="$(command -v ngrok)" || { echo "Install ngrok first: https://ngrok.com/download"; exit 1; }
"$ngrok" config check >/dev/null || { echo "Save your token first: ngrok config add-authtoken ..."; exit 1; }
if systemctl is-active --quiet trading-ngrok; then
  echo "TradingSystem's tunnel is running, and a free ngrok account has only one address."
  echo "To use the address here instead: sudo systemctl disable --now trading-ngrok"
  exit 1
fi
port="$(sed -n 's/^DASHBOARD_PORT=//p' .env 2>/dev/null | tail -1 || true)"
port="${port:-8050}"
public="$port"

if [ -n "$timon" ]; then
  if ! curl -s -o /dev/null --max-time 10 "http://127.0.0.1:$timon/"; then
    echo "Timon does not answer on port $timon. As the user that owns it, run: timon app status"
    exit 1
  fi
  if ! command -v caddy >/dev/null; then
    sudo apt-get install -y caddy
    sudo systemctl disable --now caddy # its default page; this project runs its own copy below
  fi
  public=8051
  mkdir -p var
  sed -e "s|@PORT@|$port|" -e "s|@TIMON@|$timon|" deploy/Caddyfile.in >var/Caddyfile
  sed -e "s|@USER@|$(id -un)|" -e "s|@REPO@|$PWD|" -e "s|@CADDY@|$(command -v caddy)|" \
    deploy/crudehouse-router.service.in |
    sudo tee /etc/systemd/system/crudehouse-router.service >/dev/null
elif [ -f /etc/systemd/system/crudehouse-router.service ]; then
  sudo systemctl disable --now crudehouse-router
  sudo rm /etc/systemd/system/crudehouse-router.service
fi

# The Timon tab on the dashboard. An address you set yourself is left alone when Timon is not shared.
if [ -f .env ]; then
  if [ -n "$timon" ]; then
    sed -i '/^TIMON_URL=/d' .env
    [ -z "$(tail -c1 .env)" ] || echo >>.env
    echo "TIMON_URL=https://$domain/" >>.env
  else
    sed -i "s|^TIMON_URL=https://$domain/\$|TIMON_URL=|" .env
  fi
fi

sed -e "s|@USER@|$(id -un)|" -e "s|@REPO@|$PWD|" -e "s|@NGROK@|$ngrok|" \
  -e "s|@PORT@|$public|" -e "s|@DOMAIN@|$domain|" deploy/crudehouse-ngrok.service.in |
  sudo tee /etc/systemd/system/crudehouse-ngrok.service >/dev/null
sudo systemctl daemon-reload
if [ -n "$timon" ]; then
  sudo systemctl enable crudehouse-router
  sudo systemctl restart crudehouse-router
fi
sudo systemctl enable crudehouse-ngrok
sudo systemctl restart crudehouse-dashboard crudehouse-ngrok
rm -f var/ngrok-policy.yml # left by an earlier version that used a password
if [ -n "$timon" ]; then
  echo "Timon: https://$domain   Dashboard: https://$domain/crude/"
else
  echo "Open https://$domain"
fi
