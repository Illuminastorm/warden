# Build log

Per chunk: a `## date · chunk` heading, then three lines: built, decided, next.

## 2026-12-02 · Wave 0 (foundation)
- Built: uv project on Python 3.12, the §1.2 layout as empty modules, AGENTS.md (CLAUDE.md → AGENTS.md), `models.py` exactly as §1.3, `config.py` (TOML; `dry_run = true`; ladder 20/60/120 s, strikes 2/3/4); 53 tests green.
- Decided: config is strict (unknown keys and wrong types are errors); tests point XDG config/data/state/cache at temp dirs; ruff skips Markdown, since ruff 0.17 rewrites Python blocks inside docs.
- Next: the user reviews `models.py` before it freezes, then Wave 1 (Chunks 1, 5, 7, 11).

## 2026-12-02 · Wave 0 review: models.py frozen
- Built: `WardenModel` base (`extra="forbid"`) under every model; `SessionState.frozen` serializes sorted; `Trigger.detail` is `dict[str, Any]`; `Verdict.ts`; `"session_start"` trigger; `SessionState` collections default to empty. §1.3 mirrors the code; 73 tests green.
- Decided: `models.py` is frozen at git tag `models-v1`; replay keys hash canonical JSON with `sort_keys=True` (Chunk 11 note).
- Next: Wave 1 (Chunks 1, 5, 7, 11).

## 2026-12-02 · Chunk 1: Process snapshot
- Built: `sensors/procs.py`: `snapshot()` / `ProcSampler` (the user's processes as `ProcInfo`; primed `cpu_pct`, cgroup, `steam_app_id` from environ or `SteamLaunch AppId=`), `scrub()`, `record_fixture()` / `load_fixture()`, `format_table()`, and `python -m warden.sensors.procs [--record PATH] [--interval S]`; 94 tests, 168 in all.
- Decided: a process is the user's only if its real and effective UID match (setuid helpers like fusermount3 are out); pids are pre-filtered by `/proc/<pid>` owner, so other users' processes are never opened (~60 ms per snapshot here); `cpu_pct` is per core, as in `top`; non-UTF-8 text becomes U+FFFD; fixtures hold `ts` + `procs`, with home as `~` and cmdlines cut to exe, 3 args and game markers, secret-looking args redacted.
- Next: Checkpoint A records the idle, browser, terminal_app and game fixtures; Wave 2 (Chunks 2, 3) builds on them.
