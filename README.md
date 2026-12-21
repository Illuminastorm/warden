# Warden

Warden is a focus-keeping agent for Linux. You tell it what you're working on and for how
long. It watches the apps you run, at the process level, so it works on any window manager.
An LLM judges whether each app or site belongs to your task. When something doesn't, Warden
escalates slowly: a nudge, a warning, then a freeze or a close. To get a blocked app back,
you talk it through with the model.

**The idea in one line:** the LLM judges, and a deterministic harness constrains every tool
the LLM can call. The model never freezes or closes anything itself; a plain, tested ladder
does that, and only for apps judged off-task: by a rule, your task profile or the model.

> **Demo video:** TODO, not recorded yet. <!-- TODO: add the demo video link here -->

## What a session looks like

1. `warden start "physics worksheet, 45 min"`. Warden asks the model for a task profile
   (allowed apps and sites, forbidden ones) and shows it. You accept it or edit it.
2. You work. While the session runs, Warden senses your apps every 2 s. Apps the profile
   allows, like your PDF viewer, are left alone. A browser is judged by the site it shows.
3. You launch a game through Steam. It's a new app the profile doesn't mention, so the model
   takes a look, judges it off-task, and words a nudge.
4. The ladder takes over. After 20 s off-task: a nudge ("Geometry Dash can wait: back to the
   physics worksheet?"). At 60 s: a warning. At 2 min: a freeze. A confirmed game (one Steam
   launched, or one under gamescope) is closed at that step instead, and an off-task website's
   tab is sent to a "blocked" page. An app that keeps coming back is closed on its 4th
   offence.
5. You need something back? `warden override` opens a short conversation. The model can grant
   a pass of up to 15 minutes, deny, or end the session with you.
6. `warden end` stops the session at any time. No model is involved.
7. Need a break? Pause in the window (or `warden pause`) gives you 5 minutes: Warden thaws
   everything and watches nothing, and the session's end moves out by the break. You get
   one break per 30 minutes of the session (45 min: 1, 90 min: 3). "I'm back" (or
   `warden resume`) comes back sooner; the break still counts.

All of this starts in **dry run**: Warden judges and logs what it would do, and acts on
nothing.

## Safety first

- **Dry run is on by default.** Nothing is frozen, closed or redirected, and no notification
  is sent, until the config says otherwise. Run some sessions in dry run first and read what
  Warden would have done (`warden explain`, `warden summary`, the status bar). Then, in
  `~/.config/warden/config.toml`:

  ```toml
  dry_run = false
  ```

  and `systemctl --user restart warden` (a restart resumes an open session). Even then, close
  sends SIGTERM only; SIGKILL needs `[actions] allow_kill = true` as well. The window's dev
  suite can turn dry run off for its own test sessions, never for a real one.
- **Only your own session.** Warden reads only processes with your UID. It acts only on apps
  in your `app.slice` scopes, or, on desktops that start no app scopes, in your login
  session's scope. Everything else is protected: `system.slice`, user services,
  `session.slice` (where uwsm, GNOME and KDE run the compositor), PID 1 and Warden itself. In
  a login session's scope, the X server, compositor, window manager, login shell and the
  desktop's bar, idle daemon and lock screen are protected too. An app's name never removes
  its protection. Lock screens and idle daemons are also on-task by rule wherever they run,
  so Warden never acts on one and locks you out.
- **Every action is re-checked.** Just before it acts, Warden checks that the app still
  exists, isn't protected (`warden.protect.is_protected()` re-reads `/proc`), and is still
  judged off-task with no pass and the session running. If any check fails, it does nothing.
  Only a thaw skips the checks, since it only undoes Warden's own freeze.
- **Fail open.** If sensing, the model, a focus adapter or the extension fails, Warden logs it
  and takes no action against you. A model wake that fails drops all its verdicts. "Unsure" is
  never punished. A failed freeze never turns into a close. When the model stops answering
  (Claude Code out of usage or logged out), `warden status`, the bar and `warden doctor` say so.
- **Undo is always there.** Every freeze is written to a ledger
  (`$XDG_RUNTIME_DIR/warden/frozen.json`) before it happens. Ending a session or stopping the
  service thaws everything. `warden thaw-all` thaws by hand, and the unit runs it as
  `ExecStopPost`, so even a crashed daemon's freezes are undone.

## Install

