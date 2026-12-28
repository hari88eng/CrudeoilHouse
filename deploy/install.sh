#!/usr/bin/env bash
# Install or update everything as services that start on boot. Run as your normal user.
set -euo pipefail
cd "$(dirname "$0")/.."
grep -q '^UPSTOX_ANALYTICS_TOKEN=.' .env 2>/dev/null || { echo "Put your token in .env first (see README)."; exit 1; }
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q -e .
for name in crudehouse-recorder crudehouse-dashboard crudehouse-research crudehouse-share; do
  sed -e "s|@USER@|$(id -un)|" -e "s|@REPO@|$PWD|" "deploy/$name.service.in" |
    sudo tee "/etc/systemd/system/$name.service" >/dev/null
done
sudo cp deploy/crudehouse-research.timer deploy/crudehouse-share.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now crudehouse-research.timer crudehouse-share.timer
sudo systemctl enable crudehouse-recorder crudehouse-dashboard
sudo systemctl restart crudehouse-recorder crudehouse-dashboard
sudo systemctl start --no-block crudehouse-research # a first run now, on the days stored so far
echo "Running. Open http://127.0.0.1:8050, or run: .venv/bin/crudehouse status"
