#!/usr/bin/env bash
# Create or update the agents in Timon, which runs as its own Linux user. Run as your normal user.
# Usage: timon/install.sh [agent, default all] [linux user, default timon]
set -euo pipefail
cd "$(dirname "$0")"
agents=(paper-trader strategy-scout) # the trader brings the paper desk that both use
[ $# = 0 ] || agents=("$1")
owner="${2:-timon}"
for agent in "${agents[@]}"; do
  [[ "$agent" =~ ^[a-z-]+$ && -d "$agent" ]] || { echo "Usage: $0 [${agents[*]}] [linux user]"; exit 1; }
done
for agent in "${agents[@]}"; do
  extra=()
  [ "$agent" != paper-trader ] || extra=(-C "$PWD/.." pyproject.toml crudehouse)
  echo "Installing $agent. Enter the password of the Linux user $owner if asked."
  tar --exclude=__pycache__ -C "$agent" -cf - . "${extra[@]}" | ssh "$owner@localhost" \
    "mkdir -p ~/$agent && tar -C ~/$agent -xf - && bash ~/$agent/setup.sh"
done
