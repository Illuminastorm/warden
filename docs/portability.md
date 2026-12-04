# Portability

Warden senses at the process level (`/proc`, cgroups, GPU fdinfo), so sensing should work on any systemd-based Linux desktop. What changes from one desktop to the next:

- **Focus:** which window is in front. Each desktop needs its own focus adapter (`src/warden/adapters/`). Without one, Warden still senses and judges every app; it just doesn't know which one is in front.
- **Actions:** freezing needs the app in its own systemd scope (`own_scope`), which depends on how the desktop launches apps. Closing and tab redirects don't.

This table is the README's portability table (BUILD_PLAN Chunk 17).

| Desktop | Session | Sensing | Focus | Actions | How it was checked |
|---|---|---|---|---|---|
| Hyprland (Omarchy) | Wayland | ✓ | ✓ `hyprland` | ✓ dry run | Daily use; the Checkpoint C live session and its replay test |
| Sway | Wayland | | | | _Chunk 17, Sway agent_ |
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

### X11: Openbox, i3 and any EWMH window manager
- **Focus** (`src/warden/adapters/x11.py`): `xprop -root -spy _NET_ACTIVE_WINDOW` reports each change of the focused window; after 1.5 s without a change, `xprop -id` reads that window's `_NET_WM_PID`, `_NET_WM_NAME` (else `WM_NAME`) and `WM_CLIENT_MACHINE`. It needs `xprop` (`xorg-xprop` on Arch, `x11-utils` on Debian and Ubuntu); without it, `warden doctor` shows no focus adapter and the log says why. `python -m warden.adapters.x11` prints the events live.
- **When it's picked:** `DISPLAY` is set, and either `XDG_SESSION_TYPE=x11` or there is no `WAYLAND_DISPLAY` (a `startx` session's type is `tty`). Hyprland and Sway are asked first.
- **No pid:** focus on no window (an empty i3 workspace, the bare desktop) gives no pid and no title. A window without `_NET_WM_PID` gives its title but no pid. A window whose `WM_CLIENT_MACHINE` isn't this host (`ssh -X`, a container with its own hostname) has its pid dropped, since it isn't a local pid. In all three cases no app is marked focused.
- **If the X server goes away, or no window manager has set up `_NET_ACTIVE_WINDOW` yet**, xprop is restarted with backoff. An xprop started before any window manager never sees the property appear; this was found in the live run. After 8 failed starts in a row, focus events stop and Warden carries on without them.
- **How it was checked:** Xvfb `:71` on the dev machine (Xorg 21.1, xprop 1.2.8), first under Openbox 3.6 and then under i3 4.25, with three or four xterms switched by `xdotool windowactivate` (and by i3's own `focus` and `workspace` commands). Each settled switch gave one event with the right pid. Nothing came for a burst that settled back on the same window, or for a window announced twice. An empty i3 workspace gave a pid-less event. When the focused window closed, focus moved on and was reported. With Xvfb killed under it, the adapter logged xprop's reason, retried, and picked up the new server's window. Started on a bare X server, it retried until Openbox came up. The recorded xprop output is in `tests/fixtures/x11/`.
- **The full daemon** ran in dry run with `DISPLAY=:71`, `XDG_SESSION_TYPE=x11`, no `WAYLAND_DISPLAY` or Hyprland variables, and its own runtime, config and data directories. It used the replay backend with no cassettes, so model wakes failed open, and it needed no session bus. Under both window managers, `warden doctor` showed `focus: x11` and `warden status` showed the focused app and its window title. Focus events, `focus_change` triggers and the task profile's off verdicts were all logged. Under i3 the ladder went on to log a dry-run notify at 20 s, a warn at 60 s and a freeze at 120 s, and nothing was frozen. The Checkpoint C replay test and offline `warden-eval` give the same results in the X11 environment.
- **i3** sets `_NET_ACTIVE_WINDOW` like any EWMH window manager (None on an empty workspace). Its IPC events carry no pids, so the X11 adapter is i3's adapter: Sway's adapter answers only for `SWAYSOCK`, and a test checks that i3's environment (`I3SOCK`, no `SWAYSOCK`) gets `x11`.
- **Actions without app scopes.** GNOME and KDE start each app in its own `app-*.scope`. `startx` with a plain i3 or Openbox starts nothing in a scope, so every app sits in the login session's scope:
  - Warden splits that scope by process tree, so each app is still sensed and judged on its own. The X server, the window manager, an X11 compositor (picom, compton, xcompmgr) and the login shell are never apps, and are protected.
  - Every such app has `own_scope` false, so there is no per-app `systemctl --user freeze`. Freeze sends SIGSTOP to the app's pids instead, and thaw sends SIGCONT. In the live run, the app started with `systemd-run --user --scope` would have had its scope frozen; the one started plainly would have had its pids stopped.
  - Close (SIGTERM, then SIGKILL only if allowed) and tab redirects don't need a scope.
  - Notifications need a notification daemon on the session bus (dunst, xfce4-notifyd). Without one, `notify-send` fails, which is logged and acts on nothing.
  - The live run was inside Hyprland's cgroups, not in a real `startx` login, so the session-scope case is covered by fixture tests (`tests/test_groups.py`, `tests/test_protect.py`), not live.
- **Not yet handled on X11:** the desktop's own helpers (`i3bar`, `i3status`, `polybar`, `dunst`) aren't on the desktop-shell list the way `waybar` and `mako` are (`agent/profile.py` `SHELL_APPS`). In a session without app scopes they are sensed as apps and go to the model, which treats them as general tools (on or unsure).

### GNOME, KDE Plasma, Xfce on X11 (not run here)
- Their window managers (Mutter, KWin, xfwm4) are EWMH window managers and keep `_NET_ACTIVE_WINDOW` up to date, so the X11 adapter covers them. `_NET_WM_PID` is set by the apps themselves (GTK, Qt, Electron and SDL all set it), whatever the desktop.
- GNOME and KDE start apps in `app-*.scope` units, so freezing works per app, as on Hyprland. An Xfce launcher that starts apps without a scope of their own gives the no-scope case above.
- Not run: there is no GNOME, KDE or Xfce session on the dev machine, and Xvfb runs window managers, not whole desktops.

### GNOME, KDE Plasma on Wayland (not run here)
- **No focus adapter.** Wayland has no portable protocol for "which window is focused, and whose is it". GNOME would need a Shell extension, and KWin a KWin script, to report it. Without an adapter, Warden still senses and judges every app; it just doesn't know which one is in front, so there are no `focus_change` triggers.
- **The X11 adapter isn't picked there**, although both set `DISPLAY` for XWayland: `XDG_SESSION_TYPE=wayland` or `WAYLAND_DISPLAY` rules it out. Through XWayland it would see only X11 windows, and would never see a native Wayland window gain focus.
- **Sensing and actions ✓\*:** both start apps in `app-*.scope` units and run the compositor in `session.slice`, the layout Warden was built on with uwsm on Hyprland.
