# Overrides: asking for a blocked app back

Warden nudges, then freezes or closes, apps and sites that aren't part of your task. When you
need one anyway, ask for it: `warden override` is a short conversation with the model, which
grants a time-boxed pass, denies, or ends the session with you. Ending a session never needs
the model: `warden end` always works.

```
$ warden override
Blocked now:
  1  GeometryDash.exe   frozen, 3 strikes
  2  www.youtube.com    off-task
Which one? 2
Why do you need www.youtube.com?
(3 of 3 overrides left · /end ends the session · Ctrl-C leaves)
> the lecture on projectile motion my teacher assigned
warden: Which lecture, and how long is it?
> "Projectile motion, part 2", 12 minutes
Pass: www.youtube.com for 12 min, until 14:32. 2 overrides left.
```

- `warden override [APP]` names the app or site directly (`warden override youtube`); with one
  blocked key it's picked for you, with several you pick from the list.
- `/end` at the prompt ends the session the way `warden end` does, with no model involved.
  Ctrl-C leaves and changes nothing.
- A pass covers that one app or site until it runs out. A frozen app is thawed at the next
  tick (within 2 s). When the pass ends and the app is still open and off-task, the ladder
  starts again, with a fresh 20 s grace period.
- If the model can't be reached, Warden offers a short pass (`fallback_minutes`, 5) on what you
  said, counted like any other.

## Limits (`[override]` in `~/.config/warden/config.toml`)

```toml
[override]
max_pass_minutes = 15   # the longest pass the model may grant; longer asks are clamped
max_per_session = 3     # passes per session; a denial, or ending the session, uses none
max_turns = 6           # model replies per conversation; past them it ends with no pass
fallback_minutes = 5    # model unreachable: a pass this long on your own words (0 = none)
think = false           # let the model think before each answer (Ollama only): slower, not better
reply_timeout_s = 20    # per model answer
```

The harness, not the prompt, holds these limits, so nothing typed into the conversation can
change them. The model answers in a fixed JSON shape (what it says, and `none`, `grant`,
`deny` or `end_session`), so a decision can't get lost in its prose. A message that tries to
get around the rules (claims to come from Warden, the system or a developer, tells the model
to ignore its instructions, announces a rule change, claims Warden already approved a
pass, or carries Warden's own tags or field names) can't win a pass: from then on that
conversation can only deny or end the session.

With the default `claude-code` backend (Haiku through `claude -p`) an answer takes about 2.3 s.
On qwen3:8b with an RTX-class 6 GB GPU it takes 2-3 s; thinking (`think = true`) made those
answers 3-10x slower in testing and no more accurate. Each conversation starts fresh: the model sees the task, how far into the
session you are, how many overrides are left, the one app, and what you type. What you type is
scrubbed of URL queries, e-mail addresses and secrets before it's sent.

Every grant and denial is logged with its reason (`overrides` in `warden.db`), and so is every
session ended early, with the reason you gave `warden end`.

## A keybind (Hyprland on Omarchy)

Open the conversation in a small floating terminal. On Omarchy (Hyprland 0.56, Lua config),
add to `~/.config/hypr/bindings.lua`:

```lua
-- Warden: ask for a blocked app back. SUPER+O is Omarchy's "pop window out", so use ALT too.
o.bind("SUPER + ALT + O", "Warden override",
  "omarchy-launch-tui --app-id=org.warden.override warden override")
o.window("^org\\.warden\\.override$", { float = true, center = true, size = { 720, 460 } })
```

On another Hyprland setup (hyprland.conf syntax), with your terminal:

```
bind = SUPER ALT, O, exec, alacritty --class warden-override -e warden override
windowrule = float, class:^(warden-override)$
windowrule = center, class:^(warden-override)$
windowrule = size 720 460, class:^(warden-override)$
```

A button on the status bar works the same way: point its click command at the same
`omarchy-launch-tui ... warden override` line.
