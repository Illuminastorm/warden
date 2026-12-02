# Warden: handoff (2026-12-02, after Wave 2)

Repo: `~/Projects/warden`, branch `main`, clean. Plan: `docs/BUILD_PLAN.md` (chunks) and `docs/BUILD_RUNBOOK.md` (waves and orchestrator ground rules). Agent rules are in `AGENTS.md`; `CLAUDE.md` is a symlink to it. Build log: `docs/log.md`.

## Done
- **Wave 0, foundation:** uv project on Python 3.12, strict frozen TOML config (`dry_run = true`, `[escalation]`, `[llm]`, and since Wave 2 `[browser]`), and `tests/conftest.py` points the XDG folders at temp dirs.
- **Wave 1 (`b4d7200`):** Chunks 1 (process snapshot), 5 (SQLite store), 7 (pure `policy.step`) and 11 (async LLM backends).
- **Checkpoint A (`b7ddda9`):** the fixtures were re-recorded, because the first four were the same idle desktop taken seconds apart.
  - `idle.json` is the plain desktop.
  - `browser.json` is Chromium on a throwaway profile with 3 public tabs.
  - `terminal_app.json` is `foot -e btop`.
  - `game.json` is Geometry Dash under Proton, AppId 322170. The game's comm is `Main`.
  - `fdinfo_game.txt` is from amdgpu: 3 fds share one client id, and the game was idle when sampled.
  - `game_cgroup.txt` is `app-steam-app322170-…scope`.
  - `nvidia_pmon.txt` has no process rows, because the game ran on the iGPU.
- **Contract change (`c0f30d7`):** `SessionState.ladder: dict[str, Literal["notify","warn","freeze","close"]]` holds the highest rung sent in each open episode. `policy.step()` no longer takes `since=`. §1.3 is updated and **tag `models-v1` now points at `c0f30d7`**.
- **Wave 2, merged at `6bbcc5d`. Suite: 601 passed, 3 skipped.**
  - **Chunk 10 (`e70c8f8`):** an MV3 extension in `extension/` and `BrowserServer` in `browser.py`, on 127.0.0.1:8765.
    - The token goes in a first `hello` message. It is generated into `browser-token` next to config.toml, and the user pastes it into the options page.
    - `send_action` is transport only, so Chunk 8 must gate it on dry-run.
  - **Chunk 9 (`ceb0d58`):** `FocusEvent(pid, title, ts)` is a dataclass in `adapters/base.py`, not in models.
    - The Hyprland adapter waits 1.5 s with no switching, then calls hyprctl once. It reconnects with backoff and gives up quietly after 8 failures.
    - Cancelling `anext(events())` ends the stream, so Chunk 6 must consume it in its own task.
  - **Chunks 2 and 3 (`0bebe97`, `04ea452`):** `group()` is pure. Apps are keyed by `app-*.scope`, and terminal scopes are split by process tree into `pid-<pid>` apps with `own_scope=False`. Chromium helpers left in another scope are pulled back to their app.
    - `is_protected()` re-reads `/proc` at call time and protects whenever in doubt.
    - `GpuSampler` reads DRM fdinfo, counting each client once, and NVIDIA through NVML (the optional `nvidia` extra) or `nvidia-smi pmon`. It never wakes a suspended dGPU.
    - `gpu.doctor()` gives the lines for `warden doctor`.
    - Chunk 4's `build()` should call `with_gpu`, then `group`.
- The `chunk-*` branches are kept and the worktrees removed.

## Waiting on the user: Checkpoint B
1. `uv run python -m warden.sensors.groups`, with Steam and a game running, Chromium open and `foot -e btop` running. Check:
   - Steam and the game are separate rows, and the game shows GPU% while rendering plus a `steam_app_id` marker.
   - Chromium is one row.
   - btop shows OWN = no.
   - No Hyprland, quickshell or pipewire rows appear.
2. `uv run python -m warden.adapters.hyprland`. Check:
   - One line for each settled switch, about 1.5 s after it.
   - Fast cycling gives a single line.
   - An empty workspace gives `pid=-`.
   - Title changes inside one window add nothing.
3. Browser:
   - `uv run python -m warden.browser --show-token`.
   - In `chrome://extensions`, turn on Developer mode, click Load unpacked and choose `extension/`.
   - In the extension's options, paste the token and save.
   - Run `uv run python -m warden.browser` and switch tabs: you should see the domain, path and title, with no query string.
   - Type `r` and press Enter: with dry-run on, it prints only the dry-run line.
4. Optional: run a game on the dGPU (`prime-run`) to see NVIDIA per-process GPU%. That path has only been tested on hand-written pmon text.

## Open notes for later chunks
- `chat()` is async and needs `prompt_version=` and `kind="judge"` or `"chat"`.
- The default LLM is Ollama `qwen3:8b`, which needs pulling. Cloud is `claude-opus-5-5` at low effort, with refusal fallbacks on.
- Whether a judge call fits in 3 s is untested: `WARDEN_LLM_SMOKE=ollama|cloud uv run pytest tests/test_llm.py`.
- `--record` exists only as `make_backend(cfg, record=True)`; Chunk 6 or 16 should add the command-line flag.
- Strikes are counted per `app_id`, and an app gets a new id each launch, so relaunching resets them. Suspend time counts as off-task time.
- `cpu_pct` is per core, like `top`.
- Snapshot logging grows the DB by about 10–20 MB per session; Chunk 6 should pick how often to log.
- `redact.py` is still a stub. `browser.py` strips URLs itself, and Hyprland titles are only cleaned of control characters, so Chunk 4 owns redaction.
- Leftover helpers in a dead terminal's scope, such as `wl-copy`, show up as small apps, on purpose: nothing is hidden by name.

## Next
Wave 3 per the runbook, run as a sequential chain: Chunk 4, then 6, then 8, merging and testing after each. Then stop for Checkpoint C.

## Orchestrator lessons
- Never `cd` into a worktree at the top level of a command; use subshells or `git -C`.
- `pkill -f <pattern>` matches the calling shell's own command line too; kill by PID instead.
- Three parallel Opus subagents still hit the 5-hour limit once; SendMessage resumed the agent cleanly after the reset.
- Parallel chunks all append to `docs/log.md`, so expect a trivial conflict on each merge after the first.
