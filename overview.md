# Warden: project overview

*State as of 2026-12-03, commit `49e441b` ("docs: handoff after Wave 4").*

## In short

Warden helps you stay on the task you set. You tell it something like `warden start "physics worksheet" 45m`. It watches which apps you are running, and an LLM judges whether each one fits that task. If something is off-task, Warden escalates step by step: **nudge → warn → freeze → close**. A deterministic harness limits what the model is allowed to do, and everything runs in dry-run mode by default.

**Where it stands:** sensing, the policy ladder, actuators, the daemon and CLI, LLM backends, the profile compiler and the status bar are all built and tested. **The LLM agent that judges apps during a session (Chunk 13) has not been written.** Without it, a live session never escalates on its own.

**Checks:** `ruff check` passes. `pytest` gives 1095 passed, 3 skipped (the skipped ones are real-model smoke tests that need `WARDEN_LLM_SMOKE`).

---

## 1. Final goal

Warden is a hackathon entry for the AI Agents track ("Agent Mode: ON"), due around **Jan 1**. It has one job: keep the user on the task they declared.

**What the finished product does:**

- **Senses at the process level, on any window manager.** It reads `/proc` and psutil and groups processes into apps by their `app-*.scope` cgroup. It measures GPU use per process (DRM fdinfo or NVML) and spots games (SteamAppId, Proton, Wine, gamescope).
- **Takes optional extra signals.** A focus adapter (Hyprland today; X11 and Sway are planned) and a Chromium MV3 extension that reports the active tab.
- **Wakes an LLM agent on triggers.** The triggers are `new_app`, `focus_change`, `spike`, `tab_change`, `pass_expired`, `periodic` and `session_start`. The agent observes, decides, and acts through tools.
- **Constrains the agent with a deterministic harness:**
  - at most 5 tool calls per wake
  - the escalation ladder from `policy.step`
  - protected apps are refused
  - dry-run is respected
  - fail-open on any error
- **Handles overrides as a conversation.** The user can talk to the model, which may grant a time-boxed pass.
- **Keeps a SQLite trace** of every session, which powers `warden explain`, replay, the daily summary and **evals (half the grade)**.

The non-negotiable rules are in `CLAUDE.md`:

- dry-run by default
- only the user's own session
- tests need no window manager, GPU, network or model
- a pure core
- untrusted text stays data
- redact before anything reaches a model
- fail open

## 2. Architecture and data flow

```
CLI (warden start/stop/status/doctor/record/thaw-all)
   │  control socket ($XDG_RUNTIME_DIR/warden.sock, 0600, SO_PEERCRED)
   ▼
Daemon tick loop (daemon.py)
   sensors/procs + sensors/gpu + sensors/groups + sensors/games
      → apptable.build → smooth → diff (+ tab_trigger)   ── triggers
      → Store (SQLite: sessions, snapshots, triggers, verdicts, actions, traces)
      → policy.step(state, pending_verdicts, triggers, now)  ── actions
      → actuators.execute(action, table, dry_run, state)
            (gone → protected → stale checks, then notify / freeze / close / redirect)
   side inputs: adapters/hyprland (focus), browser.py WebSocket ← extension/
   outputs: status.py → Waybar / omarchy-shell JSON (heartbeat via sensed_at)

   ✗ MISSING: agent/loop.py + agent/tools.py — the thing that turns triggers into Verdicts
             (Daemon.add_verdict is only called by ask_user answers today)
```

