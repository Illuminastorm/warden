#!/usr/bin/env bash
# Save a picture of one tab of the built window, without touching the user's desktop: the
# window runs in a private Xvfb display numbered 219-239 (never a low number, never
# -displayfd: those can take over the desktop's own X socket), which is stopped after.
#
#   npm run build && scripts/screenshot.sh TAB OUT.png
#
# TAB is today, tracker, tasks, summary, status, override, explain or labels. Pass
# WARDEN_GUI_FAKE and WARDEN_GUI_STUDY through the environment for canned answers and notes. The window talks to the
# daemon at $XDG_RUNTIME_DIR/warden.sock: set XDG_RUNTIME_DIR to a test daemon's
# (scripts/test-daemon.sh), never leave it at the real one's unless the user asked.
set -euo pipefail
tab=${1:?usage: screenshot.sh TAB OUT.png}
out=$(realpath -m "${2:?usage: screenshot.sh TAB OUT.png}")
gui=$(cd "$(dirname "$0")/.." && pwd)
xpid=""
cleanup() { [ -n "$xpid" ] && kill "$xpid" 2>/dev/null && wait "$xpid" 2>/dev/null; true; }
trap cleanup EXIT
for n in $(seq 219 239); do
  [ -e "/tmp/.X$n-lock" ] || [ -e "/tmp/.X11-unix/X$n" ] && continue
  Xvfb ":$n" -screen 0 1280x900x24 -nolisten tcp >/dev/null 2>&1 &
  xpid=$!
  sleep 1
  if kill -0 "$xpid" 2>/dev/null; then display=":$n"; break; fi
  xpid=""
done
[ -n "${display:-}" ] || { echo "screenshot.sh: no free display in 219-239" >&2; exit 1; }
rm -f "$out"
env -u WAYLAND_DISPLAY -u ELECTRON_OZONE_PLATFORM_HINT DISPLAY="$display" \
  WARDEN_GUI_TAB="$tab" WARDEN_GUI_SCREENSHOT="$out" \
  timeout 90 "$gui/node_modules/.bin/electron" "$gui" --ozone-platform=x11 --disable-gpu \
  >/dev/null 2>&1 || true
[ -s "$out" ] || { echo "screenshot.sh: no picture was saved" >&2; exit 1; }
echo "$out"
