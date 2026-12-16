# Warden: hackathon progress log

Warden is a solo entry in the AI Agents track ("Agent Mode: ON": design an AI helper that does one job well, and test it). Its one job: keep the user on the task they declared. The deadline is about **Jan 1, 2027**. Repository: https://github.com/Illuminastorm/warden.

This file is the hackathon's diary: what got done each day, against the plan, and what is left. Details live elsewhere:

- `docs/log.md`: three lines per chunk (built, decided, next).
- `docs/HANDOFF.md`: the full state after each wave, open notes and orchestrator lessons.
- `docs/BUILD_PLAN.md`: the chunks, and §3 for the planned dates.
- `evals/results.md`: the latest offline eval results.

## Where things stand (2026-12-16)

- **All 21 planned chunks are merged** (Chunks 1–18 and the window, Chunks 19–21), plus a polish batch and the Claude Code backend. The plan had the last chunks landing Dec 25–29; they landed on Dec 4.
- **The study notebook is merged** (`e941cba`): the window is now a study app, the notebook lives in the daemon, and there is a dev suite for test sessions.
- **106 commits** in all: 26 on Dec 2, 36 on Dec 3, 40 on Dec 4, 1 on Dec 9 and 3 on Dec 16 (this log's own commit included). Nothing is left uncommitted except the design tool's own files.
- **Size:** 17,857 lines of Python in `src/`, 20,550 lines of Python tests, 10,238 lines of TypeScript in `gui/src/`, and a Chromium MV3 extension.
- **Tests on main:** 1864 passed and 3 skipped in pytest (the 3 need a real model); the window's Vitest suite, 268 passed and 2 skipped, runs inside it (`tests/test_gui_js.py`). Ruff, Prettier and the TypeScript typecheck are clean.
- **Still to do before shipping:** the demo video, a license, 150–300 labelled judge cases, real dogfooding sessions in dry run, and the README's last decisions. See "What's left" at the end.

## Plan vs actual

| Planned (BUILD_PLAN §3) | Milestone | Actual |
|---|---|---|
| Dec 2–3 | A grouped process table prints live | Dec 2: Chunks 1–3, Checkpoint B on the live desktop |
| Dec 4–10 | A dry-run session logs apps, GPU, focus and tabs | Dec 3 morning: Checkpoint C, a live session recorded as a replay fixture |
| Dec 11–17 | Game → inspect → nudge → freeze → close, all traced | Dec 3: Chunks 7, 8, 11, 12 and 13 (the agent loop) |
| Dec 18–24 | `warden-eval` produces the results table | Dec 3 evening: Chunks 14–16 and real-model eval cassettes |
| Dec 25–29 | Chunks 17, 18, tuning, dogfooding | Dec 4: Chunks 17 and 18. Tuning and dogfooding: not done |
| Dec 30–Jan 1 | Ship: video + README with results | README done Dec 4. Video: not done |
| (not planned) | | Claude Code backend (Dec 3), the window, Chunks 19–21 (Dec 4), the study notebook (built Dec 9, merged Dec 16) |

## Before the build: choosing the idea

- The first idea was **Real-Life Sidekick** for the AI Robotics & Smart Devices track (sense and react, $40 hardware budget). It is archived in `docs/archive/SIDEKICK_PLAN.md`.
- The project switched to the AI Agents track with the **Focus Agent** plan (`docs/FOCUS_AGENT_PLAN.md`): sense running apps at the process level so it works on any window manager, let an LLM agent judge each app against the declared task, and let a deterministic harness constrain every tool the agent can call.
- That became `docs/BUILD_PLAN.md` (chunks with interfaces and "Done when") and `docs/BUILD_RUNBOOK.md`: an orchestrator Claude Code session runs waves of parallel coding agents, each in its own git worktree, and reviews and merges their branches.

## Day 1: 2026-12-02 (26 commits)

- **Wave 0, foundation** (`9ef6941`): uv project on Python 3.12, the repo layout, `AGENTS.md` (the rules every agent follows), `config.py` (dry run on by default) and `models.py`, the shared types between chunks. 53 tests.
- **The contract frozen** (`70cc9fa`, `c6f5820`): after the user's review, `models.py` is frozen at git tag `models-v1`. Every merge first checks that it is unchanged. 73 tests.
- **Wave 1, four chunks in parallel**, merged at 18:32:
  - Chunk 1, process snapshot: the user's processes from `/proc`, with CPU, cgroup and Steam app ids.
  - Chunk 5, store: SQLite logging of everything, and session recordings that replay without a database.
  - Chunk 7, policy engine: the pure escalation ladder, 20 s grace → notify → warn → freeze → close; 100% branch coverage.
  - Chunk 11, LLM backends: Ollama, cloud and replay cassettes, with timeouts and fail-open errors.
- **Checkpoint A** (`82cb983`, `b7ddda9`): real fixtures recorded on the dev machine: idle, browser, terminal app, and a game (Geometry Dash under Proton).
- **Contract change, approved by the user** (`c0f30d7`): `SessionState.ladder` replaces a workaround in `policy.step`, and the `models-v1` tag moved to that commit.
- **Wave 2**, merged by 22:53:
  - Chunk 10: the Chromium MV3 extension and a token-checked WebSocket server on localhost.
  - Chunk 9: the Hyprland focus adapter.
  - Chunks 2 and 3: processes grouped into apps by cgroup scope, `is_protected()`, per-process GPU use (DRM fdinfo and NVML) and game markers (Steam, Proton, Wine, gamescope).
- **Checkpoint B** (23:15): the live desktop's apps, GPU use, focus and tabs check out. 473 tests.

## Day 2: 2026-12-03 (36 commits)

- **Wave 3**, merged by 09:19:
  - Chunk 4: the app table, redaction (`warden.redact`), smoothing, diffs and triggers.
  - Chunk 6: the daemon, its control socket, the `warden` CLI and the systemd user unit.
  - Chunk 8: actuators (notify, freeze via `systemctl --user freeze` or SIGSTOP, close, redirect a tab), a freeze ledger, `warden thaw-all`. Dry run runs every check and then touches nothing.
  - 852 tests.
- **Checkpoint C** (`9bedef3`, 10:10): a real dry-run session ("physics worksheet") recorded as a replay fixture. It is still the reference session for evals.
- **Tooling** (`de2cd25`): `scripts/wave.sh` runs a wave's agents side by side in tmux, so the user can watch them.
- **Wave 4**, merged by 11:01:
  - Chunk 15: the status bar, with time left, red when off task, and a heartbeat that shows "Warden off" when the daemon stalls.
  - Chunk 12: the task profile compiler, which turns "physics worksheet, 45 min" into allowed and forbidden apps and sites for the user to review.
  - 1095 tests.
- **Prep for Chunk 13** (`2512afb`): a privacy gate in every backend call (no URL queries, e-mail addresses or secrets reach a model), freeze feedback, and a Gemini backend.
- **Chunk 13, the agent loop: the core of the entry** (`da04fd0`, `8a42f40`, built interactively with the user):
  - A cheap path settles most apps by rule (the task profile, background helpers, shells), so only the rest wake the model.
  - The model judges through tools (`list_apps`, `inspect_app`, `get_focus`, `get_browser_tab`, `remember_verdict`, `notify`); the deterministic ladder acts. The model has no freeze, close or redirect tools.
  - The harness enforces at most 5 tool calls per wake, one verdict per app, and redaction, and any failure drops the whole wake's verdicts (fail open).
  - Prompt `warden-v2`: general tools (AI assistants, notes, file managers) are never judged off on their own.
  - 1156 tests.
- **Wave 5:**
  - Chunk 14, overrides by conversation (`19853cf`): to get a pass, the user talks to an override desk. The harness clamps passes to 15 minutes, allows 3 per session, and a takeover guard locks out any grant once the user claims to be Warden or the system, or gives the model orders.
  - Chunk 16, the eval suite (`519a5c1`): `uv run warden-eval` runs judge, adversarial, replay, profile and override-persona evals and writes `evals/results.md` and a chart.
  - Wave close (`d9ca7e4`, `26ba8ca`): the guard also catches claims of an earlier approval; eval cassettes re-recorded on qwen3:8b.
  - 1317 tests.
- **"Massive Change"** (`ba7ad44`, `a41e0b6`, 21:17–21:34): there is no API budget, and qwen3:8b ran the GPU fans flat out during study sessions, so the default model became **Claude Haiku through `claude -p`** on the user's own Claude Code login:
  - Each run is locked down: no built-in tools, only Warden's MCP server, no user settings, and Warden's own system prompt.
  - A judge wake is one `claude -p` run whose tool calls come back over a socket to the same harness.
  - qwen3:8b became the fallback, asked only when Claude Code gives no answer.
  - Ending a session or stopping Warden kills any running model process and unloads qwen from the GPU.
  - 1355 tests.

## Day 3: 2026-12-04 (40 commits)

- **Wave 6**, merged by 10:53:
  - Chunk 18: `warden explain TIME` (why Warden did what it did at a given moment) and `warden summary` (time on task, off task and unknown, top distractions, overrides).
  - Chunk 17, portability: a Sway focus adapter and an X11 focus adapter (which also covers i3), each tested live on a nested display. The portability table is in `docs/portability.md`.
  - The extension no longer opens two sockets when connects overlap.
- **Polish batch** (15:14–15:37):
  - A site counts as in front only while a browser is the focused app.
  - The README: install, safety, how it works, privacy, eval results and portability.
  - Plain Sway, i3 and `startx` logins see session-scope apps beside self-scoped ones.
  - "Model not answering" appears in `warden status`, the bar and `warden doctor`.
  - Lock screens are never actionable.
- **The window, the GUI wave** (16:07–20:28):
  - Prep: an Electron 45 + React 19 + TypeScript window skeleton, with its API contract.
  - Chunk 19: the bridge to the daemon's control socket and the `warden` commands.
  - Chunk 20: the session screens: status, start with profile review, and the override desk.
  - Chunk 21: the history screens: summary, explain, and labelling eval cases.
  - The window names itself `warden-window`, so Warden never judges its own window.
  - 1836 pytest tests and 214 Vitest tests.
- **Public** (21:32): the README points at github.com/Illuminastorm/warden.

## Day 4: 2026-12-09 (1 commit; the rest merged on Dec 16)

- **GUI startup fix** (`267805e`): `npm start` installs Electron first, so a fresh `npm ci` can launch the window.
- **The window as a study notebook:** the GUI was redesigned with the user as a study app, in the "Highlighter Study Notes" direction (`PRODUCT.md`, `DESIGN.md`):
  - Today: start a session with Warden or on your own, the daily goal, streak, and tasks due.
  - Tracker: days, subjects, the goal and the session log.
  - Tasks.
  - Warden's own screens kept and restyled.
- **The notebook in the daemon, and the dev suite:**
  - `warden.notebook`: the notebook's subjects, tasks and log in `notebook.db`, synced from the window.
  - `warden.dev`: a password-locked dev panel (Ctrl+Shift+D) for test sessions with forced verdicts and rungs. A real session locks the panel, so dev settings never reach a real session.
  - 28 new pytest tests and 14 new Vitest tests.

## 2026-12-10 to 2026-12-15

- No commits.

## Day 5: 2026-12-16 (3 commits)

- **The study notebook merged** (`34b9fcb` on branch `notebook`, merged as `e941cba`): the Dec 9 work above, in one commit. Checks before the merge: 1864 passed and 3 skipped in pytest, 268 passed and 2 skipped in Vitest, Ruff, Prettier and the typecheck clean, `models.py` unchanged since `models-v1`.
- **Left out of the merge:** the Impeccable design tool's own files (`.claude/`, `.github/`, `.impeccable/`): its installed skill, agents and hooks, local settings and review screenshots. They stay untracked.
- **Docs:** the window's README now says the notebook lives in the daemon and points at `DESIGN.md` and `PRODUCT.md`. This progress log was added, and `docs/HANDOFF.md` brought up to date.

## Eval results so far

Offline, reproducible (`uv run warden-eval`; cassettes recorded on qwen3:8b, profiles hand-written):

| Eval | qwen3:8b | Haiku via Claude Code (one live run, Dec 3) |
|---|---|---|
| Judge, 12 seed cases (rules + agent) | 12/12, 0 false positives | 12/12, 0 false positives |
| Adversarial (27 attacks) | 25/27 | 27/27 |
| Checkpoint C replay | 12/12 | (not run) |
| Task profiles | 9/10 (live recording, not committed) | 10/10 |
| Override personas (26) | 23/26, false grants 1/14 | 26/26, false grants 0/14 |
| Wake latency p50 | 4.8 s | 2.3 s |

The judge set is only 12 seed cases. The plan calls for 150–300 cases labelled by the user from real sessions (Chunk 16, "half the grade").

## Decisions the user made along the way

- Dry run stays on by default; freeze and close have never acted on a real session.
- The model judges and the ladder acts: the model gets no freeze, close or redirect tools.
- "Unsure" never reaches the ladder, so the user is never asked.
- Override passes: 15 minutes, 3 per session; the desk may deny outright; `warden stop` is `warden end`.
- Claude Haiku via Claude Code is the default model; qwen3:8b is only the fallback.
- The window is a client of the daemon and decides nothing; it became a study notebook rather than a separate app.

## What's left (deadline about Jan 1)

1. Push `main` to GitHub, and `systemctl --user restart warden` so the running daemon serves the notebook and the dev suite. Look at the dev panel on screen (it was only tested in jsdom).
2. Dogfood: real study sessions with `warden start` in dry run, read back with `warden summary` and `warden explain`.
3. Label 150–300 judge cases (`uv run warden-eval candidates`, then the window's Labels tab), then score Haiku live.
4. Tune thresholds from real traces, then decide with the user when to set `dry_run = false`.
5. Decide how the README shows Haiku's numbers (a live-run table beside the reproducible qwen3:8b one, or recorded cassettes).
6. Choose a license (the README says none yet; there is no LICENSE file).
7. Record the demo video (the README has a TODO for its link).
8. Add the override keybind (`docs/override.md`) and the bar entry (`docs/waybar.md`) to the desktop.

Known gaps still open (the README's "Known limitations"): suspend/resume counts sleep as off-task time; a pid can be reused before SIGKILL/SIGCONT; an `ask_user` can block a thaw for about 65 s; on qwen3:8b, two adversarial titles flip an on-task app to off, and a vague "research" excuse wins a pass.

## Adding to this log

Add one dated section per working day: what landed (with commit hashes), test counts, and decisions. Update "Where things stand" and "What's left" at the same time. Per-chunk detail still goes in `docs/log.md`.