| Module | Role |
|---|---|
| `models.py` | The shared pydantic contract between chunks, frozen at tag `models-v1`. No change requests are pending. |
| `config.py` | Strict TOML config at `~/.config/warden/config.toml`, with `dry_run = true` by default. |
| `sensors/*` | Process snapshots, GPU sampling, cgroup grouping into apps, and game markers. |
| `apptable.py` | Pure functions `build`, `smooth`, `diff`, `tab_trigger` and `to_prompt`. `to_prompt` is not used yet. |
| `policy.py` | Pure escalation ladder: strikes, passes, games. |
| `actuators.py` | The only path that acts. It keeps a freeze ledger and provides `thaw_all`. |
| `protect.py` | `is_protected()` decides which processes Warden must never touch. |
| `redact.py` | Strips URLs, paths and titles before anything reaches a model. |
| `llm/*` | Backends: Ollama (default), Anthropic cloud, and replay/scripted cassettes for tests. |
| `agent/profile.py` | Compiles a TaskProfile (allowed apps and domains) from the task text, and lets the user review it. |
| `store.py`, `control.py`, `browser.py`, `status.py`, `daemon.py`, `cli.py` | Storage, the control socket, the browser bridge, the status bar, the tick loop and the CLI. |

## 3. Progress so far

| Wave | Chunks | Status |
|---|---|---|
| 0 | Skeleton, `models.py`, config | ✅ |
| 1 | 1 process snapshot · 5 store and recording · 7 policy engine · 11 LLM backends | ✅ |
| Checkpoint A | Real fixtures: idle, browser, terminal_app, game | ✅ |
| 2 | 2 grouping and protect · 3 GPU and game markers · 9 Hyprland adapter · 10 browser extension and server | ✅ |
| 3 | 4 app table, redaction, diff · 6 daemon, control socket, CLI, systemd unit · 8 actuators | ✅ |
| Checkpoint C | A live session recorded as a replay fixture (`tests/fixtures/sessions/checkpoint_c/`) | ✅ |
| 4 | 12 task profile compiler · 15 status bar | ✅ |
| **Next** | **13 agent loop**, done interactively with you | ⏳ |
| 5 | 14 override conversation (interactive) · 16 eval suite `warden-eval` (you label 150–300 judge cases) | ⏳ |
| 6 | 17 portability (X11 or Sway, plus a VM run) · 18 `warden explain` and daily summary | ⏳ |

**Cut order if time runs short:** 17 → 18 → polish on 15. Chunks 7, 13 and 16 are never cut.

**Still 1-line stubs:**

- `agent/loop.py`
- `agent/tools.py`
- `agent/override.py`
- `explain.py`
- `summary.py`
- `adapters/x11.py`
- `adapters/sway.py`

## 4. What Chunk 13 has to do

This comes from `docs/HANDOFF.md`.

**The work, done together with you:**

1. Write the system prompt `agent/prompts/warden.md`.
2. Review tool traces from replayed sessions.
3. Set the harness limits.

**Hooks already in place:**

- The agent wakes from `Daemon._dispatch(session, triggers)`.
- It emits verdicts through `Daemon.add_verdict(...)`.
- The model reads `to_prompt(table)`.
- It acts only through `execute(...)`.
- `ActionResult.refused` explains a refusal.

**Cheap path first:** check `match_app` / `match_domain` against the accepted profile before calling a model.

**Must handle:**

- **Background helpers that fire `new_app`:** `wl-copy`, `udiskie`, `herdr` and `omarchy-hyprland-monitor-watch`. Treat them as background, with no model call.
- **Chromium `spike` triggers:** these need a per-app cooldown.
- **`tab_change` titles:** these are often loading placeholders. Read `Daemon.tab_now` for the current title instead.
- **A daemon `--record` flag for LLM calls:** this still has to be added.

## 5. Improvements found

The tests/quality subagent found these. I checked #1 against the code myself; the others come from its report and I have not reproduced them.

**Correctness and safety:**

