# Portability

Warden senses at the process level (`/proc`, cgroups, GPU fdinfo), so sensing should work on any systemd-based Linux desktop. What changes from one desktop to the next:

- **Focus:** which window is in front. Each desktop needs its own focus adapter (`src/warden/adapters/`). Without one, Warden still senses and judges every app; it just doesn't know which one is in front.
- **Actions:** freezing needs the app in its own systemd scope (`own_scope`), which depends on how the desktop launches apps. Closing and tab redirects don't.

This table is the README's portability table (BUILD_PLAN Chunk 17).

| Desktop | Session | Sensing | Focus | Actions | How it was checked |
|---|---|---|---|---|---|
| Hyprland (Omarchy) | Wayland | ✓ | ✓ `hyprland` | ✓ dry run | Daily use; the Checkpoint C live session and its replay test |
| Sway | Wayland | ✓ | ✓ `sway` (Wayland and XWayland windows) | ✓ dry run; ~ plain login (no per-app scope freeze) | Headless Sway 1.12 nested in this desktop: `python -m warden.adapters.sway` and a dry-run session; the Checkpoint C replay and the whole suite under its environment; real-login process trees unit-tested |
| i3 | X11 | ✓ | ✓ `x11` | ✓ dry run | i3 4.25 on Xvfb on the dev machine: `python -m warden.adapters.x11` live, then a dry-run daemon session up to the freeze rung; the Checkpoint C replay test and offline `warden-eval` in the X11 environment |
| Openbox (any EWMH window manager) | X11 | ✓ | ✓ `x11` | ✓ dry run | Openbox 3.6 on Xvfb on the dev machine: `python -m warden.adapters.x11` live (with the X server killed and restarted under it), then a dry-run daemon session up to the first nudge |
| GNOME, KDE Plasma, Xfce | X11 | ✓\* | ✓\* `x11` | ✓\* | Not run (no such desktop here): they set `_NET_ACTIVE_WINDOW`, and GNOME and KDE start apps in `app-*.scope` |
| GNOME, KDE Plasma | Wayland | ✓\* | ✗ | ✓\* | Not run: no portable focus protocol on Wayland; tests check that the X11 adapter isn't picked there |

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
  - **Plain login** (a tty, greetd, ly...): Sway and everything its `exec` starts share the login session's `session-N.scope`. Warden splits that scope by process tree, as for `startx`, beside any app scopes: each window's program is its own app (`pid-N`), with `own_scope` false.
    - Freeze can't use a scope, so it sends SIGSTOP to the app's pids (thaw: SIGCONT).
    - Close works (SIGTERM, then SIGKILL only if `allow_kill`), and so do focus, tab redirects (the extension) and notifications (with a notification daemon such as mako on the session bus).
  - **Fixed in this chunk:** on a plain login, Sway's helpers were apps that could be acted on: `swaybar` (and its `status_command`, whose `sleep 1` comes and goes every second), `swaybg`, `swaynag`, `swayidle` and `swaylock`. Freezing or closing swaylock would lock the user out of their own session. They are now `groups.SESSION_HELPERS`: they and everything they run are never apps, and `is_protected` refuses them in a login session's scope. Names still buy nothing inside an app scope. Sway, Xwayland, the login shell and `login` were already left out.
  - **Fixed after Wave 6:** the process-tree split used to run only when no app scope existed at all, so on a plain login one app with a scope of its own hid every app in the session scope (terminals, mpv, a game started from a terminal) until it exited. Chromium and Electron apps move themselves into one, Flatpak apps run in one, and so does anything started with `systemd-run --user --scope`. Now a login session's scope is grouped beside the app scopes whenever it runs a compositor or window manager Warden knows by name (`groups.DESKTOPS`: Sway, i3, Openbox, Hyprland...).
    - A session scope without one is never grouped: an ssh login, another tty with a shell, or a uwsm login's leftovers (the login shell, uwsm and its `systemctl --wait`). An X server alone doesn't count either.
    - Whatever the compositor runs under is left out with it, whatever its name (`exec dbus-run-session sway`).
    - Chromium's zygotes and renderers left in the session scope go with Chromium, whose `own_scope` is false (freezing its scope would miss them), so it is frozen by SIGSTOP of its pids.
    - On uwsm (this machine) nothing changed: the four recorded snapshots group exactly as before (`tests/fixtures/groups_golden.json`), and so does the live desktop. Tests: `tests/test_groups_sessions.py`.
