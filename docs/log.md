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

## 2026-12-02 · Chunk 7: policy engine
- Built: pure `policy.step(state, verdicts, triggers, now, *, config, games, present, since)`: 20 s grace → notify → warn (60 s / 2nd offence) → freeze (2 min / 3rd offence) → close (confirmed games, or the 4th offence); passes suppress all but `thaw`; `unsure` → one `ask_user`, never punished; 35 table-driven fake-clock tests, 100% branch coverage of policy.py; 109 tests green.
- Decided: a strike is an off-task episode that outlasts the grace period, counted when the grace ends; sending each rung once needs `since` (the previous step's `now`), since `SessionState` has no per-app ladder progress; triggers don't change the result; a frozen app stays frozen while out of sight and is thawed once nothing justifies the freeze; web (`scope="domain"`) keys get `redirect_tab` instead of freeze/close.
- Next: the user decides on a `SessionState` field for per-app ladder progress (it would replace `since`); the daemon/agent loop passes `games`, `present`, `since` and fills `tab_id` on `redirect_tab`.
