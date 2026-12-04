# Portability

Warden senses at the process level (`/proc`, cgroups, GPU fdinfo), so sensing should work on any systemd-based Linux desktop. What changes from one desktop to the next:

- **Focus:** which window is in front. Each desktop needs its own focus adapter (`src/warden/adapters/`). Without one, Warden still senses and judges every app; it just doesn't know which one is in front.
- **Actions:** freezing needs the app in its own systemd scope (`own_scope`), which depends on how the desktop launches apps. Closing and tab redirects don't.

This table is the README's portability table (BUILD_PLAN Chunk 17).

| Desktop | Session | Sensing | Focus | Actions | How it was checked |
|---|---|---|---|---|---|
| Hyprland (Omarchy) | Wayland | ✓ | ✓ `hyprland` | ✓ dry run | Daily use; the Checkpoint C live session and its replay test |
| Sway | Wayland | ✓ with uwsm; ~ plain login | ✓ `sway` (Wayland and XWayland windows) | ✓ dry run; ~ plain login (no per-app scope freeze) | Headless Sway 1.12 nested in this desktop: `python -m warden.adapters.sway` and a dry-run session; the Checkpoint C replay and the whole suite under its environment; real-login process trees unit-tested |
| i3 | X11 | | | | _Chunk 17, Sway agent_ |
| Openbox (any EWMH window manager) | X11 | | | | _Chunk 17, X11 agent_ |
| GNOME, KDE Plasma, Xfce | X11 | | | | _Chunk 17, X11 agent_ |
| GNOME, KDE Plasma | Wayland | | | | _Chunk 17, X11 agent_ |

Legend: ✓ works and was run; ✓\* expected to work but not run here (the reason is in the notes); ✗ doesn't work; ~ partly (see the notes).

## Notes per desktop

### Hyprland
- Focus comes from Hyprland's event socket (`activewindowv2`) plus `hyprctl -j activewindow`, debounced 1.5 s.
- Omarchy launches apps through uwsm into `app-*.scope` units, so most apps can be frozen on their own.
- Freeze and close have only acted on dummy scopes in tests; real sessions have run in dry run.

### Sway
- **Focus** (`adapters/sway.py`) speaks Sway's IPC protocol over `$SWAYSOCK` directly (no `swaymsg`, no new dependency). It subscribes to window and workspace events, because moving to an empty workspace sends no window event. A window `focus`, `close` or `move`, or a workspace `focus`, counts as a switch. 1.5 s after the last switch, a `GET_TREE` gives the focused window's `pid` and title, as on Hyprland. A title change of the same window is not a new event.
- **Detection** needs `SWAYSOCK` to name a socket that answers `GET_VERSION` as Sway (`"variant": "sway"`). i3 answers with no variant at all (seen: i3 4.25.1), and its tree has no pids, so i3 is left to the X11 adapter, even with `I3SOCK` set. Hyprland is asked first, so a Sway nested in Hyprland doesn't take over.
- **What was run (2026-12-04):** a headless Sway 1.12 (`WLR_BACKENDS=headless`, pixman renderer) nested in the Hyprland desktop, with foot windows, an xterm under XWayland, mpv and zathura.
  - `python -m warden.adapters.sway` printed one event per settled switch, with the right pids. A burst of four switches gave one event; switching away and back within 1.5 s gave none; an empty workspace gave `pid=-`; a window that renamed itself six times gave one event.
  - XWayland windows carry the X client's own pid (the xterm's), so they need no special case.
  - A dry-run session with the `replay` backend (no model calls, so judge wakes failed open) and a hand-written profile forbidding mpv and zathura:
    - 9 focus events and the matching `focus_change` triggers, a `new_app` for mpv, and "off" verdicts from the profile for both apps;
    - dry-run notify (after the 20 s grace), warn and freeze for each;
    - mpv ran in its own scope (`systemd-run --user --scope`, `own_scope` true): "would freeze scope w17s-mpv.scope";
    - zathura, started from a terminal's shell (`own_scope` false): "would freeze pids [19472] (SIGSTOP)".
  - In dry run the daemon needed no session bus.
  - The Checkpoint C replay test and the whole suite pass with Sway's environment set and Hyprland's removed. Two Hyprland detection tests read the developer's `SWAYSOCK` and now remove it.