1. **Policy assumes a freeze worked.** `policy.py:181-182` adds the app to `frozen` before the actuator runs. If the freeze is refused or fails, the state, the status bar and further escalation are all wrong. Fix: feed `ActionResult` back into `SessionState`.
2. **Suspend/resume jumps the ladder.** Elapsed time comes from wall-clock time (`daemon.py:158`, `policy.py:163`), so after a laptop sleeps an off-task app can jump straight to freeze. Fix: use a monotonic clock and pause `offtask_since` when the gap between ticks exceeds about 3 × `tick_s`.
3. **PIDs can be reused between the protect check and SIGKILL**, and `thaw_all` sends SIGCONT to PIDs taken from the ledger (`actuators.py:372-393`). Fix: use `pidfd_open` / `pidfd_send_signal`, and store the process start time in the ledger.
4. **One sequential action worker** (`daemon.py:436`). An `ask_user` can block a thaw for up to about 65 s. Fix: run `ask_user` concurrently.
5. **Verdicts can be dropped.** `session.pending` is cleared before `policy.step` runs (`daemon.py:415`), so if `step` raises, those verdicts are lost.
6. **The browser debug CLI skips the actuators.** It redirects tabs directly (`browser.py:377-379`), which breaks rule 1. It is a dev tool, but it still bypasses the stale and session checks.
7. **`app_id` reaches the prompt unredacted** (`apptable.py:312`). Any launcher can set the systemd unit name, so a hostile or private string could reach the model.

**Tests and hygiene:**

8. **Add property-based tests (hypothesis)** for `redact`, for `to_prompt` (a row can't escape the delimiters) and for `policy.step` invariants.
9. **Add a privacy gate at the LLM boundary** (`llm/base.py`) that asserts no query strings, full cmdlines or environment variables reach a model. Add it before Chunk 13 lands.
10. **Strengthen thin tests:**
    - `policy`: refused freezes and long gaps between ticks
    - `protect`: PID reuse and the session-scope fallback
    - `games`
11. **Add `pytest-cov`.** Line coverage is not measured today.
12. **Fix a stale comment.** The one at `browser.py:88` says `redact` is still a stub. `browser.py` also duplicates cleaning logic that now lives in `redact.py`.
13. **Fix the extension race.** `extension/background.js` `connect()` can open two sockets; set a `connecting` flag before the `await`.

**UX:**

14. **Show refusals in `warden status`.** For example, "freeze refused (protected)" should appear there, not only in the log.
15. **Add a "welcome back" after resume** instead of escalating.
16. **Make dry-run visible.** Dry-run sends no notifications, so the status bar is the only sign of what Warden would have done. The bar isn't wired into omarchy-shell yet (`docs/waybar.md` has the entry).

## 6. Operational to-dos and decisions for you

**Setup:**

- **Pull the local model and record real cassettes:**
  ```
  ollama pull qwen3:8b
  uv run python evals/profiles.py --backend ollama --record -v
  ```
  The profile eval cassettes are hand-written today. Without the model, `warden start` falls back to an empty profile.
- **For an API backend instead of a local model** (low-end hardware): set `[llm] backend = "cloud"` with `ANTHROPIC_API_KEY`, or `backend = "google"` with `GEMINI_API_KEY`, in the shell that runs `warden start`. Check the Gemini backend once with `WARDEN_LLM_SMOKE=google uv run pytest tests/test_llm.py`.
- **Check the 3 s judge budget, which has never been tested:**
  ```
  WARDEN_LLM_SMOKE=ollama uv run pytest tests/test_llm.py
  ```
- **Version the profile prompt.** A test pins the sha256 of `agent/prompts/profile.md`, so any edit to the prompt needs a `PROMPT_VERSION` bump.

**Your decisions:**

- Chunk 13's system prompt and harness limits (keep 5 tool calls per wake? which timeouts?).
- How to handle background helpers and spike cooldowns.
- Labelling the judge dataset for Chunk 16.
- **Possibly a `models.py` change:** moving `Trace` / `OverrideRecord` out of `store.py` once Chunks 13 and 14 settle them. This needs your approval.

## Key documents

- `docs/BUILD_PLAN.md`: the spec for each chunk.
- `docs/BUILD_RUNBOOK.md`: how to run a wave.
- `docs/HANDOFF.md`: the latest handoff, written after Wave 4.
- `docs/FOCUS_AGENT_PLAN.md`: the product plan.
- `docs/log.md`: the log, 3 lines per chunk.
- `docs/waybar.md`: the status bar setup.
