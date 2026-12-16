#!/usr/bin/env bash
# Open Warden's window (gui/), making sure the daemon is up and the window is built first.
#
#   scripts/warden-ui.sh            # daemon check, install/build if needed, open the window
#   scripts/warden-ui.sh --rebuild  # force `npm run build` first
#
# Steps:
#   1. The daemon: if the `warden` user service isn't active, start it. With no unit
#      installed, run `warden daemon` in the background for as long as the window is open.
#   2. gui/node_modules missing -> `npm ci`.
#   3. gui/out missing, or any source newer than the build -> `npm run build`.
#   4. `npm start` (the window), in the foreground; Ctrl-C or closing the window ends it.
#
# The window is only a client of the daemon: dry run and every other limit stay the
# daemon's (~/.config/warden/config.toml). This script never ends a running session.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
gui="$repo/gui"
rebuild=0
for arg in "$@"; do
    case "$arg" in
        --rebuild) rebuild=1 ;;
        -h | --help) sed -n '2,15p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "warden-ui: unknown argument: $arg" >&2; exit 2 ;;
    esac
done

say() { printf '\033[1m==>\033[0m %s\n' "$*"; }
die() { printf 'warden-ui: %s\n' "$*" >&2; exit 1; }

command -v npm >/dev/null || die "npm not found: install Node.js first"
command -v warden >/dev/null || die "'warden' not on PATH: run 'uv tool install -e .' in $repo"

# 1. The daemon.
own_daemon_pid=""
cleanup() {
    if [[ -n "$own_daemon_pid" ]] && kill -0 "$own_daemon_pid" 2>/dev/null; then
        say "Stopping the daemon this script started (pid $own_daemon_pid)"
        kill -TERM "$own_daemon_pid" 2>/dev/null || true
        wait "$own_daemon_pid" 2>/dev/null || true
    fi
}
trap cleanup EXIT

if systemctl --user is-active --quiet warden 2>/dev/null; then
    say "Daemon: running (systemd user service)"
elif systemctl --user cat warden >/dev/null 2>&1; then
    say "Daemon: starting the warden user service"
    systemctl --user start warden || die "couldn't start it: journalctl --user -u warden -e"
else
    say "Daemon: no warden unit installed; running 'warden daemon' while the window is open"
    log="${XDG_RUNTIME_DIR:-/tmp}/warden-ui-daemon.log"
    warden daemon >"$log" 2>&1 &
    own_daemon_pid=$!
    say "Daemon log: $log"
fi

# Wait (up to ~10 s) for the daemon to answer on its control socket.
for _ in $(seq 1 20); do
    if warden status --json >/dev/null 2>&1; then break; fi
    sleep 0.5
done
warden status --json >/dev/null 2>&1 \
    || echo "warden-ui: the daemon isn't answering yet; the window still opens and catches up" >&2

# 2. Dependencies.
if [[ ! -d "$gui/node_modules" ]]; then
    say "Installing the window's dependencies (npm ci)"
    (cd "$gui" && npm ci)
fi

# 3. Build, when missing or stale.
built="$gui/out/main/index.js"
if [[ $rebuild -eq 0 && -f "$built" ]]; then
    newer="$(find "$gui/src" "$gui/package.json" "$gui/electron.vite.config.mts" \
        -newer "$built" -print -quit 2>/dev/null)"
    [[ -n "$newer" ]] && rebuild=1
else
    rebuild=1
fi
if [[ $rebuild -eq 1 ]]; then
    say "Building the window (npm run build)"
    (cd "$gui" && npm run build)
fi

# 4. The window.
say "Opening Warden's window"
cd "$gui"
npm start
