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

## 2026-12-02 · Chunk 11: LLM backends
- Built: `warden.llm`: async `Backend.chat(messages, tools, schema, *, prompt_version, kind) -> Response` (text, tool calls, parsed `data`); Ollama and cloud (Anthropic Messages API, key from `ANTHROPIC_API_KEY`) over httpx; replay from cassettes, record mode, a scripted fake; `[llm]` config; 127 tests, a real-model smoke test behind `WARDEN_LLM_SMOKE`.
- Decided: 3 s judge / 15 s chat per attempt, one retry on timeout, network error or 408/409/429/5xx, then an `LLMError` callers fail open on; replay key = sha256 of the request's canonical JSON (prompt_version in, model out), so cassettes are found by content; every backend demands each tool call answered before the conversation moves on; cloud defaults: `claude-opus-5-5`, effort low, refusal fallbacks on.
- Next: run the smoke test on the real backends and check the 3 s judge budget holds; Chunks 12–13 build prompts on `chat()` and record cassettes with `make_backend(cfg, record=True)`.
