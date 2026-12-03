# Warden: handoff (2026-12-03, after Wave 4, before Chunk 13)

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

## Checkpoint C (done, 2026-12-03)
- **Setup:** the unit is installed with `systemctl --user link` and is enabled and running, with `ExecStopPost=warden thaw-all`. It runs the editable install (`uv tool install -e .`) of this repo, so after a merge, `systemctl --user restart warden` puts the new code live. Restarting resumes an open session. `warden doctor` is all OK: focus is hyprland, the amdgpu fdinfo works, the NVIDIA GPU is left asleep and the extension is connected.
- **Session:** a 2-minute dry-run session went terminal → the Warden options page → YouTube (search, then a video) → Steam → Geometry Dash → terminal → game → game quit → Chromium → terminal. It is now the replay fixture `tests/fixtures/sessions/checkpoint_c/`; the only edit was the terminal title's user and host, changed to `user@host`.
- **Triggers:** 1 `session_start`, 12 `focus_change`, 1 `tab_change` (`www.youtube.com`; later page changes on the same domain don't re-fire), and 2 `new_app` (Steam, and the game with `game_likely` and `steam_app_id=322170`). There were 4 CPU `spike`s: Chromium ×2, Steam and the game. No actions, as expected.
- **Replay:** `tests/test_recording_checkpoint_c.py` checks that replaying the logged snapshots reproduces the live trigger log exactly, spikes aside. Spikes come from the same apps but can fall on other snapshots, because unchanged tables are only logged every 10 s.
- **Short sessions:** two other sessions were started and stopped within a second. They have no snapshots and are not fixtures.

## Open notes for later chunks
- **Chunk 13 hooks:**
  - `Daemon.add_verdict(verdict)` feeds the next `policy.step`.
  - The agent wakes from `Daemon._dispatch(session, triggers)`.
  - `to_prompt(table)` is the table the model reads, and `execute(...)` is the only way to act.
  - `ActionResult.refused` tells the harness why an action was refused.
  - **Cheap path:** `state.task` now holds the profile the user accepted. `match_app(profile, name)` and `match_domain(profile, domain)` return `"on"`, `"off"` or None; the most specific domain wins, and a tie counts as on. Keywords are hints for the agent only, since titles are untrusted.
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
  - The daemon's `--record` flag still exists only as `make_backend(cfg, record=True)`. Add it when the agent first calls a model. (`evals/profiles.py` has its own `--record`.)
- **Triggers (from Checkpoint C):**
  - The `new_app` rate was fine: 2 in 2 minutes, both real launches.
  - Background helpers count as apps: `wl-copy` (one per clipboard copy, lingering until the next), `udiskie`, `herdr` and `omarchy-hyprland-monitor-watch`. Each new `wl-copy` will fire `new_app`. Chunk 13 should let the judge treat these as background, or skip them, without a model call.
  - Chromium spiked twice in 2 minutes (a YouTube load, and returning to a playing video). If spikes wake the agent, give them a per-app cooldown.
  - The `tab_change` detail carries the first report's title, which is often the loading placeholder ("youtube.com"). Read `Daemon` `tab_now` for the current title.
  - Focus on a terminal hosting several programs stays on the terminal.
- **Extension bug, found in Checkpoint C:** `connect()` in `extension/background.js` checks `ws` before `await settings()` but sets it after. Two calls that overlap, such as the top-level `connect()` plus `onInstalled`, or the options page's status poll, both open a socket, and the first is left orphaned. Doctor then shows "extension connected (2)".
  - Harmless for now: redirects go to the socket that reported the tab, which is the live one.
  - Fix: set a `connecting` flag synchronously before the `await`.
- **Strikes and the ladder:**
  - Strikes are counted per `app_id`, and a relaunch gets a new id.
  - A service stop thaws and ends the thawed keys' episodes, but keeps their strikes.
- **Chunk 14:** the user can still end a session with `warden stop` (it is logged). Override friction belongs to Chunk 14.

## Next
Chunk 13 (the agent loop), done interactively with the user: one agent, no subagents. Write the system prompt together, look at tool traces from replayed sessions, and let the user set the harness limits. Then Wave 5 per the runbook: Chunk 14 interactively, and Chunk 16 as a subagent.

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
