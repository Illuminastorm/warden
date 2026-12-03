# Warden: handoff (2026-12-03, after Chunk 13, before Wave 5)

Repo: `~/Projects/warden`, branch `main`. Plan: `docs/BUILD_PLAN.md` (chunks) and `docs/BUILD_RUNBOOK.md` (waves and orchestrator ground rules). Agent rules are in `AGENTS.md`; `CLAUDE.md` is a symlink to it. Build log: `docs/log.md`. `scripts/wave.sh` runs a wave's agents side by side in tmux; the runbook's last section explains it.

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

## Checkpoint C (done, 2026-12-03)
- **Setup:** the unit is installed with `systemctl --user link` and is enabled and running, with `ExecStopPost=warden thaw-all`. It runs the editable install (`uv tool install -e .`) of this repo, so after a merge, `systemctl --user restart warden` puts the new code live. Restarting resumes an open session. `warden doctor` is all OK: focus is hyprland, the amdgpu fdinfo works, the NVIDIA GPU is left asleep and the extension is connected.
- **Session:** a 2-minute dry-run session went terminal → the Warden options page → YouTube (search, then a video) → Steam → Geometry Dash → terminal → game → game quit → Chromium → terminal. It is now the replay fixture `tests/fixtures/sessions/checkpoint_c/`; the only edit was the terminal title's user and host, changed to `user@host`.
- **Triggers:** 1 `session_start`, 12 `focus_change`, 1 `tab_change` (`www.youtube.com`; later page changes on the same domain don't re-fire), and 2 `new_app` (Steam, and the game with `game_likely` and `steam_app_id=322170`). There were 4 CPU `spike`s: Chromium ×2, Steam and the game. No actions, as expected.
- **Replay:** `tests/test_recording_checkpoint_c.py` checks that replaying the logged snapshots reproduces the live trigger log exactly, spikes aside. Spikes come from the same apps but can fall on other snapshots, because unchanged tables are only logged every 10 s.
- **Short sessions:** two other sessions were started and stopped within a second. They have no snapshots and are not fixtures.

## Open notes for later chunks
- **For Chunk 14 (override):** `SessionState` already has `passes: list[Pass]`, `overrides_used` and `overrides_max` (3). `policy.step` excuses a key with a pass in force and thaws it if frozen, so granting a pass is enough to thaw; `pass_expired` triggers are emitted by `diff`. `warden stop` currently ends a session and logs it as an override. `status --json` `names` lists blocked apps. `OverrideRecord` and `Trace` live in `store.py` (moving them into `models.py` needs the user's approval).
- **For Chunk 16 (evals):** `Agent.handle(trigger, scene)` is the unit to evaluate; `Agent.cheap(...)` alone gives the rules-only baseline. `evals/replay_agent.py` drives a recording through the agent; `evals/profiles.py` shows the cassette pattern (`make_backend(cfg, record=True)`, replay offline). Traces carry tool calls and latency.
- **Task profiles (Chunk 12):**
  - **The 10 eval cassettes are hand-written** (`"model": "scripted"`): no model was reachable when the chunk was built. They show that the pipeline and the clean-up work. They don't show that a model writes sensible profiles. To grade a real model: `ollama pull qwen3:8b`, then `uv run python evals/profiles.py --backend ollama --record -v`, and read the 10 profiles.
  - Until `qwen3:8b` is pulled, `warden start` prints "couldn't compile a task profile" and starts with an empty profile. `--no-profile` skips the attempt.
  - The CLI compiles the profile in the user's shell, not the daemon. With `backend = "cloud"`, `ANTHROPIC_API_KEY` must be set in the shell that runs `warden start`. With `backend = "google"` (Gemini, for machines too slow for a local model), `GEMINI_API_KEY` must be set the same way.
  - A test pins `profile.md`'s sha256. Editing the prompt fails that test until `PROMPT_VERSION` is bumped and the cassettes are re-recorded.
- **Status bar (Chunk 15):**
  - The module isn't on screen yet. This desktop's bar is omarchy-shell (no Waybar installed); the entry to add to `~/.config/omarchy/shell.json` is in `docs/waybar.md`.
  - A dry run sends no notifications, so during one the bar and its tooltip are the only visible sign of what Warden would have done.
  - `status --json` `names` maps off-task, frozen and struck keys to display names. Chunk 14's override UI can use it to list blocked apps.
- **LLM:**
  - `chat()` is async and needs `prompt_version=` and `kind="judge"` or `"chat"`.
  - The default is Ollama `qwen3:8b`, which still needs pulling; the cloud default is `claude-opus-5-5`.
  - The judge budget was measured in Chunk 13: qwen3:8b needs ~6 s per call on this 6 GB GPU, so the defaults are 10 s per call and 15 s per wake.
  - Ollama isn't a running service here yet: `systemctl enable --now ollama` (or `ollama serve`) before live sessions or real-model evals.
- **Triggers (from Checkpoint C):**
  - The `new_app` rate was fine: 2 in 2 minutes, both real launches.
  - Background helpers (`wl-copy`, `udiskie`, `herdr`, `omarchy-hyprland-monitor-watch`) are settled by `[agent] background_apps` without a model call; browsers and terminals by rule too.
  - The `tab_change` detail carries the first report's title, which is often the loading placeholder ("youtube.com"). Read `Daemon` `tab_now` for the current title.
  - Focus on a terminal hosting several programs stays on the terminal.
- **Extension bug, found in Checkpoint C:** `connect()` in `extension/background.js` checks `ws` before `await settings()` but sets it after. Two calls that overlap, such as the top-level `connect()` plus `onInstalled`, or the options page's status poll, both open a socket, and the first is left orphaned. Doctor then shows "extension connected (2)".
  - Harmless for now: redirects go to the socket that reported the tab, which is the live one.
  - Fix: set a `connecting` flag synchronously before the `await`.
- **Strikes and the ladder:**
  - Strikes are counted per `app_id`, and a relaunch gets a new id.
  - A service stop thaws and ends the thawed keys' episodes, but keeps their strikes.
- **Chunk 14:** the user can still end a session with `warden stop` (it is logged). Override friction belongs to Chunk 14.

- **Known risks, not yet fixed** (see `overview.md` §5): suspend/resume counts sleep as off-task time; a pid can be reused before SIGKILL/SIGCONT; one sequential action worker lets an `ask_user` block a thaw for ~65 s; `test_real_sigstop_and_sigcont_of_a_dummy` is flaky in the full suite (also on `main` before Chunk 13).

## Next
Wave 5 per the runbook: Chunk 14 (override conversation) interactively with the user, and Chunk 16 (eval suite) as a subagent in its own worktree. The user labels the judge dataset.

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
- **Conflicted merges:** `git commit --no-edit` keeps git's `# Conflicts:` comment lines in the message. Commit with `-F <message> --cleanup=strip` and say in the message how each conflict was resolved.