- **Nested run artifact:** in the live run Sway itself sat in an app scope (`w17s-sway.scope`), so the windows it started with plain `exec` were grouped with it into one app named "sway". A nested compositor is one app, like gamescope. The real-login process trees above are unit-tested instead (`tests/test_groups_sway.py`).
- **Not run here:** Sway on real hardware or a real login; real (non-dry-run) actions; notifications under Sway (a dry run sends none); the browser extension under Sway.

### X11: Openbox, i3 and any EWMH window manager
- **Focus** (`src/warden/adapters/x11.py`): `xprop -root -spy _NET_ACTIVE_WINDOW` reports each change of the focused window; after 1.5 s without a change, `xprop -id` reads that window's `_NET_WM_PID`, `_NET_WM_NAME` (else `WM_NAME`) and `WM_CLIENT_MACHINE`. It needs `xprop` (`xorg-xprop` on Arch, `x11-utils` on Debian and Ubuntu); without it, `warden doctor` shows no focus adapter and the log says why. `python -m warden.adapters.x11` prints the events live.
- **When it's picked:** `DISPLAY` is set, and either `XDG_SESSION_TYPE=x11` or there is no `WAYLAND_DISPLAY` (a `startx` session's type is `tty`). Hyprland and Sway are asked first.
- **No pid:** focus on no window (an empty i3 workspace, the bare desktop) gives no pid and no title. A window without `_NET_WM_PID` gives its title but no pid. A window whose `WM_CLIENT_MACHINE` isn't this host (`ssh -X`, a container with its own hostname) has its pid dropped, since it isn't a local pid. In all three cases no app is marked focused.
- **If the X server goes away, or no window manager has set up `_NET_ACTIVE_WINDOW` yet**, xprop is restarted with backoff. An xprop started before any window manager never sees the property appear; this was found in the live run. After 8 failed starts in a row, focus events stop and Warden carries on without them.
- **How it was checked:** Xvfb `:71` on the dev machine (Xorg 21.1, xprop 1.2.8), first under Openbox 3.6 and then under i3 4.25, with three or four xterms switched by `xdotool windowactivate` (and by i3's own `focus` and `workspace` commands). Each settled switch gave one event with the right pid. Nothing came for a burst that settled back on the same window, or for a window announced twice. An empty i3 workspace gave a pid-less event. When the focused window closed, focus moved on and was reported. With Xvfb killed under it, the adapter logged xprop's reason, retried, and picked up the new server's window. Started on a bare X server, it retried until Openbox came up. The recorded xprop output is in `tests/fixtures/x11/`.
- **The full daemon** ran in dry run with `DISPLAY=:71`, `XDG_SESSION_TYPE=x11`, no `WAYLAND_DISPLAY` or Hyprland variables, and its own runtime, config and data directories. It used the replay backend with no cassettes, so model wakes failed open, and it needed no session bus. Under both window managers, `warden doctor` showed `focus: x11` and `warden status` showed the focused app and its window title. Focus events, `focus_change` triggers and the task profile's off verdicts were all logged. Under i3 the ladder went on to log a dry-run notify at 20 s, a warn at 60 s and a freeze at 120 s, and nothing was frozen. The Checkpoint C replay test and offline `warden-eval` give the same results in the X11 environment.
- **i3** sets `_NET_ACTIVE_WINDOW` like any EWMH window manager (None on an empty workspace). Its IPC events carry no pids, so the X11 adapter is i3's adapter: Sway's adapter answers only for `SWAYSOCK`, and a test checks that i3's environment (`I3SOCK`, no `SWAYSOCK`) gets `x11`.
- **Actions without app scopes.** GNOME and KDE start each app in its own `app-*.scope`. `startx` with a plain i3 or Openbox starts nothing in a scope, so every app sits in the login session's scope, except those that make a scope of their own (Chromium, Electron, Flatpak, `systemd-run --user --scope`):
  - Warden splits that scope by process tree, beside those app scopes, so each app is still sensed and judged on its own. The X server, the window manager, an X11 compositor (picom, compton, xcompmgr) and the login shell are never apps, and are protected. Whatever runs the window manager (`dbus-run-session i3`) is left out of every app too.
  - The session counts only when its window manager is one Warden knows (`groups.DESKTOPS`: i3, Openbox, bspwm, dwm, xmonad, awesome...); an X server alone isn't enough. With an unknown window manager the session isn't sensed at all (fail open), rather than the window manager turning up as an app: add its name to `DESKTOPS`.
  - Every such app has `own_scope` false, so there is no per-app `systemctl --user freeze`. Freeze sends SIGSTOP to the app's pids instead, and thaw sends SIGCONT. In the live run, the app started with `systemd-run --user --scope` would have had its scope frozen; the one started plainly would have had its pids stopped.
  - Close (SIGTERM, then SIGKILL only if allowed) and tab redirects don't need a scope.
  - Notifications need a notification daemon on the session bus (dunst, xfce4-notifyd). Without one, `notify-send` fails, which is logged and acts on nothing.
  - The live run was inside Hyprland's cgroups, not in a real `startx` login, so the session-scope case is covered by fixture tests (`tests/test_groups.py`, `tests/test_groups_sessions.py`, `tests/test_protect.py`), not live.
- **The desktop's own helpers on X11** (`i3bar`, `i3status`, `polybar`, `dunst`, `picom`, `xfce4-panel`, `xfce4-notifyd`, `plasmashell`, `lxpanel`, `tint2`) are on the desktop-shell list with `waybar` and `mako` (`agent/profile.py` `SHELL_APPS`). In a session without app scopes they are still sensed as apps, but the agent settles each one on task by rule without asking the model, unless it looks like a game. The task profile can't allow or forbid them either.

### GNOME, KDE Plasma, Xfce on X11 (not run here)
- Their window managers (Mutter, KWin, xfwm4) are EWMH window managers and keep `_NET_ACTIVE_WINDOW` up to date, so the X11 adapter covers them. `_NET_WM_PID` is set by the apps themselves (GTK, Qt, Electron and SDL all set it), whatever the desktop.
- GNOME and KDE start apps in `app-*.scope` units, so freezing works per app, as on Hyprland. An Xfce launcher that starts apps without a scope of their own gives the no-scope case above.
- Not run: there is no GNOME, KDE or Xfce session on the dev machine, and Xvfb runs window managers, not whole desktops.

### GNOME, KDE Plasma on Wayland (not run here)
- **No focus adapter.** Wayland has no portable protocol for "which window is focused, and whose is it". GNOME would need a Shell extension, and KWin a KWin script, to report it. Without an adapter, Warden still senses and judges every app; it just doesn't know which one is in front, so there are no `focus_change` triggers.
- **The X11 adapter isn't picked there**, although both set `DISPLAY` for XWayland: `XDG_SESSION_TYPE=wayland` or `WAYLAND_DISPLAY` rules it out. Through XWayland it would see only X11 windows, and would never see a native Wayland window gain focus.
- **Sensing and actions ✓\*:** both start apps in `app-*.scope` units and run the compositor in `session.slice`, the layout Warden was built on with uwsm on Hyprland.
