#!/usr/bin/env bash
# Runs as the Linux user that owns Timon. timon/install.sh copies this folder there and starts it.
set -euo pipefail
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:$PATH"
name=strategy-scout
mkdir -p transcripts library ideas
[ -f library/INDEX.md ] || printf '# Strategies\n\nNone yet.\n' >library/INDEX.md
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q --upgrade 'yt-dlp[default,deno]' # YouTube changes often, so take the newest
desk="$HOME/crude-desk" # made by the Paper Trader
[ ! -d "$desk" ] || { ln -sfn "$desk/desk" desk && ln -sfn "$desk/shared" shared; }
tools="Bash(.venv/bin/python transcript.py:*),Bash(./desk help),Bash(./desk test:*),Bash(./desk results)"
tools+=",WebSearch,WebFetch,mcp__timon__agent_send_message,mcp__timon__agent_pick_message"
settings=(--display-name "Strategy Scout" --role research --cwd "$PWD" --permission-mode acceptEdits
  --allowed-tools "$tools" --prompt-file prompt.md)
agents="$(timon list </dev/null)" # stops here if Timon is not running
if grep -q "\"$name\"" <<<"$agents"; then
  timon agent update "$name" "${settings[@]}" </dev/null >/dev/null
  echo "Updated Strategy Scout. Its library was kept."
else
  timon agent create "$name" --backend claude "${settings[@]}" </dev/null >/dev/null
  echo "Created Strategy Scout. Find it on Timon's Agents page."
fi
if [ -d "$desk" ]; then
  timon agent extra-dirs add "$name" "$desk/shared" --write </dev/null >/dev/null
  timon agent extra-dirs add "$name" /var/lib/crudehouse </dev/null >/dev/null
fi
