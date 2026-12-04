#!/usr/bin/env bash
# A private Warden daemon for trying the window: its own runtime, config and data folders
# under DIR, the replay model (no model is asked: wakes fail open), dry run, its own
# browser port. It never talks to the user's real daemon or database.
#
#   scripts/test-daemon.sh DIR [PORT]     (foreground; Ctrl-C or kill stops it)
#
# Then point the window or the CLI at it with the same XDG_RUNTIME_DIR:
#   XDG_RUNTIME_DIR=DIR/run scripts/screenshot.sh status out.png
#   XDG_RUNTIME_DIR=DIR/run XDG_CONFIG_HOME=DIR/config XDG_DATA_HOME=DIR/data \
#     uv run --project .. warden start "test" 30m --no-profile
set -euo pipefail
dir=$(realpath -m "${1:?usage: test-daemon.sh DIR [PORT]}")
port=${2:-$((20000 + RANDOM % 20000))}
repo=$(cd "$(dirname "$0")/../.." && pwd)
mkdir -p "$dir/run" "$dir/config/warden" "$dir/data"
chmod 700 "$dir/run"
cat > "$dir/config/warden/config.toml" <<TOML
dry_run = true

[llm]
backend = "replay"
fallback = ""

[browser]
port = $port
TOML
export XDG_RUNTIME_DIR="$dir/run" XDG_CONFIG_HOME="$dir/config" XDG_DATA_HOME="$dir/data"
echo "test daemon: XDG_RUNTIME_DIR=$dir/run, browser port $port" >&2
exec uv run --project "$repo" warden daemon
