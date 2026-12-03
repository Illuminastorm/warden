# Warden: handoff (2026-12-03, after Checkpoint C, before Wave 4)

Repo: `~/Projects/warden`, branch `main`. Plan: `docs/BUILD_PLAN.md` (chunks) and `docs/BUILD_RUNBOOK.md` (waves and orchestrator ground rules). Agent rules are in `AGENTS.md`; `CLAUDE.md` is a symlink to it. Build log: `docs/log.md`. `scripts/wave.sh` runs a wave's agents side by side in tmux; the runbook's last section explains it.

## Done
- **Waves 0–2 and Checkpoints A–B:** see `docs/log.md`. Tag `models-v1` is `c0f30d7`. Fixtures: `idle`, `browser`, `terminal_app` and `game` (Geometry Dash under Proton, AppId 322170).
- **Wave 3, run by the orchestrator itself as a sequential chain. Suite after Checkpoint C: 859 passed, 3 skipped. `models.py` is unchanged.**
  - **Chunk 4 (`27ebb9f`).** `redact.py`, plus `apptable.py` with `build`, `smooth`, `diff`, `tab_trigger`, `to_prompt` and `focused_app`.
    - `diff` compares *smoothed* tables. The smoothing is an EMA with τ = 5 s and readings capped at 100. A spike is a threshold crossing at 60% CPU or 40% GPU.
    - A terminal window showing exactly one program counts as that program, which on this desktop is foot → claude.
    - `tab_change` uses the domain as its `app_id`.
  - **Chunk 6 (`a461b39`).** `control.py` (JSON-lines socket), `daemon.py`, `cli.py` (`warden daemon|start|stop|status|doctor|record|thaw-all`) and `packaging/warden.service`.
    - Nothing is sensed between sessions.
    - Snapshots are logged when something changes, otherwise every 10 s.
    - `warden stop` is logged as an `end_session` override.
    - A restarted daemon resumes the open session.
  - **Chunk 8 (`1b6f49a`).** `actuators.py`: the `execute` guards (gone → protected → stale verdict), then notify, ask, freeze (scope freezer or SIGSTOP), thaw, close, redirect, plus a freeze ledger and `thaw_all`.
    - The daemon steps the policy every tick, carries out its actions in order and thaws on session end and service stop.
    - A dry run runs every check and touches nothing, notifications included.
  - New config sections: `[triggers]`, `[daemon]` and `[actions]`.
  - Live smoke tests passed on Hyprland against a scratch DB. The real freeze/thaw/close tests run on a `systemd-run --user --scope sleep 600` dummy.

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
- **LLM:**
  - `chat()` is async and needs `prompt_version=` and `kind="judge"` or `"chat"`.
  - The default is Ollama `qwen3:8b`, which still needs pulling; the cloud default is `claude-opus-5-5`.
  - The 3 s judge budget is still untested: `WARDEN_LLM_SMOKE=ollama|cloud uv run pytest tests/test_llm.py`.
  - The `--record` flag still exists only as `make_backend(cfg, record=True)`. Add it when the agent first calls a model.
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
- **Chunk 15:** `waybar()` and `format_status()` live in `cli.py`. Polish them, or move them to `status.py`.

## Next
Wave 4 per the runbook: Chunks 12 and 15 in parallel, then stop. Chunk 13 is done interactively with the user.
- **Watching the agents:** the user runs `scripts/wave.sh 12 15` from the repo. This gives each chunk a worktree (`../warden-chunk-<N>`, branch `chunk-<N>`) and an interactive `claude` pane, tiled with an orchestrator pane in tmux session `warden-wave`.
- **Merging:** when both panes say `DONE`, merge as usual: one branch at a time, with the models-v1 check and the full suite after each. Expect a conflict in `docs/log.md`, since both agents append to it; keep both entries. Then remove the worktrees.

## Orchestrator lessons
- Never `cd` into a worktree at the top level of a command; use subshells or `git -C`.
- `pkill -f <pattern>` matches the calling shell's own command line too; kill by PID instead.
- Unix socket paths are capped at 108 bytes, and this session's scratchpad path is long, so keep live-test socket paths short.
- Tests keep the real `XDG_RUNTIME_DIR` (for `systemctl --user`). `tests/conftest.py` therefore points the freeze ledger at a temp file, and every daemon test passes its own socket path.
- The user's tmux uses `base-index 1` and prefix `Ctrl-Space` (`Ctrl-b` also works). Address windows and panes by name or id, not by number.
- To test `wave.sh` without touching the user's tmux, run it in a scratch clone with `TMUX_TMPDIR` set to a short `mktemp -d` path (the socket path limit again) and `WARDEN_CLAUDE` set to a stub.
- Async tests that wait on the store must poll (it writes from a worker thread); `sleep(0)` loops were flaky under load.
