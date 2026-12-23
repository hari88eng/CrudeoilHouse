#!/usr/bin/env bash
# Install or update the recorder as a service that starts on boot. Run as your normal user.
set -euo pipefail
cd "$(dirname "$0")/.."
grep -q '^UPSTOX_ANALYTICS_TOKEN=.' .env 2>/dev/null || { echo "Put your token in .env first (see README)."; exit 1; }
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q -e .
sed -e "s|@USER@|$(id -un)|" -e "s|@REPO@|$PWD|" deploy/crudehouse-recorder.service.in |
  sudo tee /etc/systemd/system/crudehouse-recorder.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable crudehouse-recorder
sudo systemctl restart crudehouse-recorder
echo "Running. See it with: .venv/bin/crudehouse status"
