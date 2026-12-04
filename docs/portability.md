# Portability

Warden senses at the process level (`/proc`, cgroups, GPU fdinfo), so sensing should work on any systemd-based Linux desktop. What changes from one desktop to the next:

- **Focus:** which window is in front. Each desktop needs its own focus adapter (`src/warden/adapters/`). Without one, Warden still senses and judges every app; it just doesn't know which one is in front.
- **Actions:** freezing needs the app in its own systemd scope (`own_scope`), which depends on how the desktop launches apps. Closing and tab redirects don't.

This table is the README's portability table (BUILD_PLAN Chunk 17).

| Desktop | Session | Sensing | Focus | Actions | How it was checked |
|---|---|---|---|---|---|
| Hyprland (Omarchy) | Wayland | ✓ | ✓ `hyprland` | ✓ dry run | Daily use; the Checkpoint C live session and its replay test |
| Sway | Wayland | | | | _Chunk 17, Sway agent_ |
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
