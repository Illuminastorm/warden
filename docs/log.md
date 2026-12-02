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

## 2026-12-02 · Chunk 5: Store and recording
- Built: `store.py`: `Store(path=None)` on SQLite at `$XDG_DATA_HOME/warden/warden.db` (WAL, one locked connection per Store, schema version checked); `log_*` for sessions, snapshots, adapter events, triggers, verdicts, actions, overrides and agent traces; readers that give back equal models by session and `since`/`until`; `record_session(dir)` writes `session.json` + `snapshots.jsonl` + `events.jsonl`, and `load_recording(dir)` reads them with no database. 30 store tests, 104 in the suite.
- Decided: each table keeps the whole record as JSON beside a few query columns (`triggers` has `kind`, `app_id`, `ts` for Checkpoint C); rows need their session logged first; adapter events are `{kind, ts, data}`; overrides and traces use store-owned models (`OverrideRecord`, `Trace`) until Chunks 13 and 14 settle them; a recording replays from the first `SessionState` logged.
- Next: Chunk 6 logs from the daemon (through `asyncio.to_thread`) and wires `warden record` to `record_session`; Wave 2 names the event kinds for focus events and `BrowserTab`.
