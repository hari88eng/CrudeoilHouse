#!/usr/bin/env bash
# Runs as the Linux user that owns Timon. timon/install.sh copies this folder there and starts it.
set -euo pipefail
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:$PATH"
name=paper-trader
desk="$HOME/crude-desk"
prices=/var/lib/crudehouse
[ -r "$prices/prices.db" ] || { echo "No prices in $prices yet. Run ./deploy/install.sh first."; exit 1; }

# The desk's program stays outside the agents' folders, so they can run it but not change it.
mkdir -p "$desk/shared/rules" notes
[ -f "$desk/shared/LESSONS.md" ] || printf '# Lessons\n\nNone yet.\n' >"$desk/shared/LESSONS.md"
[ -d "$desk/venv" ] || python3 -m venv "$desk/venv"
rm -rf "$desk/src"
mkdir "$desk/src"
mv pyproject.toml crudehouse "$desk/src/"
"$desk/venv/bin/pip" install -q --force-reinstall --no-deps "$desk/src"
"$desk/venv/bin/pip" install -q "$desk/src" # its dependencies, when they are missing
cat >"$desk/desk" <<END
#!/bin/sh
DESK_DIR="$desk/shared" DESK_PRICES="$prices/prices.db" exec "$desk/venv/bin/python" -m crudehouse.desk "\$@"
END
chmod +x "$desk/desk"
ln -sfn "$desk/desk" desk
ln -sfn "$desk/shared" shared

settings=(--display-name "Paper Trader" --role research --cwd "$PWD" --permission-mode acceptEdits
  --allowed-tools "Bash(./desk:*),mcp__timon__agent_send_message,mcp__timon__agent_pick_message"
  --prompt-file prompt.md)
agents="$(timon list </dev/null)" # stops here if Timon is not running
if grep -q "\"$name\"" <<<"$agents"; then
  timon agent update "$name" "${settings[@]}" </dev/null >/dev/null
  echo "Updated Paper Trader. Its rules and results were kept."
else
  timon agent create "$name" --backend claude "${settings[@]}" </dev/null >/dev/null
  echo "Created Paper Trader. Find it on Timon's Agents page."
fi
timon agent extra-dirs add "$name" "$desk/shared" --write </dev/null >/dev/null
timon agent extra-dirs add "$name" "$prices" </dev/null >/dev/null

review="Paper Trader daily review"
triggers="$(timon trigger list --source schedule </dev/null)"
if ! grep -q "\"$review\"" <<<"$triggers"; then
  timon trigger create --source schedule --name "$review" --cron "20 9 * * 1-5" --tz Asia/Kolkata \
    --task-agent "$name" --strict-agent --prompt "Do your daily review." </dev/null >/dev/null
  echo "It reviews its trades on weekdays at 9:20. Change or pause that on Timon's Triggers page."
fi