- **The service has to see `SWAYSOCK`.** Warden runs as a systemd user service, and Sway doesn't put its environment in the user manager by itself.
  - Arch's `/etc/sway/config.d/50-systemd-user.conf` imports `DISPLAY`, `SWAYSOCK` and `WAYLAND_DISPLAY`. Elsewhere, add `exec systemctl --user import-environment SWAYSOCK WAYLAND_DISPLAY DISPLAY` to the Sway config.
  - The unit is `WantedBy=graphical-session.target`, which a plain Sway session never starts. Start Warden after the import, for example `exec "systemctl --user import-environment SWAYSOCK WAYLAND_DISPLAY DISPLAY && systemctl --user start warden"`, or run Sway under uwsm.
  - A service's environment never changes after it starts, so after restarting Sway (a new socket), restart Warden too. Until then the adapter retries for about a minute and a half, gives up, and Warden runs without focus (fail open).
- **Actions depend on how Sway starts apps.**
  - **uwsm** (`uwsm start sway`, apps through `uwsm app --` or app2unit): each app has an `app-*.scope`, so it is sensed, `own_scope` is true and it can be frozen on its own, as on Omarchy. Sway and its helpers run in `wayland-wm@sway.desktop.service` in `session.slice`: never sensed, always protected. A plain `exec foot` in the Sway config lands in that same unit, so Warden doesn't see that app at all.
  - **Plain login** (a tty, greetd, ly...): Sway and everything its `exec` starts share the login session's `session-N.scope`. Warden falls back to the process tree, as for `startx`: each window's program is its own app (`pid-N`), with `own_scope` false.
    - Freeze can't use a scope, so it sends SIGSTOP to the app's pids (thaw: SIGCONT).
    - Close works (SIGTERM, then SIGKILL only if `allow_kill`), and so do focus, tab redirects (the extension) and notifications (with a notification daemon such as mako on the session bus).
  - **Fixed in this chunk:** on a plain login, Sway's helpers were apps that could be acted on: `swaybar` (and its `status_command`, whose `sleep 1` comes and goes every second), `swaybg`, `swaynag`, `swayidle` and `swaylock`. Freezing or closing swaylock would lock the user out of their own session. They are now `groups.SESSION_HELPERS`: they and everything they run are never apps, and `is_protected` refuses them in a login session's scope. Names still buy nothing inside an app scope. Sway, Xwayland, the login shell and `login` were already left out.
  - **Known gap, not fixed:** the process-tree fallback is used only when no app scope exists at all. On a plain login, one app with a scope of its own hides every app in the session scope (terminals, mpv, a game started from a terminal) until it exits. Chromium and Electron apps move themselves into one, Flatpak apps run in one, and so does anything started with `systemd-run --user --scope`. The same holds for i3 or another window manager under `startx`. A strict xfail test in `tests/test_groups_sway.py` records it. A possible fix: group a login session's processes alongside app scopes when that session runs a compositor or window manager, so that a uwsm login's leftover `systemctl` and ssh sessions stay out. Until then, use uwsm or app2unit.
- **Nested run artifact:** in the live run Sway itself sat in an app scope (`w17s-sway.scope`), so the windows it started with plain `exec` were grouped with it into one app named "sway". A nested compositor is one app, like gamescope. The real-login process trees above are unit-tested instead (`tests/test_groups_sway.py`).
- **Not run here:** Sway on real hardware or a real login; real (non-dry-run) actions; notifications under Sway (a dry run sends none); the browser extension under Sway.
