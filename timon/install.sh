#!/usr/bin/env bash
# Create or update an agent in Timon, which runs as its own Linux user. Run as your normal user.
# Usage: timon/install.sh strategy-scout [linux user, default timon]
set -euo pipefail
cd "$(dirname "$0")"
agent="${1:-}"
owner="${2:-timon}"
[[ "$agent" =~ ^[a-z-]+$ && -d "$agent" ]] || { echo "Usage: $0 strategy-scout [linux user]"; exit 1; }
echo "Enter the password of the Linux user $owner if asked."
tar -C "$agent" -cf - . | ssh "$owner@localhost" \
  "mkdir -p ~/$agent && tar -C ~/$agent -xf - && bash ~/$agent/setup.sh"
