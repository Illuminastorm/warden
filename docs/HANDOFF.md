# Warden: handoff (2026-12-03, after Wave 3, before Checkpoint C)

Repo: `~/Projects/warden`, branch `main`. Plan: `docs/BUILD_PLAN.md` (chunks) and `docs/BUILD_RUNBOOK.md` (waves and orchestrator ground rules). Agent rules are in `AGENTS.md`; `CLAUDE.md` is a symlink to it. Build log: `docs/log.md`. Left uncommitted on purpose (not Wave 3's): the runbook's tmux section and `scripts/wave.sh`.

## Done
- **Waves 0–2 and Checkpoints A–B:** see `docs/log.md`. Tag `models-v1` is `c0f30d7`. Fixtures: `idle`, `browser`, `terminal_app` and `game` (Geometry Dash under Proton, AppId 322170).
- **Wave 3, run by the orchestrator itself as a sequential chain. Suite: 852 passed, 3 skipped. `models.py` is unchanged.**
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

## Checkpoint C (the user, next)
```bash
uv tool install -e .                                     # puts `warden` in ~/.local/bin
systemctl --user link "$PWD/packaging/warden.service"
systemctl --user daemon-reload && systemctl --user enable --now warden
warden doctor        # daemon running? focus: hyprland in both lines? extension connected?
warden start "test session" 10m
# use the desktop: launch the game for a minute, switch windows, switch tabs
warden status
warden stop
sqlite3 ~/.local/share/warden/warden.db "select kind, app_id, ts from triggers order by ts desc limit 20;"
warden record        # keep it as a replay fixture once you've read it
```
- Stop `python -m warden.browser` first: the daemon owns port 8765 now.
- **Expect** `session_start`, `new_app` for the game, `focus_change`, `tab_change`, maybe `spike` and `periodic`. **No actions:** nothing produces verdicts until Chunk 13.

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
- **Triggers:**
  - `new_app` fires for every program run from a terminal that lives past a tick. Watch the rate in Checkpoint C.
  - Focus on a terminal hosting several programs stays on the terminal.
- **Strikes and the ladder:**
  - Strikes are counted per `app_id`, and a relaunch gets a new id.
  - A service stop thaws and ends the thawed keys' episodes, but keeps their strikes.
- **Chunk 14:** the user can still end a session with `warden stop` (it is logged). Override friction belongs to Chunk 14.
- **Chunk 15:** `waybar()` and `format_status()` live in `cli.py`. Polish them, or move them to `status.py`.

## Next
Checkpoint C, then Wave 4 per the runbook: Chunks 12 and 15 in parallel, then stop. Chunk 13 is done interactively with the user.

## Orchestrator lessons
- Never `cd` into a worktree at the top level of a command; use subshells or `git -C`.
- `pkill -f <pattern>` matches the calling shell's own command line too; kill by PID instead.
- Unix socket paths are capped at 108 bytes, and this session's scratchpad path is long, so keep live-test socket paths short.
- Tests keep the real `XDG_RUNTIME_DIR` (for `systemctl --user`). `tests/conftest.py` therefore points the freeze ledger at a temp file, and every daemon test passes its own socket path.
- Async tests that wait on the store must poll (it writes from a worker thread); `sleep(0)` loops were flaky under load.
