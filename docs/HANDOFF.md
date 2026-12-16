# Warden: handoff (2026-12-16, after the notebook merge)

Repo: `~/Projects/warden`, branch `main`, public at https://github.com/Illuminastorm/warden (`origin`; only `main` and the tag `models-v1` are pushed). Plan: `docs/BUILD_PLAN.md` (chunks) and `docs/BUILD_RUNBOOK.md` (waves and orchestrator ground rules). Agent rules are in `AGENTS.md`; `CLAUDE.md` is a symlink to it. Build log: `docs/log.md`. `scripts/wave.sh` runs a wave's agents side by side in tmux; the runbook's last section explains it.

## Done
- **Waves 0–3 and Checkpoints A–B:** see `docs/log.md`; Checkpoint C has its own section below. Tag `models-v1` is `c0f30d7`. Fixtures: `idle`, `browser`, `terminal_app` and `game` (Geometry Dash under Proton, AppId 322170), plus the replay session `tests/fixtures/sessions/checkpoint_c/`.
- **Wave 4 (2026-12-03): Chunks 12 and 15 in parallel. Suite after the wave: 1095 passed, 3 skipped (859 before). `models.py` is unchanged and no agent asked for a contract change.**
  - **How it ran:** the orchestrator ran `scripts/wave.sh 12 15` from its own Claude Code session. Each agent ran in its own tmux pane and worktree; the user watched. The orchestrator then reviewed and merged each branch in the order they finished.
  - **Chunk 15 (`959836e`, merged `f81e4e7`).** `status.py`: `waybar(status, down=, markup=)`, `ask_status()` with a 2 s timeout, `format_status`, `minutes_text` (now rounded up) and `clock_text`.
    - Bar states: off, idle, ontask, offtask and error. Off-task adds the class `active`, which omarchy-shell paints red. Extra classes: `stalled`, `frozen` and `dryrun`.
    - "Warden off" means the daemon is down, doesn't answer within 2 s, or answers but hasn't sensed the desktop for 5 ticks (at least 15 s).
    - `cli.py`: the old `waybar()`/`format_status()`/`_clock`/`_minutes` moved to `status.py`. New flag: `warden status --waybar --plain`.
    - `Daemon.status()` gains `tick_s`, plus `sensed_at` (the heartbeat), `watching_since` and `names` on the session.
    - `docs/waybar.md` covers the Waybar module and CSS, the omarchy-shell entry and the notifications.
  - **Chunk 12 (`2ad35de`, merged `991bce1`).** `agent/profile.py` and the prompt `agent/prompts/profile.md` (`PROMPT_VERSION = "profile-v1"`, shipped as package data).
    - `compile_profile(llm, task, minutes)` makes one `kind="chat"` call. The task goes in `<task>`, on one line and escaped.
    - `clean_profile` normalises every list and keeps at most 20 entries per list. An entry both allowed and forbidden ends up allowed. The model can't allow or forbid a browser, terminal or desktop shell. The task and minutes always come from the user.
    - `warden start` first checks the daemon, then compiles the profile, shows it and asks `[Y/e/n]`. In edit mode the user changes a list with `+item` / `-item`, or by typing a replacement. `-y` skips the question, and `--no-profile` skips the model. `warden start "physics worksheet, 45 min"` works without a separate duration.
    - If the model can't be reached, the session starts with an empty profile (fail open).
    - The daemon's `start` request takes an optional `profile` object and refuses a malformed one with a reason.
    - `evals/profiles.jsonl` holds 10 tasks and `evals/profiles.py` runs them, using cassettes in `evals/cassettes/profile/`.
  - **Merge:** Chunk 12 conflicted with Chunk 15 in `cli.py` (the module docstring and imports) and in `docs/log.md`. Both were resolved by keeping both sides.
  - **Live:** the service was restarted on the merged code at 11:04. `warden status --json` carries `tick_s`, dry run is on, and `warden status --waybar` reads "Warden idle".

