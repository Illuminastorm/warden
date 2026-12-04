# Warden in the status bar

`warden status --waybar` prints one line of JSON for a bar module: the time left, red when you're off-task, and "Warden off" when the daemon is dead. Waybar reads it with a `custom` module (`return-type: json`). omarchy-shell's `command` modules read the same JSON. The code is in `src/warden/status.py`.

## What the bar shows

| State | Text | `class` | When |
|---|---|---|---|
| off | `Warden off` | `off` | The daemon isn't running, or doesn't answer within 2 s. |
| off (stalled) | `Warden off` | `off`, `stalled` | The daemon answers, but hasn't sensed the desktop for 5 ticks (at least 15 s) during a session. It isn't watching. |
| idle | `Warden idle` | `idle` | The daemon is running, with no session. |
| on task | `32 min · physics worksheet` | `ontask` | A session is running and nothing is pulling you away. |
| off-task | `32 min · off-task: steam` | `offtask`, `active` | An app or site is off-task and Warden isn't holding it frozen. With several, the focused one is named, plus a count: `off-task: steam +1`. |
| error | `Warden error` | `error` | The daemon's answer couldn't be read, perhaps because it runs older code. Restart it. |

- **Extra classes:** `frozen` while Warden holds an app frozen, and `dryrun` while `dry_run = true`. During a session, `nomodel` while the model isn't answering, and `fallback` while the fallback model answers in its place (see below).
- **Time left** counts down in whole minutes, rounded up: `45 min` for the first minute, then `1 min` until the end. From an hour up it reads `1h30`.
- **The tooltip** has the task, the time left, when the session ends, what's off-task and what's frozen. In a dry run nothing is really frozen, so the tooltip says "Would be frozen". With `nomodel` or `fallback`, one more line says since when and why.
- **`alt`** is the state (`off`, `idle`, `ontask`, `offtask` or `error`), for Waybar's `format-icons`.
- **`percentage`** is how much of the session has gone.

**When the model isn't answering:** Claude Code may be out of usage, logged out, not installed, or timing out. Warden then fails open: an app the cheap path can't settle (by rule or by the task profile) goes unjudged, so nothing is done about it. The bar's text stays as it is, and the class and the tooltip say what's going on:

| Class | Tooltip line | When |
|---|---|---|
| `nomodel` | `Model not answering since 10:42 (Claude Code is out of usage). Warden takes no action on apps it can't judge.` | The session's last model call got no answer, from the model or its fallback. |
| `fallback` | `The fallback model (ollama) is answering since 10:44 (Claude Code is out of usage).` | Claude Code gives no answer and the fallback (`[llm] fallback`, qwen3:8b through `ollama serve`) answers instead. |

- **The reasons** are a few fixed words: "is out of usage", "is rate-limited", "is not logged in", "was not found", "couldn't be started", "timed out", "can't be reached" or "gave an error". They never quote the error, which could hold what was sent to the model.
- **Where it comes from:** the daemon watches the calls it makes anyway (judge wakes and override answers) and never calls the model to check. Each session starts with nothing to report, and one answer from the model clears it.
- **Not shown** between sessions, or while the bar says "Warden off". `warden status` has a `Model:` line for it, and `warden doctor` shows the last failure. `warden status --json` has the details under `model`: `state` (`unknown`, `ok`, `fallback` or `unavailable`), `since`, `backend`, `fallback`, `cause` (`usage`, `login`, `missing`, `timeout`, `unreachable` or `error`), `reason` and `last_failure`.

**The heartbeat:** each poll asks the daemon, so a dead or stuck daemon shows `Warden off` by the next poll. The daemon also reports when it last sensed the desktop. A session whose tick loop is stuck, or whose sensing keeps failing, shows `Warden off` too, with `stalled`.

## Waybar

Add the module to `~/.config/waybar/config.jsonc` (the `modules-right` line shows where it goes; keep your own modules in it):

```json
{
  "modules-right": ["custom/warden"],
  "custom/warden": {
    "exec": "warden status --waybar",
    "return-type": "json",
    "interval": 5,
    "tooltip": true,
    "on-click": "notify-send --app-name=Warden Warden \"$(warden status)\""
  }
}
```

- **`exec`** needs `warden` on Waybar's `PATH`. `uv tool install -e .` puts it in `~/.local/bin`; if Waybar doesn't find it, write `~/.local/bin/warden status --waybar`.
- **`interval`:** each poll starts Python and takes about 0.1 s, so 5 s is cheap. "Warden off" shows within one interval of the daemon dying.
- **Markup:** Waybar renders the text and tooltip as Pango markup, and `--waybar` escapes them for it, so a task like "R&D" shows as written. Leave Waybar's `escape` option off, or the text is escaped twice.
- **`on-click`** shows `warden status` in a notification. Any command works.

Then style it in `~/.config/waybar/style.css`:

```css
#custom-warden.idle,
#custom-warden.off {
  opacity: 0.6;
}

#custom-warden.offtask {
  color: #1e1e2e;
  background-color: #f38ba8; /* red: something is pulling you off-task */
}

#custom-warden.stalled {
  color: #f9e2af; /* the daemon answers, but isn't watching */
}

#custom-warden.nomodel {
  border-bottom: 2px solid #fab387; /* the model isn't answering: new apps go unjudged */
}

#custom-warden.fallback {
  border-bottom: 2px dashed #f9e2af; /* the fallback model answers for Claude Code */
}

#custom-warden.dryrun {
  font-style: italic;
}
```

Reload Waybar (`killall -SIGUSR2 waybar`) and run `warden status --waybar` in a terminal to see what it reads.

## omarchy-shell

Omarchy's own bar (`omarchy-shell`) runs a `command` module every `interval` seconds and reads the same JSON. It draws a module whose `class` includes `active` in the theme's red, and that's why the off-task state sets `active`. It shows text as plain text, not markup, so give it `--plain`:

```json
{
  "version": 1,
  "bar": {
    "layout": {
      "right": [
        { "id": "warden", "type": "command", "exec": "warden status --waybar --plain", "interval": 5, "tooltip": "Warden", "onClick": "notify-send --app-name=Warden Warden \"$(warden status)\"" }
      ]
    }
  }
}
```

- **Where it goes:** add the `warden` entry to a section's list in `~/.config/omarchy/shell.json`, among your other modules. That file replaces the defaults whole, so edit it rather than pasting this over it. With no file yet, copy `$OMARCHY_PATH/config/omarchy/shell.json` there first.
- **Reloading:** `omarchy-shell shell reloadConfig` picks up the change.
- **`PATH`:** the command runs in `bash -lc`, so `warden` must be on your login shell's `PATH`. Otherwise write `~/.local/bin/warden`.

## Notifications

What Warden does, as opposed to what it sees, arrives as desktop notifications (`notify-send`, from `warden.actuators`):

| Action | Urgency | Notes |
|---|---|---|
| notify | normal | A nudge, shown for 8 s. |
| ask_user | normal | Has "Yes, it's for my task" / "No" buttons, and waits up to `[actions] ask_timeout_s`. |
| warn, freeze, close | critical | Warden asks for 15 s on screen. omarchy-shell keeps critical notifications until you dismiss them. |

All of them use the app name `Warden`. To style them in mako (`~/.config/mako/config`):

```ini
[app-name=Warden]
border-color=#89b4fa

[app-name=Warden urgency=critical]
border-color=#f38ba8
```

**A dry run sends no notifications at all.** The bar still turns red and the tooltip still lists what would be frozen, so in a dry run the bar is how you see what Warden would have done.
