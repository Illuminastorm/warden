# Warden: handoff (2026-12-02)

Repo: `~/Projects/warden`, branch `main`, clean. Plan: `docs/BUILD_PLAN.md` (chunks) and `docs/BUILD_RUNBOOK.md` (waves and orchestrator ground rules). Agent rules are in `AGENTS.md`; `CLAUDE.md` is a symlink to it. Build log: `docs/log.md`.

## Done
- **Wave 0, foundation:**
  - uv project on Python 3.12, with the §1.2 layout as empty modules.
  - Ruff and pytest are configured, and ruff skips `*.md`, because ruff 0.17 rewrites Python blocks inside docs.
  - `config.py`: TOML at `$XDG_CONFIG_HOME/warden/config.toml`; strict, unknown keys are errors, frozen. It holds `dry_run = true`, `[escalation]` (20/60/120 s; offence counts 2/3/4; `close_games`) and `[llm]`. The docstring example is checked against the defaults by a test.
  - `tests/conftest.py` points the XDG config, data, state and cache folders at temp dirs.
- **`models.py` is frozen at tag `models-v1` (`c6f5820`):**
  - `WardenModel` base with `extra="forbid"`.
  - `SessionState.frozen` serializes as a sorted list.
  - `Trigger.detail` is `dict[str, Any]`.
  - `Verdict.ts` added; `"session_start"` added to the trigger kinds.
  - `SessionState` collections and `overrides_used` default to empty or 0.
  - BUILD_PLAN §1.3 mirrors the code, and the code wins if they ever differ.
- **Docs:**
  - Chunk 6 and Chunk 4 notes: the daemon emits `session_start` after the first snapshot, and apps in that snapshot count as seen.
  - Chunk 11 note: replay keys hash canonical JSON (`sort_keys=True`).
  - Runbook ground rule 1: before merging any branch, run `git diff --quiet models-v1 <branch> -- src/warden/models.py`; a non-zero exit means stop and ask.
- **Wave 1, merged (`b4d7200`):** Chunks 1 (process snapshot, live table, `--record`, fixture scrubbing, fills `steam_app_id`), 5 (SQLite store, `record_session`), 7 (pure `policy.step`, 100% branch coverage) and 11 (async LLM backends: Ollama, Claude, replay, record mode). Suite: **357 passed, 3 skipped**. The `chunk-*` branches are kept and the worktrees removed.

## Waiting on the user
1. **Checkpoint A:** record real fixtures into `tests/fixtures/` (`idle`, `browser`, `terminal_app` and `game.json` via `uv run python -m warden.sensors.procs --record …`), plus the GPU captures `nvidia_pmon.txt` and/or `fdinfo_game.txt`, and `game_cgroup.txt`. Run the privacy grep, then commit. The laptop has an RTX 4050 and a Radeon 680M.
2. **Contract change request from Chunk 7:** add `SessionState.ladder: dict[str, Literal["notify","warn","freeze","close"]] = {}`, or the smaller `last_step: float | None`, so `step()` no longer needs its `since=` workaround. Recommendation: `ladder`. If approved, change it on `main`, update §1.3 and move the tag before Wave 2.

## Open notes for later chunks
- `chat()` is async and needs `prompt_version=` and `kind="judge"` or `"chat"`.
- The default LLM is Ollama `qwen3:8b`, which needs pulling. Cloud is `claude-opus-5-5` at low effort, with refusal fallbacks on (`[llm.cloud] fallbacks`).
- Whether a judge call fits in 3 s is untested: run `WARDEN_LLM_SMOKE=ollama|cloud uv run pytest tests/test_llm.py`.
- `--record` exists only as `make_backend(cfg, record=True)`; Chunk 6 or 16 should add the command-line flag.
- Strikes are counted per `app_id`, and an app gets a new id each launch, so relaunching resets them. Suspend time counts as off-task time.
- `cpu_pct` is per core, like `top`.
- Snapshot logging grows the DB by about 10–20 MB per session; Chunk 6 should pick how often to log.

## Next
Wave 2 per the runbook: Chunk 2 then 3 in one subagent, Chunk 9 (Hyprland focus) and Chunk 10 (extension plus `browser.py`). Each goes in its own worktree from `models-v1` under `.worktrees/`, which is listed in `.git/info/exclude`. Merge with the freeze check, then stop for Checkpoint B.

## Orchestrator lessons
- Never `cd` into a worktree at the top level of a command; use subshells or `git -C`, or the harness moves the session's working directory.
- Four parallel Opus subagents hit the 5-hour usage limit once. If that happens, resume them with SendMessage.