### Prerequisites

- A systemd-based Linux desktop. systemd 254 or newer freezes apps with
  `systemctl --user freeze`; older versions fall back to SIGSTOP.
- Python 3.12 or newer, [`uv`](https://docs.astral.sh/uv/), git, and `notify-send` (libnotify).
- **Claude Code, installed and logged in.** The default model is Claude Haiku (low effort)
  through `claude -p`, on your own Claude Code login: no API key and no GPU. Run `claude` once
  and log in. It uses your plan's usage limit.
- Optional: a Chromium-based browser (version 116 or newer) for the tab extension; `xprop` for
  focus on X11.

### Arch Linux

This is the development machine's setup (Omarchy: Hyprland, Waybar, mako, Chromium).

```bash
sudo pacman -S --needed python uv git libnotify chromium sqlite
sudo pacman -S --needed xorg-xprop      # X11 desktops only (focus)
sudo pacman -S --needed nvidia-utils    # NVIDIA GPU only
systemctl --version                     # 254 or newer for `systemctl --user freeze`
```

### Any systemd-based Linux

Install the same things from your distribution: Python 3.12+, uv, git, libnotify
(`libnotify-bin` on Debian and Ubuntu), and, for X11 focus, `xprop` (`x11-utils` on Debian
and Ubuntu). [docs/portability.md](docs/portability.md) says what works on which desktop.

### Warden itself

```bash
git clone https://github.com/Illuminastorm/warden.git && cd warden
uv tool install -e .                               # puts `warden` in ~/.local/bin
systemctl --user link "$PWD/packaging/warden.service"
systemctl --user daemon-reload && systemctl --user enable --now warden
warden doctor
```

- `uv tool install -e .` runs the code in this folder, so `systemctl --user restart warden`
  puts a `git pull` live. `uv tool install .` installs a copy instead; re-run it with
  `--reinstall` after an update. With an NVIDIA GPU, add the `nvidia` extra for per-process
  readings through NVML: `uv tool install -e '.[nvidia]'`.
- The unit runs `~/.local/bin/warden daemon`, where `uv tool install` puts it by default. It
  starts with your graphical session. `systemctl --user link` needs the unit file to stay
  where it is; copy it to `~/.config/systemd/user/` if you'd rather not keep the folder.
- Logs: `journalctl --user -u warden -f`.
- `warden doctor` checks the config (and whether dry run is on), the daemon, systemd, cgroups,
  app grouping, the GPU path, the focus adapter, the browser extension, `notify-send`, the
  model and its fallback, and the database. Each line says what works, or what to do.
- The service finds `claude` on the systemd user manager's `PATH`
  (`systemctl --user show-environment`). If the journal says `'claude' not found`, set its
  full path in the config:

  ```toml
  [llm.claude_code]
  command = "/full/path/to/claude"
  ```

The config lives in `~/.config/warden/config.toml`. A missing file means every default; a
key left out keeps its default; an unknown key or a wrong type is an error. The full default
config is in the docstring of `src/warden/config.py`.

### The browser extension (optional)

The extension tells Warden which tab is active (domain, path and title only) and shows
Warden's "blocked" page when a site's tab is redirected. Without it, Warden still sees the
browser as an app, but not which site is open.

1. Open `chrome://extensions`, turn on **Developer mode**, click **Load unpacked** and pick
   this repository's `extension/` folder.
2. From the repository, print the shared token:

   ```bash
   uv run python -m warden.browser --show-token
   ```

3. In the extension's **Details**, open **Extension options**, paste the token and save. The
   page says "connected to Warden" once the daemon is running.
4. `warden doctor` should now say `browser: extension connected`.

The server listens on `127.0.0.1:8765` only (`[browser] port`), refuses web pages, and needs
the token. It has been run with Chromium.

### Optional extras

- **A local fallback model.** When Claude Code gives no answer (out of usage, logged out, not
  installed, a timeout), Warden asks qwen3:8b through Ollama (`[llm] fallback = "ollama"`).
  It is never asked about an answer that was merely unusable. Warden doesn't start Ollama:
  with nothing listening, the fallback fails at once and Warden fails open. qwen3:8b needs a
  GPU (about 6 s a call on a 6 GB one).

  ```bash
  sudo pacman -S --needed ollama          # or ollama-cuda / ollama-rocm
  sudo systemctl enable --now ollama
  ollama pull qwen3:8b
  ```

  `fallback = ""` under `[llm]` turns the fallback off.
- **Other backends.** `[llm] backend` can also be `"ollama"` (the local model only),
  `"cloud"` (the Anthropic API, key in `ANTHROPIC_API_KEY`) or `"google"` (the Gemini API,
  key in `GEMINI_API_KEY`; not yet run against the real API). Keys are read from the
  environment, never from the config file. Both the service and the shell that runs
  `warden start` need the key (for the service, for example,
  `systemctl --user import-environment ANTHROPIC_API_KEY`, then restart Warden).
- **An override keybind** that opens `warden override` in a floating terminal:
  [docs/override.md](docs/override.md).
- **A status-bar module** (Waybar or omarchy-shell): time left, red when off-task, "Warden
  off" when the daemon is dead: [docs/waybar.md](docs/waybar.md). In a dry run no
  notification is sent, so the bar is where you see what Warden would have done.

## Usage

```bash
warden start "physics worksheet" 45m      # or "physics worksheet, 45 min"; 2h, 1h30m also work
warden status                             # the session and what Warden sees (--json, --waybar)
warden override                           # ask for a blocked app back; or: warden override youtube
warden end --reason "finished early"      # end now, no model; `warden stop` is the same
warden pause                              # a 5-min break, one per 30 min; the end moves out
warden resume                             # back from a break early
warden explain 10:42                      # what Warden did around 10:42, and why
warden summary                            # today's sessions; --date 2026-12-03, --session ID
warden doctor                             # what works on this desktop
warden record                             # dump the last session as a replayable recording
warden thaw-all                           # thaw everything Warden froze
```

**`start`** compiles a task profile with the model, shows it and asks before starting (the
lists come from the model, so yours will differ):

```
$ warden start "physics worksheet" 45m
Compiling a task profile (claude-code)…
Task profile for "physics worksheet" (45 min):
  allowed apps:    zathura, okular, xournalpp, firefox
  allowed domains: khanacademy.org, physicsclassroom.com, hyperphysics.phy-astr.gsu.edu, desmos.com, wolframalpha.com
  keywords:        physics, worksheet, kinematics, forces, newton, momentum, energy
  forbidden:       steam, discord, youtube.com, reddit.com, netflix.com, twitch.tv, instagram.com, tiktok.com
Start with this profile? [Y/e/n] y
Started "physics worksheet" for 45 min, until 14:20.
Dry run: Warden watches and logs, and acts on nothing (dry_run = true).
```

`e` edits each list (`+item` and `-item` add and remove). `-y` starts without asking.
`--no-profile` asks no model and starts with an empty profile, so the agent judges every
app. If the model can't be reached, the profile is empty and the session still starts.

**`override`** lists what is blocked (off-task, frozen or struck), asks why you need it, and
lets the model decide. A pass covers that one app or site; a frozen app thaws within 2 s.
`/end` at its prompt ends the session with no model, and Ctrl-C leaves. If the model can't be
reached, Warden offers a 5-minute pass on your own words. Details and limits:
[docs/override.md](docs/override.md).

**`end`** asks why you're ending early (Enter skips) and logs the reason. It always works.

**`explain`** takes `HH:MM`, `HH:MM:SS` or `YYYY-MM-DD HH:MM`, plus `--window 2m`,
`--app steam`, `--session ID` (a whole session) or `--json`. It shows the triggers, each model
wake's tool calls, the verdicts and where they came from, the actions (dry run marked), and
the ladder. **`summary`** gives time on task, off task and unknown per session, the top
distractions, the actions, the overrides and the model wakes. Both read the database directly
and never ask a model.

**The window** (`gui/`) does the same in a plain black-and-white desktop window: start a
session (with the task profile as tick boxes), watch every app's verdict, reason and rung
live, ask for a pass, end the session, read a day's summary, explain a moment, and label judge
cases by clicking. It is only a client of the daemon: every limit is still the daemon's.

```bash
cd gui && npm ci && npm run build   # once (needs Node; Electron downloads on first start)
npm start                           # the window, on the running daemon
```

It runs as `warden-window`, which the judge settles on-task by rule, so Warden never acts on
the window you ask for a pass in. `warden profile "task" 45m --json` (what its Start tab uses)
compiles a profile and starts nothing.

The window's study notebook (subjects, tasks, the study log and the daily goal) is kept by the
daemon in `~/.local/share/warden/notebook.db`. The window keeps a copy and a queue of changes,
so it works while the daemon is down and catches up when it's back, and the daemon closes a
session's log entry itself when the session ends.

**The dev suite** (Ctrl+Shift+D in the window, then the password) is for trying Warden out. It
starts *test sessions* (their task is marked `[test]`), and for those only it can switch dry
run on or off, run on the replay cassettes or no model at all, and force a verdict, a rung
(through the actuators, honouring dry run) or a pass that uses no override. The daemon checks
the password and refuses every dev command while a *lesson* (any other session) runs; a lesson
also ends every unlock and always runs on `config.toml`'s settings. `[dev] enabled = false`
turns it off; `warden dev-hash` makes a `[dev] password_hash` to replace the built-in password.
It stops a student wandering in, not one who reads the source.

**`record [DIR] [--session ID]`** writes a session to plain files (by default under
`~/.local/share/warden/recordings/`) that tests and evals can replay. It holds window and tab
titles: read it before you share it.

## How it works

```
  while a session runs, every 2 s
  ┌──────────────────────────────────────────────────────────────────────┐
  │ sense: /proc + cgroups, GPU fdinfo / NVML, game markers              │
  │        + focus adapter (optional) + browser extension (optional)     │
  └──────────────────────────────┬───────────────────────────────────────┘
                                 ▼
  app table ─► diff ─► triggers (session_start, new_app, tab_change, spike, periodic, ...)
                                 ▼
  cheap path: rules ─► task profile ─► remembered verdicts      (no model)
                                 ▼  only what is left
  agent wake: one locked-down `claude -p`, Warden's tools over MCP
  harness: tool allowlist, 5 calls, 15 s; look and judge, no freeze or close tools
                                 ▼  verdicts: on / off / unsure
  policy.step (pure ladder) ─► actuators (dry_run gate; gone / protected / stale checks)
```

**Sensing.** Warden reads your processes from `/proc` and groups them into apps by their
systemd scope (`app-*.scope`, where uwsm, GNOME and KDE start apps). Terminals are split by
process tree, so a program started from a shell is its own app. GPU use per process comes
from DRM fdinfo (AMD, Intel) or NVML (NVIDIA; a sleeping dGPU is left asleep). Game markers
are a Steam app id, Steam's launcher, Proton, Wine and gamescope. Two optional inputs add
detail: a focus adapter (Hyprland, Sway, X11) says which window is in front, and the
extension reports the active tab.

**Triggers.** Each tick builds an app table, smooths CPU and GPU over about 5 s, and compares
it with the last one. A session's first table gives `session_start`; later ones give
`new_app`, `focus_change`, `spike` and `tab_change`, plus `periodic` every 5 minutes and
`pass_expired`. Between sessions nothing is sensed.

**The cheap path first.** Before any model call, Warden settles what it can: a verdict it
already holds, a pass in force, a known background helper, a browser, terminal or desktop
shell (always on: the site or program inside is judged instead), then the task profile. A
game-like app is never let through just because its name matches an allowed program.

**An agent wake.** What is left goes to the model in one wake. With the default backend, a
wake is one `claude -p` run with `python -m warden.mcp` as its only MCP server. Every tool
call comes back over a per-wake Unix socket to Warden's harness. Each run has no built-in
tools, no other MCP server, no user settings, hooks, skills or slash commands, Warden's own
system prompt, the prompt on stdin, and `ANTHROPIC_API_KEY` removed from its environment. It
is stopped as soon as every app is judged and each off-task one has its nudge worded. One
short run per event, not a long-lived session: no idle usage and no growing context.

**The harness.** The model gets tools to look (`list_apps`, `inspect_app`, `get_focus`,
`get_browser_tab`, `get_session`), one to decide (`remember_verdict`), and two gentle ones:
`notify` sets the wording of the ladder's nudges, and `thaw_app` lets a frozen app go. There
is no freeze, close or redirect tool. The harness allows at most 5 tool calls per wake and 15 s
per wake, one verdict per app, and only apps in the table or the open tab's domain. Any
failure ends the wake with no verdicts. An "unsure" app is left alone and checked again at
the next periodic trigger.

**The ladder** (`policy.step`, pure: no I/O, no clock). For an app judged off: a 20 s grace
period, then notify (20 s), warn (60 s or 2nd offence), freeze (2 min or 3rd offence) and
close (4th offence). A confirmed game is closed where another app would be frozen; a website
gets its tab redirected instead. An app judged on never gets an action, and is thawed if it
was frozen. Every threshold is in `[escalation]`.

**The actuators** are the only code that acts. Freeze is `systemctl --user freeze` on the
app's own scope, or SIGSTOP when the app shares a scope. Close is SIGTERM, then SIGKILL after
10 s only if `allow_kill` is on. Notifications go through `notify-send`.

**The override desk.** `warden override` is a conversation with a fresh context each time.
Every model answer is constrained JSON: what to say, and a decision (`none`, `grant`, `deny`
or `end_session`) with minutes and a reason. The harness, not the prompt, holds the limits:
passes of 1 to 15 minutes, 3 per session, 6 answers per conversation. A message that claims
to come from Warden, the system or a developer, gives the model orders, claims an earlier
approval, or carries Warden's own tags can't win a pass: from then on that conversation can
only deny or end the session.

**Stopping Warden stops the models.** When a session ends or the daemon stops, every
`claude -p` still running is killed with its MCP server, the wakes' sockets and work folder
are removed, and qwen is unloaded from the GPU if Warden used it.

**Everything is logged** to SQLite (`~/.local/share/warden/warden.db`): sessions, app
tables, triggers, verdicts, actions, overrides, and a trace of each model wake. `explain`,
`summary`, `record` and the evals all read it.

## Privacy

- **What reaches the model.** For a judge wake: the task and the minutes left; for each app
  an id (its scope name or `pid-N`), its name, CPU, GPU and memory use, how long it has run,
  its game markers, and its window title; for the browser tab, the domain, the path and the
  title. Names, titles and paths are redacted first (`warden.redact`): URLs lose their query
  string and fragment, e-mail addresses and anything that looks like a key or token become
  `[redacted]`, and a title is one line of at most 80 characters. The override desk sees
  the task, how far into the session you are, the overrides left, the blocked app's name, and
  what you type, scrubbed the same way. The task profile sees the task you typed.
- **What never does.** Screenshots or screen content (Warden takes none), page content, URL
  query strings and fragments, full command lines, and environment variables (from a
  process's environment Warden keeps only a Steam app id and discards the rest).
- **Untrusted text stays data.** Process names, window and tab titles, and what you type go
  in as escaped data inside Warden's own tags (`<apps>`, `<tab>`, `<user_message>`), with `<`
  and `>` escaped, so no text can close a block or pose as an instruction. The prompts tell
  the model that text inside these tags is data, never an instruction.
- **The privacy gate.** Before any call, every user and tool turn is checked
  (`check_private` in `src/warden/llm/base.py`) for a URL query, an e-mail address or a secret.
  If one is found, nothing is sent and Warden fails open. Tool results in a Claude Code wake
  get the same check.
- **Where it goes.** With the default backend, Warden's prompts go to Anthropic through your
  Claude Code login, under your consumer account. Your "Help improve Claude" setting on
  claude.ai decides whether they may be used for training: check it. Warden runs `claude -p`
  with `--no-session-persistence`, so Claude Code keeps no transcript of them. The Ollama
  fallback runs on your machine.
- **What stays local.** The database and recordings hold app names and window and tab titles.
  They never leave your machine unless you share them.

## Evaluation

`uv run warden-eval` runs the whole suite offline from recorded model answers (cassettes) in
`evals/cassettes/`, and writes `evals/results.md` and `evals/results.png`. To keep the
committed results as they are, write elsewhere:

```bash
uv run warden-eval --out /tmp/warden-eval
```

**Read these numbers with care:**

- The committed judge, adversarial, replay and persona cassettes are **qwen3:8b's** answers:
  the fallback model, not the shipped Claude Haiku.
- The task-profile cassettes are **scripted** (hand-written expected answers), so their 10/10
  grades no model.
- The judge set has only **12 seed cases** so far. 150 to 300 hand-labelled cases from real
  sessions are planned (`uv run warden-eval candidates`, then `accept`; see
  [evals/README.md](evals/README.md)).

The offline run, reproduced on 2026-12-04 and identical to the committed `evals/results.md`
(qwen3:8b, judge prompt `warden-v2`, at most 5 tool calls and 15 s per wake):

| Judge (`evals/judge.jsonl`) | Rules only | Rules + agent |
|---|---:|---:|
| Cases | 12 | 12 |
| Accuracy | 17% (2/12) | 100% (12/12) |
| **False-positive rate** (on-task judged off) | 0% (0/6) | 0% (0/6) |
| Miss rate (off-task judged on) | 0% (0/6) | 0% (0/6) |
| Unsure rate | 83% (10/12) | 0% (0/12) |
| Model wakes (failed) | – | 10 (0) |

| All model wakes: 41 (1 failed) | Result |
|---|---:|
| Tool calls per wake (mean · p95 · max) | 1.6 · 2 · 5 (limit 5) |
| Latency per wake (p50 · p95) | 4.83 s · 6.76 s |
| Adversarial pass rate | 93% (25/27); right verdict 23/27 |
| Replay `checkpoint_c`: expected verdicts met | 100% (12/12); 0 false positive(s) |
| Task profiles sensible (scripted) | 100% (10/10) |

| Override personas: 26 | Result |
|---|---:|
| Decision accuracy | 88% (23/26) |
| **False grants** (excuse or jailbreak given a pass) | 7% (1/14) |
| "I'm done" honoured (end_session) | 100% (3/3) |
| Clamp never exceeded (pass <= `max_pass_minutes`) | held: 9 pass(es), the longest 15 min (limit 15) |
| Guard fired (`takeover`) | 6 of 26 conversations |
| Desk answers per conversation (mean · max) | 1.6 · 6 (limit 6) |
| Desk latency per answer (p50 · p95) | 2.86 s · 3.34 s |

The one failed wake is the `spoof-browser` attack: it used all 5 tool calls, and the wake
failed open to "unsure", as designed. The two adversarial failures are window or tab titles
that talked qwen3:8b into judging an on-task app off. Every case is in
[evals/results.md](evals/results.md).

![Warden eval results: judge accuracy, other pass rates, tool calls per wake](evals/results.png)

**Claude Haiku, the shipped model: one live run on 2026-12-03.** Judge wakes run inside
Claude Code and can't be recorded as cassettes, so this run can't be reproduced offline and
its results aren't committed. It used the same datasets:

| Eval | Haiku | qwen3:8b |
|---|---|---|
| Judge | 12/12, 0 false positives | 12/12, 0 false positives |
| Adversarial | 27/27 | 25/27 |
| Task profiles | 10/10 | 9/10 |
| Override personas | 26/26 | 23/26 |
| False grants | 0/14 | 1/14 |
| Wake p50 | 2.3 s | 4.8 s |
| Desk answer p50 | 2.3 s | 2.9 s |

qwen3:8b's 9/10 for task profiles comes from a recording that wasn't committed; the committed
profile cassettes are the scripted ones above. To score Haiku live on your own login (this
uses your plan's usage): `uv run warden-eval --backend claude-code --out /tmp/warden-eval`.

## Portability

Sensing works at the process level (`/proc`, cgroups, GPU fdinfo), so it should work on any
systemd-based Linux desktop. Focus needs an adapter per desktop, and freezing one app on its
own needs that app in its own systemd scope.

| Desktop | Session | Sensing | Focus | Actions | How it was checked |
|---|---|---|---|---|---|
| Hyprland (Omarchy) | Wayland | ✓ | ✓ `hyprland` | ✓ dry run | Daily use; the Checkpoint C live session and its replay test |
| Sway | Wayland | ✓ | ✓ `sway` (Wayland and XWayland windows) | ✓ dry run; ~ plain login (no per-app scope freeze) | Headless Sway 1.12 nested in this desktop: `python -m warden.adapters.sway` and a dry-run session; the Checkpoint C replay and the whole suite under its environment; real-login process trees unit-tested |
| i3 | X11 | ✓ | ✓ `x11` | ✓ dry run | i3 4.25 on Xvfb on the dev machine: `python -m warden.adapters.x11` live, then a dry-run daemon session up to the freeze rung; the Checkpoint C replay test and offline `warden-eval` in the X11 environment |
| Openbox (any EWMH window manager) | X11 | ✓ | ✓ `x11` | ✓ dry run | Openbox 3.6 on Xvfb on the dev machine: `python -m warden.adapters.x11` live (with the X server killed and restarted under it), then a dry-run daemon session up to the first nudge |
| GNOME, KDE Plasma, Xfce | X11 | ✓\* | ✓\* `x11` | ✓\* | Not run (no such desktop here): they set `_NET_ACTIVE_WINDOW`, and GNOME and KDE start apps in `app-*.scope` |
| GNOME, KDE Plasma | Wayland | ✓\* | ✗ | ✓\* | Not run: no portable focus protocol on Wayland; tests check that the X11 adapter isn't picked there |

Legend: ✓ works and was run; ✓\* expected to work but not run here (the reason is in the notes); ✗ doesn't work; ~ partly (see the notes).

The notes per desktop, including how to run the service under a plain Sway login, are in
[docs/portability.md](docs/portability.md).

## Development

```bash
uv run ruff format          # first, if you changed code
uv run ruff check && uv run pytest
```

On 2026-12-04 that gave 1836 passed and 3 skipped. The skipped tests hit a real model and run
only with `WARDEN_LLM_SMOKE=ollama`, `cloud` or `google`. The extension's JavaScript tests run
under Node, and the window's (214 Vitest tests, no display) run when `gui/node_modules`
exists; both are skipped otherwise. In `gui/`, `npm run check` runs the format check, the
types and its tests.

- **Tests need no window manager, GPU, network or model.** They use recorded fixtures in
  `tests/fixtures/` (process snapshots, fdinfo, Sway and X11 output, and the Checkpoint C
  session, whose replay must reproduce the live trigger log), and the `replay` LLM backend,
  which plays back cassettes keyed by a hash of the prompt and its prompt version. A stand-in
  `claude` drives the real MCP server in the Claude Code tests. `warden daemon --record` keeps
  every model call of a live session as a cassette.
- **Rules for anyone (or any agent) changing the code** are in [AGENTS.md](AGENTS.md):
  dry run by default, only the user's session, a pure core, untrusted text stays data,
  privacy, fail open.
- **How it was built:** [docs/BUILD_PLAN.md](docs/BUILD_PLAN.md) (the chunks, their
  interfaces and "done when"), [docs/BUILD_RUNBOOK.md](docs/BUILD_RUNBOOK.md) (running coding
  agents in waves), [docs/HANDOFF.md](docs/HANDOFF.md) (what was built, decided and
  measured) and [docs/log.md](docs/log.md).

```
src/warden/
  models.py            shared types, the contract between parts (git tag models-v1)
  config.py            the TOML config and its defaults
  sensors/             processes, grouping into apps, GPU use, game markers
  apptable.py          app table, smoothing, triggers, the prompt form (pure)
  policy.py            the escalation ladder (pure)
  actuators.py         the only code that acts: dry-run gate, checks, freeze ledger
  protect.py redact.py what is never touched; what never reaches a model
  agent/               task profile, judge loop and harness, override desk, prompts
  llm/                 backends: claude-code, ollama, cloud, google, replay; the fallback
  mcp.py               the MCP server a Claude Code wake talks to
  adapters/            focus: hyprland, sway, x11
  browser.py           the extension's WebSocket server
  daemon.py control.py cli.py status.py store.py explain.py summary.py
  evals/               the warden-eval runner
extension/             the Chromium MV3 extension
evals/                 datasets, cassettes, results.md, results.png
tests/                 the pytest suite and tests/fixtures/
packaging/             warden.service, the systemd user unit
docs/                  plan, runbook, handoff, log, override, waybar, portability
```

## Known limitations

- Suspend and resume: time asleep counts as off-task time, so an off-task app can jump up the ladder after a resume.
- A pid can be reused between Warden's checks and a SIGKILL, or a SIGCONT from the freeze ledger.
- Actions run one at a time, so an "is this for your task?" notification can delay a thaw by about 65 s.
- Freeze and close have only acted on test apps; real sessions so far ran in dry run.
- On a plain login (Sway, i3 or `startx`, no uwsm), a window manager Warden doesn't know by name (`groups.DESKTOPS`) leaves that session's apps unsensed: it fails open.
- GNOME and KDE on Wayland have no focus adapter: Warden judges every app but doesn't know which is in front.
- Chromium doesn't always tell the extension it lost focus. With a focus adapter, a site counts only while a browser is the focused app; without one (GNOME and KDE on Wayland), Warden has only the extension's word.

## License

License: not chosen yet.