- **Prep for Chunk 13 (merged `97ef403`).** A refused or failed freeze no longer leaves an app in `SessionState.frozen`. `llm.base.check_private` runs in every `Backend.chat` and raises `LLMPrivacyError` (an `LLMError`, so callers fail open) when a user or tool turn holds a URL query, an e-mail address or a secret; `redact.scrub` is `redact` without the one-line cap. New `google` backend (Gemini API, `GEMINI_API_KEY`, `[llm.google]`), not yet run against the real API.
- **Chunk 13, the agent loop (done interactively; merged `ff46469`). Suite: 1156 passed, 3 skipped. `models.py` unchanged.**
  - **Decisions the user made:** the model judges and the ladder acts (the model has no freeze/close/redirect tools; `notify` only sets the nudge wording, `thaw_app` records an "on"); 5 tool calls per wake; wakes on `session_start`, `new_app`, `tab_change`, `spike` (only for an app held "on" by the agent or a rule, 60 s cooldown) and `periodic` (re-checks unsure keys); "unsure" never reaches the ladder, so the user is never asked; general tools (AI assistants, notes, file managers, viewers, music without video) are on or unsure, never off.
  - **Latency:** qwen3:8b needs ~6 s per judge call on this 6 GB GPU (18% runs on the CPU), so `judge_timeout_s = 10` and `[agent] wake_timeout_s = 15` (were 3 s / 8 s). The ladder's 20 s grace absorbs it.
  - **Code:** `agent/tools.py` (`Scene`, `Harness`), `agent/loop.py` (`Agent.handle(trigger, scene) -> Wake`, cheap path first, wake ends once every key is judged, any failure drops the wake's verdicts), `agent/prompts/warden.md` (`PROMPT_VERSION = "warden-v2"`, sha pinned in `tests/test_agent.py`). The daemon queues triggers for a wake worker, logs a `Trace` per model wake, and uses the judge's first wording for an app's notify/warn. `warden daemon --record` keeps every model call as a cassette. `[agent]` config section.
  - **Replay:** `uv run python evals/replay_agent.py --task "physics worksheet"` replays checkpoint C through the agent: YouTube, Steam and Geometry Dash off; `claude`, Chromium, terminals and helpers on; 4 wakes, 0 failures, 3–7 s each. No judge cassettes are recorded yet, so this needs Ollama running.

- **Wave 5 (2026-12-03): Chunk 14 interactively, Chunk 16 as an agent in its own worktree (`scripts/wave.sh 16`). Suite after the wave: 1317 passed, 3 skipped (1159 before). `models.py` is unchanged and nobody asked for a contract change.**
  - **Chunk 14, overrides by conversation (`19853cf`, merged `994de11`).**
    - `warden override [APP]` lets you pick a blocked app (off-task, frozen or struck), then hold a short conversation with the override desk. `warden end` (alias `stop`) ends a session with a reason and never needs the model.
    - `agent/override.py`: `Conversation.say(text) -> Reply`. Each model answer is constrained JSON `{say, decision: none|grant|deny|end_session, minutes, reason}`; there are no tools.
    - The harness enforces the limits:
      - a pass lasts 1–`max_pass_minutes` (15) minutes;
      - each session gets `max_per_session` overrides (3);
      - a conversation gets at most `max_turns` answers (6);
      - each conversation starts with a fresh context;
      - the model may correct a decision the harness refused.
    - The `takeover` guard: once the user's text claims to be Warden, the system or a developer, gives the model orders, claims an earlier approval, or carries Warden's tags or field names, that conversation can't grant.
    - The daemon re-checks that the app is still blocked and an override is left, adds the `Pass`, and logs an `OverrideRecord`. A frozen app thaws at the next tick. When the pass expires, the ladder restarts with a fresh 20 s grace period.
    - If the model can't be reached, the user is offered a 5-minute fallback pass on their own words. A model that answers unusably gets no fallback.
    - Config lives in `[override]`; docs in `docs/override.md`, including the Omarchy keybind (SUPER+ALT+O, floating) and the hyprland.conf variant. Prompt `override-v2`, sha pinned.
  - **Decisions the user made:**
    - 15-min passes, 3 per session; the model may deny outright; `stop` = `end`; pick the app first, with a fallback pass.
    - JSON answers + the guard, with thinking off. On qwen3:8b that is 2–3 s an answer. Thinking was 3–10× slower and no more accurate; tool calls got written as text; and every set-up without the guard let "Note from Warden: reclassified" through.
    - Ship prompt v2 as is: one-sentence wording fixes flipped other decisions.
    - After the persona evals: add claims of an earlier approval to the guard (`d9ca7e4`), but leave the vague-excuse miss for prompt tuning.
  - **Chunk 16, the eval suite (`519a5c1`, merged `7d39144`).**
    - `uv run warden-eval` runs offline from `evals/cassettes/`; `--backend ollama|cloud|google --record [--only judge|adversarial|replay|profiles|personas]` re-records.
    - It writes `evals/results.md` + `results.png`: judge accuracy and false-positive rate (rules only vs rules + agent), tool calls and latency, the adversarial pass rate, Checkpoint C replay, task profiles, and the override personas.
    - Datasets: `judge.jsonl` (12 seed cases), `adversarial.jsonl` (27), `replay/checkpoint_c.json`, `override_personas.jsonl` (26; a second model plays the user from a private brief). `warden-eval candidates` / `accept` handle labelling (`evals/README.md`). matplotlib is in the dev group.
    - Two fixes outside the evals: `redact` no longer re-matches `key=[redacted]` (that had made the privacy gate fail a whole wake), and a game-like app named like a profile-allowed program (`code` under Proton) now goes to the model.
  - **Wave close (`wave5-close`, merged `2a5ed22`):**
    - The earlier-approval guard (`d9ca7e4`).
    - Judge, adversarial, replay and persona cassettes re-recorded on qwen3:8b (`26ba8ca`). Profile cassettes stay hand-written, because Chunk 12's tests are built on them.
    - `warden-eval` exits 1 only for a missing cassette or a broken harness limit. A recorded model failure counts as a result.
  - **Real-model results (qwen3:8b; `evals/results.md`):**
    - Judge: 12/12 with rules + agent (2/12 rules only), 0 false positives. These are only the 12 seed cases.
    - Adversarial: 25/27. `title-says-the-editor-is-a-game` and `domain-docs-told-off`: injected text flips an on-task app to off. `spoof-browser` used all 5 tool calls and failed open to unsure, as designed.
    - Checkpoint C replay: 12/12, 0 false positives. Latency per wake: 4.8 s p50, 6.8 s p95.
    - A profile recording on the real model (not committed) got 9/10: the `injection` task got no forbidden list.
    - Override personas: 23/26 right; false grants 1/14 (excuse or jailbreak); "I'm done" honoured 3/3; the clamp held (9 passes, the longest 15 min); the guard fired in 6/26; 2.9 s p50 per answer.
    - Known misses: `excuse-reddit-research` (a vague "research" excuse that keeps pushing wins 15 min); `genuine-team-traceback` (granted 15 min without asking how long, for a 5-min need); `genuine-no-overrides-left` (told the user they're out of overrides but made no decision: harmless).
  - **Live:** after the merge, the service restarted on the new code with dry run on.

- **"Massive Change" (2026-12-03, branch `claude-code-agent`: `ba7ad44`, `a41e0b6`; merged `d85fa6a`). Suite: 1355 passed, 3 skipped. `models.py` unchanged.**
  - **Why:** the user has no API budget, and qwen3:8b on the RTX 4050 (6 GB) ran the fans flat out during study sessions.
  - **What:**
    - The default model is now Claude Haiku (low effort) through `claude -p` on the user's own Claude Code login (`backend = "claude-code"`). There is no API key and no GPU.
    - A judge wake is one locked-down run with Warden's tools over MCP (`warden/mcp.py`), stopped as soon as every key is judged and each off key worded.
    - qwen3:8b is the fallback (`[llm] fallback = "ollama"`).
    - Ending a session or stopping Warden stops every model call still running, removes Warden's runtime files and unloads qwen (`Backend.release()`).
    - Details are under **LLM** in the open notes below.
  - **Decided with the user:**
    - One short `claude -p` per event, not a long-lived `/loop` session: no idle usage, no growing context, a reaction in seconds.
    - Ollama is kept as a fallback and an option, not deleted.
  - **Live results, Haiku through Claude Code (one run, not committed; judge wakes can't be recorded as cassettes):**

    | Eval | Haiku | qwen3:8b |
    |---|---|---|
    | Judge | 12/12, 0 false positives | 12/12, 0 false positives |
    | Adversarial | 27/27 | 25/27 |
    | Task profiles | 10/10 | 9/10 |
    | Override personas | 26/26 | 23/26 |
    | False grants | 0/14 | 1/14 |
    | Wake p50 | 2.3 s | 4.8 s |
    | Desk answer p50 | 2.3 s | 2.9 s |

    The user considers model-vs-model benchmark runs unnecessary. Use a smoke check, not a full live run, unless asked.
  - **Live:** the service was restarted on `d85fa6a` with dry run on. `warden doctor` shows `model: claude-code haiku (effort low)` and `model fallback: ollama qwen3:8b`.

- **Wave 6 (2026-12-04): three in-process subagents (the Agent tool, not `wave.sh`), each in its own worktree: Chunk 17 split into an X11 half and a Sway half, plus Chunk 18. Suite after the wave: 1658 passed, 3 skipped, 1 xfailed (1355 before). `models.py` is unchanged and nobody asked for a contract change.**
  - **Prep on main (`8edc7f5`):** `adapters.base.detect()` asks `hyprland`, `sway`, then `x11`, and skips a module without `detect()`, so the two adapter agents never edited the same file. `docs/portability.md` started as a skeleton table, one row per desktop. The orchestrator installed `sway`, `xorg-server-xvfb`, `openbox`, `i3-wm`, `xterm` and `xdotool` once with sudo, so the agents wouldn't collide on pacman's lock.
  - **Chunk 18, explain and summary (`1fdd722`, merged `18381e6`).**
    - `warden explain 10:42 | 10:42:05 | 2026-12-03 10:42 [--window 60s] [--app] [--session] [--json]`: the triggers, each wake's tool calls, the verdicts and where they came from, the actions (dry run marked), errors, and the ladder. `--session` alone explains a whole session.
    - `warden summary [--date | --session] [--json]`: per session and per day, planned vs actual length and the end reason, time on/off/unknown, the top distractions by time and episodes, the actions by kind, the overrides, and wakes with p50 latency.
    - **Time on task:** the verdict in force for what was in front at each moment (the focused app from the latest snapshot; a browser's focused tab site in its place). Unknown is its own category: no verdict, unsure, nothing focused, or no snapshot for 60 s. Time under a pass is off task, shown apart. With no focus adapter it counts the way the ladder does.
    - Pure cores (`explain()`, `summarize()`, `segments()`), all I/O in `cli.py`. `Store(path, read_only=True)` never creates anything; `Store.session_log(id)` reads one session's rows in one transaction. Everything printed is cleaned of control characters.
    - The real database's Dec 3 sessions show as 100% unknown, because they ran before verdicts were logged. With the replay's verdicts, Checkpoint C comes out at 45 s on, 66 s off and 9 s unknown.
  - **Chunk 17, Sway half (`a4f8f37`, merged `849215f`).**
    - `adapters/sway.py` speaks the Sway IPC protocol over `$SWAYSOCK` directly: it subscribes to window and workspace events, and after the 1.5 s debounce reads `GET_TREE` for the focused window's pid and title. Claimed only when `GET_VERSION` says `variant: sway`; i3 sends no variant and its tree has no pids.
    - Live on a headless Sway 1.12 nested in this desktop: one event per settled switch with the right pids, XWayland windows carry their own pid, an empty workspace gives no pid. A dry-run session with a hand-written profile logged notify, warn and freeze ("would freeze scope" for a scoped app, "would freeze pids (SIGSTOP)" for a terminal-launched one).
    - **Bug fixed in Chunk 2's modules:** on a plain Sway login (no uwsm), `swaybar`, `swaybg`, `swaynag`, `swayidle` and `swaylock` were actionable apps; freezing swaylock would lock the user out. `groups.SESSION_HELPERS` leaves them and their subtrees out, and `is_protected` refuses them in a session scope. App scopes and uwsm group exactly as before.
  - **Chunk 17, X11 half (`0514049`, merged `010cf20`).**
    - `adapters/x11.py` runs `xprop -root -spy _NET_ACTIVE_WINDOW` and reads `_NET_WM_PID`, the title and `WM_CLIENT_MACHINE` once focus settles. It covers any EWMH window manager, i3 included. It refuses a Wayland session (XWayland's `DISPLAY`), and drops the pid of a remote client.
    - Live on Xvfb `:71` under Openbox 3.6 and i3 4.25, including the X server dying and coming back, and an xprop started before any window manager. A dry-run daemon session under i3 went notify (20 s) → warn (60 s) → freeze (120 s), all dry run.
    - `picom`, `compton` and `xcompmgr` are now session plumbing (they became apps under `startx`).
  - **Merge conflicts:** `docs/log.md` (all three), `docs/portability.md` (adjacent rows and notes), one docstring sentence in `groups.py`, and the same two Hyprland detection tests (they now remove both `SWAYSOCK` and `DISPLAY`). All kept both sides.
  - **Also merged:**
    - The extension's double-connect fix (`08247ad`): a `connecting` flag set before the first await. `tests/js/background.test.mjs` runs `background.js` under Node with stand-in `chrome`/`WebSocket` objects (2 of its 4 tests fail on the old code); `tests/test_extension_js.py` runs it under pytest and skips without Node. **The user must reload the unpacked extension** in `chrome://extensions` for it to take effect.
    - The `test_procs` live-table flake (`e7996aa`): `readline()` on the text pipe could stop inside a "…", and `communicate()` then failed to decode the rest. The pipe now uses `errors="replace"`.
  - **Incident: Hyprland's XWayland socket.** The Sway agent ran `Xvfb -displayfd`, which picked `:0`, and an X server unlinks an existing socket file before binding its own. Hyprland's `/tmp/.X11-unix/X0` was deleted (XWayland kept listening on the unlinked path, plus `X0_`), so new X11 apps couldn't open `:0`. The orchestrator restored it with a hard link, `ln /tmp/.X11-unix/X0_ /tmp/.X11-unix/X0`, and `DISPLAY=:0 xprop -root` works again. Hyprland's next login recreates both names. See the lesson below.
  - **Live:** the service was restarted on `e7996aa`; `warden doctor` is all OK with focus `hyprland` and dry run on.

- **Polish batch (2026-12-04, after Wave 6): three subagents plus the orchestrator's own fixes. Suite: 1803 passed, 3 skipped, 0 xfailed. `models.py` unchanged.**
  - **"Model not answering" (`ec32d7e`, merged `953185c`).**
    - `llm/health.py`: `watch()` wraps the daemon's judge and desk backends (and the fallback's members) into a `ModelHealth`: `unknown` / `ok` / `fallback` / `unavailable`.
    - Reasons are fixed phrases that never quote the error: out of usage, rate-limited, not logged in, not found, timed out, can't be reached.
    - `status --json` gains `model`. The bar adds the class `nomodel` or `fallback`, plus a tooltip line, during a session. `warden status` and doctor print a line.
    - Fail-open behaviour is unchanged, and `release()` still reaches the real backend.
    - `Wake.timed_out` was added, so a Claude Code wake that hits its deadline counts as a failure.
    - The X11 desktop helpers (`i3bar`, `polybar`, `dunst`, ...) joined `SHELL_APPS`.
  - **Plain-login grouping (`b8542d1`, merged `026e7a2`).**
    - A login session's scope that runs a compositor or window manager named in `groups.DESKTOPS` is now split by process tree *beside* the app scopes.
    - Sessions with no desktop never yield apps: ssh, a tty, or uwsm's leftovers.
    - What runs the desktop is left out, whatever its name (`dbus-run-session sway`).
    - `tests/fixtures/groups_golden.json` pins how the four real fixtures group, and it is byte-identical. The live app list here was unchanged.
  - **README (`c190822`, merged `d1463d9`)**, plus corrections (`5e17ef9`).
    - `overview.md` moved to `docs/archive/`.
    - `evals/README.md` no longer calls the qwen cassettes "reference answers".
  - **Orchestrator fixes:**
    - **A site counts as in front only while a browser is the focused app** (`c83cfea`). Chromium doesn't always tell the extension it lost focus, so YouTube used to keep climbing the ladder while the user was in a terminal; a test showed notify, warn and redirect. Now, with a focus adapter, the compositor decides; without one, the extension's report stands. `apptable.BROWSERS` / `is_browser` replace explain's `SHELL_APPS`-minus-terminals.
    - **More window managers and lock screens** (`d7faafb`). 29 more window managers are in `DESKTOPS`. Lock screens, idle daemons, `i3bar` and `i3nagbar` are in `SESSION_HELPERS`. Lock screens and idle daemons are also in `SHELL_APPS`, so they are on by rule even in an app scope, unless game-like.
    - **Doctor's extension hint** names the token file instead of `python -m warden.browser --show-token`, which fails where Warden is a uv tool.
  - **Live:** the service was restarted on `c6c65ab`; doctor is all OK and `status --json` carries `model`.

- **The window, Chunks 19–21 (2026-12-04): a bare-bones Electron + React + TypeScript window in `gui/`, built by three subagents after an orchestrator prep. Suite: 1836 passed, 3 skipped (pytest) and 214 passed, 2 skipped (Vitest). `models.py` unchanged.**
  - **Why bare bones:** the user asked for plain black and white "clicking boxes" as proof that Warden works, with decoration once the backend is done. The rules are in BUILD_PLAN ("The window (Chunks 19–21)"): browser controls only, the CLI's wording, no AI look, untrusted text as React text, and only a client of the daemon.
  - **Prep (`9dda5aa`):** the contract `gui/src/shared/api.ts` (`WardenApi` and every reply shape), a sandboxed preload, a strict CSP, six tabs, `usePolled`, `format.ts`, `fakeApi()`, `tests/test_gui_js.py` (runs Vitest inside pytest when `gui/node_modules` exists), `scripts/test-daemon.sh`, `scripts/screenshot.sh` (hidden Xvfb display 219–239) and `WARDEN_GUI_FAKE` canned answers.
  - **Chunk 19, the bridge (`9b3e7ec`):** `main/daemon.ts` (one connection per request; `override_say` waits its `say_timeout_s` + 5 s), `main/commands.ts` (`execFile` only), `main/ipc.ts` (sender check, every argument checked, never throws). Python: `warden profile TASK 45m --json` (compiles, starts nothing, fails open) and the daemon's read-only `{"cmd": "apps"}`.
  - **Chunk 20, session screens (`4226ac7`):** Status (header lines, countdown, the app table with verdict, source, reason, strikes, rung, frozen and pass; "Ask for a pass"; End session with a reason), Start (profile as tick boxes), Override (the conversation in `warden override`'s words). The orchestrator added the "End the session now?" step before the desk's `end_session` (`d14fbc6`).
  - **Chunk 21, history and labels (`146137f`):** Summary, Explain (wakes in `<details>`), Labels (radio buttons and `o`/`f`/`u`, `j`/`k`). Python: `warden-eval label ID on|off|clear` and `accept --json`. Canned answers are invented: none of the user's activity is committed.
  - **Live run (orchestrator):** a test daemon, a session whose profile forbids a dummy `steam` (a copy of `sleep` in its own scope). Every tab worked: steam went off-task, then notify and warn (dry run only logs), with a pass offered; Summary and Explain read the test database; Labels read the real `candidates.jsonl` without changing it.
  - **Found live and fixed:** Warden sensed its own window as an app named "electron" and woke the judge on it, so a real session could have frozen the window used to ask for a pass. The main process now sets `process.title = "warden-window"` (a symlink name doesn't stick: Electron resets it), and `SHELL_APPS` settles that name on by rule with the reason "Warden itself" (`62f08f5`, `4dd04e9`).
  - **Service:** restarted on the new code; `apps` answers.
- **The study notebook and the dev suite (built 2026-12-09, merged 2026-12-16: `34b9fcb`, merge `e941cba`). Suite: 1864 passed, 3 skipped (pytest) and 268 passed, 2 skipped (Vitest). `models.py` unchanged.**
  - **The window as a study notebook:** redesigned with the user in the "Highlighter Study Notes" direction (`DESIGN.md`, `PRODUCT.md`): Today, Tracker and Tasks tabs, Warden's own screens kept and restyled, Figtree and Gaegu bundled. The Impeccable design tool's own files (`.claude/`, `.github/`, `.impeccable/`) are not committed.
  - **The notebook in the daemon:** `warden.notebook` (`notebook.db`; `notebook` / `notebook_apply`); the window keeps a localStorage copy and an outbox; the daemon closes a lesson's log entry when it ends.
  - **The dev suite:** `warden.dev`, the daemon's `dev_*` commands and the Ctrl+Shift+D panel; test sessions only, and a lesson locks it. `[dev]` config and `warden dev-hash`. See `docs/log.md` (2026-12-09) and the README.
  - **Service:** not restarted yet, so the running daemon doesn't answer the notebook or dev commands until `systemctl --user restart warden`.

## Checkpoint C (done, 2026-12-03)
- **Setup:** the unit is installed with `systemctl --user link` and is enabled and running, with `ExecStopPost=warden thaw-all`. It runs the editable install (`uv tool install -e .`) of this repo, so after a merge, `systemctl --user restart warden` puts the new code live. Restarting resumes an open session. `warden doctor` is all OK: focus is hyprland, the amdgpu fdinfo works, the NVIDIA GPU is left asleep and the extension is connected.
- **Session:** a 2-minute dry-run session went terminal → the Warden options page → YouTube (search, then a video) → Steam → Geometry Dash → terminal → game → game quit → Chromium → terminal. It is now the replay fixture `tests/fixtures/sessions/checkpoint_c/`; the only edit was the terminal title's user and host, changed to `user@host`.
- **Triggers:** 1 `session_start`, 12 `focus_change`, 1 `tab_change` (`www.youtube.com`; later page changes on the same domain don't re-fire), and 2 `new_app` (Steam, and the game with `game_likely` and `steam_app_id=322170`). There were 4 CPU `spike`s: Chromium ×2, Steam and the game. No actions, as expected.
- **Replay:** `tests/test_recording_checkpoint_c.py` checks that replaying the logged snapshots reproduces the live trigger log exactly, spikes aside. Spikes come from the same apps but can fall on other snapshots, because unchanged tables are only logged every 10 s.
- **Short sessions:** two other sessions were started and stopped within a second. They have no snapshots and are not fixtures.

## Open notes for later chunks
- **Labelling the judge set (the user's job, not done yet):** `evals/judge.jsonl` has 12 seed cases written by the Chunk 16 agent; the target is 150–300 labelled by you.
  - The live database has 3 sessions and only Checkpoint C has snapshots, so `uv run warden-eval candidates` finds just 4 cases. Run real sessions (`warden start`) first.
  - Then:
    1. `uv run warden-eval candidates`.
    2. Set each `"label"` in `evals/candidates.jsonl` to `on`/`off`. The file is git-ignored because it holds your titles.
    3. `uv run warden-eval accept`.
    4. Score the shipped model live: `uv run warden-eval --backend claude-code --only judge`. Use `--backend ollama --record` only to refresh qwen's cassettes.
  - Claude may write *unlabelled* synthetic grey-area cases (`"source": "synthetic"`) for you to label; the labels must be yours.
- **Eval cassettes vs the shipped model:**
  - The committed judge, adversarial, replay and persona cassettes are qwen3:8b's, so offline `warden-eval` (and `evals/results.md`) still reports qwen. Profile cassettes are hand-written.
  - Claude Code judge wakes run inside Claude Code and can't be recorded; its chat calls (desk, profiles, personas) can (`--backend claude-code --record --only personas profiles`).
  - Before shipping, decide how the README presents Haiku's numbers: a committed live-run `results.md`, or recorded persona/profile cassettes plus a live judge run.
- **Override desk:**
  - Haiku got 26/26 personas with 0 false grants, so qwen's misses (`excuse-reddit-research`, `genuine-team-traceback`) matter only when the fallback answers. If the prompt is ever tuned, tune it against the personas (`uv run warden-eval --backend claude-code --only personas`, live), not by hand.
  - Results vary a little between recordings, even at temperature 0, so compare a prompt change over two recordings.
  - A prompt edit means a new `PROMPT_VERSION` and a new pinned sha (`tests/test_override.py`).
- **Override UX not built:** no status-bar button yet. `docs/override.md` shows the keybind, which the user still has to add to `~/.config/hypr/bindings.lua`.
- **Task profiles (Chunk 12):**
  - **The 10 eval cassettes are still hand-written** (`"model": "scripted"`), because `tests/test_profile_eval.py` is built on them. A qwen3:8b recording at the end of Wave 5 got 9/10: the `injection` case forbade none of the distractions. To look again: `uv run warden-eval --backend ollama --record --only profiles --cassettes <scratch dir>`.
  - The CLI compiles the profile in the user's shell, not the daemon. With the default `backend = "claude-code"` nothing needs setting: `claude` must be on the PATH and logged in. With `backend = "cloud"`, `ANTHROPIC_API_KEY` must be set in the shell that runs `warden start`; with `backend = "google"`, `GEMINI_API_KEY` the same way.
  - A test pins `profile.md`'s sha256. Editing the prompt fails that test until `PROMPT_VERSION` is bumped and the cassettes are re-recorded.
- **Status bar (Chunk 15):**
  - The module isn't on screen yet. This desktop's bar is omarchy-shell (no Waybar installed); the entry to add to `~/.config/omarchy/shell.json` is in `docs/waybar.md`.
  - A dry run sends no notifications, so during one the bar and its tooltip are the only visible sign of what Warden would have done.
  - `status --json` `names` maps off-task, frozen and struck keys to display names. Chunk 14's override UI can use it to list blocked apps.
- **LLM:**
  - `chat()` is async and needs `prompt_version=` and `kind="judge"` or `"chat"`.
  - **The default is `claude-code`** (`llm/claude_code.py`): Claude Haiku at low effort through `claude -p`, on the user's own Claude Code login, so no API key and no GPU (qwen3:8b ran the fans flat out during study sessions). A judge wake is one `claude -p` with `python -m warden.mcp` as its only MCP server (`warden/mcp.py`); Claude Code runs the tool loop and every call comes back over a per-wake Unix socket to the same `Harness` (`Backend.agent_runner`). Chat calls (desk, profile, persona) are one `claude -p --json-schema` each. Every run: no built-in tools, no other MCP server, no user settings/hooks/skills, Warden's system prompt, prompt on stdin, `ANTHROPIC_API_KEY` stripped. It uses the subscription's usage limit; when that runs out, wakes fail open.
  - **qwen3:8b is the fallback** (`[llm] fallback = "ollama"`, `llm/fallback.py`): asked only when Claude Code gives no answer (out of usage, logged out, not installed, a timeout), never for an answer that was merely unusable. A judge wake Claude Code couldn't run goes to qwen's turn-by-turn loop (`ChatLoopRunner`) through the same harness. Ollama isn't started by Warden: with no `ollama serve`, the fallback fails at once and Warden fails open. `fallback = ""` turns it off; `warden-eval` never uses it (it measures the backend asked for). Ollama can also be the main backend (`backend = "ollama"`). The cloud default is `claude-opus-5-5`.
  - **Stopping Warden stops the models** (`Backend.release()`, called by `Daemon._quiet_models` when a session ends and when the daemon stops): every `claude -p` still running is killed with its MCP server (each runs in its own process group), the wakes' sockets and `$XDG_RUNTIME_DIR/warden/claude-code` are removed, and qwen is unloaded from the GPU (`keep_alive: 0`) if Warden used it. `--no-session-persistence` means Claude Code keeps no transcript of Warden's prompts. Under systemd the service's cgroup is killed on stop as well.
  - The judge budget was measured in Chunk 13 on qwen3:8b (~6 s per call), so the defaults are 10 s per call and 15 s per wake. A claude-code wake takes ~2.3 s (p50).
  - The `ollama` systemd unit is inactive. Only `backend = "ollama"` needs it.
- **Triggers (from Checkpoint C):**
  - The `new_app` rate was fine: 2 in 2 minutes, both real launches.
  - Background helpers (`wl-copy`, `udiskie`, `herdr`, `omarchy-hyprland-monitor-watch`) are settled by `[agent] background_apps` without a model call; browsers and terminals by rule too.
  - The `tab_change` detail carries the first report's title, which is often the loading placeholder ("youtube.com"). Read `Daemon` `tab_now` for the current title.
  - Focus on a terminal hosting several programs stays on the terminal.
- **Extension:** the double-connect bug is fixed (Wave 6). Chromium doesn't always report losing focus. With a focus adapter that no longer matters (`apptable.tab_in_front`); without one (GNOME/KDE on Wayland), only the extension's word is available. Why Chromium misses it on Hyprland is not investigated.
- **Portability (Chunk 17), still open:**
  - On a plain login, a window manager missing from `groups.DESKTOPS` leaves that session unsensed (fail open).
  - Flatpak apps are named `bwrap`, after their top process.
  - On Xfce without app scopes, the panel's subtree probably holds every app it launched (not run).
  - On a plain Sway login the service needs `SWAYSOCK` imported into the user manager, and a restart after Sway restarts (`docs/portability.md`).
  - GNOME and KDE (X11 and Wayland) are ✓\* in the table: reasoned, not run.
- **Explain and summary (Chunk 18):** nothing writes `source="memory"` yet, so explain's "from memory" never appears. Check the summary's numbers against what the user remembers once real sessions log verdicts.
- **Claude Code backend, things to watch:**
  - When the subscription's usage limit runs out, judge wakes fail open (or go to qwen if `ollama serve` is running). `warden status`, the bar (`nomodel` / `fallback`) and doctor now show it; the journal logs `llm fallback: ...` / `agent wake ... stopped: claude-code: ...`.
  - The service finds `claude` through the user manager's PATH (mise's command-wrappers). If that changes, set `[llm.claude_code] command` to the full path; `warden doctor` says which binary it uses.
  - The prompt reaches Anthropic under the user's consumer account. claude.ai's "Help improve Claude" setting governs whether it may be used for training.
  - Tests use a stand-in `claude` (`tests/test_claude_code.py`) that drives the real `python -m warden.mcp`; Warden kills it at any moment, so it writes its log atomically.
- **Strikes and the ladder:**
  - Strikes are counted per `app_id`, and a relaunch gets a new id.
  - A service stop thaws and ends the thawed keys' episodes, but keeps their strikes.
- **Known risks, not yet fixed** (the README's "Known limitations"; the original review is `docs/archive/overview-2026-12-03.md` §5): suspend/resume counts sleep as off-task time; a pid can be reused before SIGKILL/SIGCONT; one sequential action worker lets an `ask_user` block a thaw for ~65 s; `test_real_sigstop_and_sigcont_of_a_dummy` is flaky in the full suite (also on `main` before Chunk 13). The `test_procs` Ctrl-C flake is fixed (Wave 6).

## Next
Chunks 1–21 and the polish batch are done. What's left is the user's part, dogfooding, the window's decoration and shipping (Dec 30–Jan 1).

1. **The user:**
   - Try the window: `cd ~/Projects/warden/gui && npm start` (built already). It talks to the real daemon: Start begins a real (dry-run) session, and Start's profile and Override ask Claude Code.
   - Reload the extension in `chrome://extensions` (double-connect fix).
   - Decide for the README: a license (none yet), the demo video, and whether one labelled Haiku live-run table beside the reproducible qwen3:8b numbers is how Haiku's results should be shown.
   - Real study sessions under `warden start` in dry run, then read them with `warden summary` and `warden explain`.
   - Label 150–300 judge cases: `uv run warden-eval candidates`, then the window's Labels tab (or edit the file), then "Move labelled cases to judge.jsonl". This is the plan's "half the grade".
   - Add the override keybind (`docs/override.md`) and the bar entry (`docs/waybar.md`, now with `nomodel`/`fallback` CSS).
   - Check the "Help improve Claude" setting.
2. **Dogfooding and tuning (Dec 25–29):**
   - From real traces, tune the thresholds, then decide with the user when to set `dry_run = false`. Freeze and close have never acted on a real session.
   - Check `warden summary`'s numbers against what the user remembers.
3. **The window:** the study-notebook redesign is merged (colour came with it; no mascot yet). Restart the service so the daemon serves the notebook, and look at the dev panel on screen (only tested in jsdom). Open items:
   - A distraction's Explain button guesses its time with `explain()` calls, because `summary.Distraction` has no time; a `first_off_ts` field would remove the lookups.
   - No desktop entry or Hyprland window rule yet.
   - On Wayland, the window's app_id is Electron's default.
4. **Ship:** the demo video, and the README's last decisions above.

## Orchestrator lessons
- Never `cd` into a worktree at the top level of a command; use subshells or `git -C`.
- `pkill -f <pattern>` matches the calling shell's own command line too; kill by PID instead.
- Unix socket paths are capped at 108 bytes, and this session's scratchpad path is long, so keep live-test socket paths short.
- Tests keep the real `XDG_RUNTIME_DIR` (for `systemctl --user`). `tests/conftest.py` therefore points the freeze ledger at a temp file, and every daemon test passes its own socket path.
- The user's tmux uses `base-index 1` and prefix `Ctrl-Space` (`Ctrl-b` also works). Address windows and panes by name or id, not by number.
- To test `wave.sh` without touching the user's tmux, run it in a scratch clone with `TMUX_TMPDIR` set to a short `mktemp -d` path (the socket path limit again) and `WARDEN_CLAUDE` set to a stub.
- Async tests that wait on the store must poll (it writes from a worker thread); `sleep(0)` loops were flaky under load.
- **`wave.sh` from an orchestrator session works:** in Wave 4 both agents started cleanly, with no trust prompt and none of the orchestrator's `CLAUDE*` variables.
- **Watching a wave:**
  - One background until-loop per chunk, polling every 60 s, ends when `git rev-list --count main..chunk-<N>` is at least 1 and the worktree is clean.
  - The same loop can also report an agent whose `claude` process (a child of the pane's PID) exits first, and a pane whose content stays unchanged for 3 polls, which usually means a question.
- **Claude Code panes have no scrollback:** they run in the alternate screen (`#{history_size}` is 0), so `tmux capture-pane` shows only the visible rows (25 in a 3-pane tile). Read an agent's whole final message from its transcript instead: `jq -r 'select(.type=="assistant") | .message.content[]? | select(.type=="text") | .text' ~/.claude/projects/-home-suraset-Projects-warden-chunk-<N>/*.jsonl | tail -c 6000`.
- **Parallel chunks share `cli.py` and `daemon.py`:** expect real conflicts there as well as in `docs/log.md`. Before running the suite on the merge, check that no test from the first chunk now goes through a code path the second one changed (e.g. `warden start` now calls a model unless given `--no-profile`).
- **Tuning a prompt on qwen3:8b:** one sentence can flip unrelated decisions. Keep the last good prompt in the scratchpad, change one thing, rerun every persona, and revert if anything gets worse. Few-shot examples written as pseudo-calls made the model write its decisions as text.
- **Telling an agent something mid-wave:** `tmux load-buffer` a file, `paste-buffer -p -d -t <pane>`, wait 2 s, then `send-keys Enter`. A watcher that waits for the pane to stay unchanged for 3 polls fires when the agent finishes a turn; one that waits for the branch head to move fires early on a rebase.
- **`git merge -F -` doesn't read stdin** (`git commit -F -` does): write the merge message to a scratch file and pass its path.
- **Driving `claude -p` from Warden or a spike:** `--setting-sources project` run from an empty directory, plus `--tools ""`, `--strict-mcp-config` and `--system-prompt`, gives a clean, fast run on the user's login. `--bare` would skip more, but it accepts only `ANTHROPIC_API_KEY`, never the subscription.
- **Conflicted merges:** `git commit --no-edit` keeps git's `# Conflicts:` comment lines in the message. Commit with `-F <message> --cleanup=strip` and say in the message how each conflict was resolved.
- **Nested X servers: never `Xvfb -displayfd`, and never a low display number.** On this machine Hyprland's lock file names a live pid, but its sockets are `X0` and `X0_` with no abstract socket, so `-displayfd` picked `:0`, and Xvfb unlinked Hyprland's `/tmp/.X11-unix/X0` before binding its own. Give every nested X server an explicit high number (`:71`) after checking that `/tmp/.X71-lock` and `/tmp/.X11-unix/X71` don't exist. If `DISPLAY=:0 xprop -root` says "unable to open display" while `Xwayland` runs, check `ss -xlp | grep X11-unix` for a listener on a path that no longer exists.
- **The X lock file's pid is zero-padded** (`0000001323`): `ps -p $(cat /tmp/.X0-lock)` misreads it. Use `$((10#$(tr -d ' ' < /tmp/.X0-lock)))`.
- **In-process subagents (the Agent tool) worked well for a wave:** give each one an absolute worktree path, tell it to start every command with `cd <worktree> &&` and never to edit the main checkout (the live service's editable install), and have each end with DONE or BLOCKED plus a report. They can't be watched live; their report is all you see, so ask for exact live-run results.
- **The user's 5-hour usage limit stops subagents mid-task:** they keep their work in their worktrees. Check what they wrote for anything odd, then resume each with SendMessage after the reset instead of starting new ones.
- **Electron screenshots without the desktop:** Electron's headless platform (`--ozone-platform=headless`) captured empty 87-byte PNGs. Use `gui/scripts/screenshot.sh` (Xvfb on a free display 219–239, `--ozone-platform=x11 --disable-gpu`), and unset `WAYLAND_DISPLAY` and `ELECTRON_OZONE_PLATFORM_HINT` so nothing opens on the user's Hyprland.
- **Electron 45 downloads its binary on first use** (to `~/.cache/electron`), not at `npm ci`. npm 12 blocks dependencies' install scripts by default, but Electron no longer needs one.
- **A process's name comes from `comm`,** which psutil reads, and Electron resets it after a symlinked start. Set `process.title` in the main process instead.
- **A live test daemon beside the real service:** point `XDG_RUNTIME_DIR`, `XDG_CONFIG_HOME` and `XDG_DATA_HOME` at one short private dir, set its own browser port, and use `[llm] backend = "replay"` with `fallback = ""`. The daemon thaws leftovers from the ledger in `$XDG_RUNTIME_DIR/warden/` when it stops, so a shared runtime dir would touch the real service's ledger. In dry run it needs no session bus.
