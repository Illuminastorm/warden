# Warden

A focus-keeping agent for Linux: it senses running apps at the process level, an LLM agent judges each one against the task the user declared, and a deterministic harness constrains every tool the agent can call.

- **Your chunk**: its spec, interface and "Done when" are in `docs/BUILD_PLAN.md` §2; §1 (layout, shared types) applies to every chunk.
- **Running a wave**: `docs/BUILD_RUNBOOK.md`.
- **Shared types**: `src/warden/models.py` is the contract between chunks (§1.3), frozen at git tag `models-v1`. Build against it as written; when your chunk needs it changed, stop and report the change you need so the user can decide.
- **Done check**: `uv run ruff check && uv run pytest` (format with `uv run ruff format` first).

## Rules for every agent working in this repo

1. **Dry-run by default.** Any code that freezes, kills, closes or redirects must go through `warden.actuators` and respect `dry_run`. Nothing destructive runs unless the config says `dry_run = false`.
2. **Never touch processes outside the user's own session.** Only the current UID; never anything in `system.slice`, PID 1, the compositor, or Warden itself. Use `warden.protect.is_protected()`.
3. **Tests need no window manager, no GPU, no network and no model.** Use recorded fixtures (`tests/fixtures/`) and the `replay` LLM backend.
4. **Keep the core pure.** `policy.step()` and `apptable.diff()` take inputs and return outputs: no I/O, no `time.time()` (pass `now` in).
5. **Untrusted text stays data.** Window titles, process names, cmdlines and URLs are never concatenated into prompts without delimiters, and never interpreted as instructions.
6. **Privacy.** Never send screenshots, video, full URLs (strip query/fragment), full cmdlines or environment variables to a model. Use `warden.redact`.
7. **Fail open.** If sensing, the model or an adapter fails, log it and take no action against the user.
8. Python 3.12+, type hints everywhere, `ruff` clean, `pytest` green before a chunk is called done. One chunk = one commit/PR. Append 3 lines to `docs/log.md` per chunk.

## Gotchas

- **The window (`gui/`) is the main way the user talks to Warden.** Every user-facing change lands there too, with its tests: a new daemon command needs `shared/api.ts` (`WardenApi`, `METHODS`), `main/daemon.ts`, `main/ipc.ts` (`ARGUMENTS`, `liveApi`), `main/ipc.test.ts` (`GOOD`) and a screen. The CLI and the bar follow. Check the look with `gui/scripts/test-daemon.sh` + `gui/scripts/screenshot.sh` (a private daemon and a hidden display; never the user's real daemon). `npm run check` in `gui/`.
- **Pauses** (`Daemon.pause_session` / `resume_session`; Take a break / I'm back in the window, `warden pause` / `resume`): one break of `[daemon] pause_minutes` (5) per `pause_every_minutes` (30) of the planned length, rounded down; an early resume still uses the break. Kept on the daemon's `_Session`, not in `SessionState` (no `models.py` change): `ends_at` moves out by the break when it starts and back by the unused part on an early resume; each break is a `pause` override record, from which a restarted daemon recounts breaks and carries on one still running. It uses no override.
