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

## 2026-12-02 · Pre-Wave 1 fixes
- Built: `SessionState.overrides_used` defaults to 0 (test added; tag `models-v1` moved to that commit, `c6f5820`); Chunk 6 and Chunk 4 notes now say the daemon emits `session_start` after the first snapshot, whose apps count as seen.
- Decided: runbook ground rule 1 requires `git diff --quiet models-v1 <branch> -- src/warden/models.py` before every merge; a non-zero exit means stop and ask the user.
- Next: Wave 1, Chunks 1, 5, 7 and 11 in parallel worktrees branched from `models-v1`.

## 2026-12-02 · Chunk 1: Process snapshot
- Built: `sensors/procs.py`: `snapshot()` / `ProcSampler` (the user's processes as `ProcInfo`; primed `cpu_pct`, cgroup, `steam_app_id` from environ or `SteamLaunch AppId=`), `scrub()`, `record_fixture()` / `load_fixture()`, `format_table()`, and `python -m warden.sensors.procs [--record PATH] [--interval S]`; 94 tests, 168 in all.
- Decided: a process is the user's only if its real and effective UID match (setuid helpers like fusermount3 are out); pids are pre-filtered by `/proc/<pid>` owner, so other users' processes are never opened (~60 ms per snapshot here); `cpu_pct` is per core, as in `top`; non-UTF-8 text becomes U+FFFD; fixtures hold `ts` + `procs`, with home as `~` and cmdlines cut to exe, 3 args and game markers, secret-looking args redacted.
- Next: Checkpoint A records the idle, browser, terminal_app and game fixtures; Wave 2 (Chunks 2, 3) builds on them.

## 2026-12-02 · Chunk 5: Store and recording
- Built: `store.py`: `Store(path=None)` on SQLite at `$XDG_DATA_HOME/warden/warden.db` (WAL, one locked connection per Store, schema version checked); `log_*` for sessions, snapshots, adapter events, triggers, verdicts, actions, overrides and agent traces; readers that give back equal models by session and `since`/`until`; `record_session(dir)` writes `session.json` + `snapshots.jsonl` + `events.jsonl`, and `load_recording(dir)` reads them with no database. 30 store tests, 104 in the suite.
- Decided: each table keeps the whole record as JSON beside a few query columns (`triggers` has `kind`, `app_id`, `ts` for Checkpoint C); rows need their session logged first; adapter events are `{kind, ts, data}`; overrides and traces use store-owned models (`OverrideRecord`, `Trace`) until Chunks 13 and 14 settle them; a recording replays from the first `SessionState` logged.
- Next: Chunk 6 logs from the daemon (through `asyncio.to_thread`) and wires `warden record` to `record_session`; Wave 2 names the event kinds for focus events and `BrowserTab`.

## 2026-12-02 · Chunk 7: policy engine
- Built: pure `policy.step(state, verdicts, triggers, now, *, config, games, present, since)`: 20 s grace → notify → warn (60 s / 2nd offence) → freeze (2 min / 3rd offence) → close (confirmed games, or the 4th offence); passes suppress all but `thaw`; `unsure` → one `ask_user`, never punished; 35 table-driven fake-clock tests, 100% branch coverage of policy.py; 109 tests green.
- Decided: a strike is an off-task episode that outlasts the grace period, counted when the grace ends; sending each rung once needs `since` (the previous step's `now`), since `SessionState` has no per-app ladder progress; triggers don't change the result; a frozen app stays frozen while out of sight and is thawed once nothing justifies the freeze; web (`scope="domain"`) keys get `redirect_tab` instead of freeze/close.
- Next: the user decides on a `SessionState` field for per-app ladder progress (it would replace `since`); the daemon/agent loop passes `games`, `present`, `since` and fills `tab_id` on `redirect_tab`.

## 2026-12-02 · Chunk 11: LLM backends
- Built: `warden.llm`: async `Backend.chat(messages, tools, schema, *, prompt_version, kind) -> Response` (text, tool calls, parsed `data`); Ollama and cloud (Anthropic Messages API, key from `ANTHROPIC_API_KEY`) over httpx; replay from cassettes, record mode, a scripted fake; `[llm]` config; 127 tests, a real-model smoke test behind `WARDEN_LLM_SMOKE`.
- Decided: 3 s judge / 15 s chat per attempt, one retry on timeout, network error or 408/409/429/5xx, then an `LLMError` callers fail open on; replay key = sha256 of the request's canonical JSON (prompt_version in, model out), so cassettes are found by content; every backend demands each tool call answered before the conversation moves on; cloud defaults: `claude-opus-5-5`, effort low, refusal fallbacks on.
- Next: run the smoke test on the real backends and check the 3 s judge budget holds; Chunks 12–13 build prompts on `chat()` and record cassettes with `make_backend(cfg, record=True)`.

## 2026-12-02 · Chunk 10: Browser extension and server
- Built: MV3 extension (`manifest.json` with tabs/storage/alarms only, `background.js` reporting domain + path + title with a 20 s ping, backoff reconnect and an alarm backstop, `blocked.html` showing the task, an options page for token/port); `browser.py`: `BrowserServer` on 127.0.0.1 (`events()`, `redirect_tab`, `send_action`), `resolve_token`, and `python -m warden.browser` (live tab lines; `r` redirects, honouring `dry_run`); `[browser] port/token` config; 76 new tests, 432 in all.
- Decided: token is the first message (`hello`), compared with `hmac.compare_digest`, close 1008 otherwise; empty config token = one generated into `browser-token` next to config.toml (0600) that the user pastes into the options page; a non-`chrome-extension://` Origin gets 403; the server re-strips query/fragment, checks domains, drops control chars and caps lengths locally (redact.py was still a stub); a redirect goes only to the connection that reported that tab id; malformed messages are logged without their content.
- Next: Chunk 6 runs `BrowserServer` in the daemon and logs `BrowserTab` events (Checkpoint B); Chunk 8 calls `send_action` behind its `dry_run` gate; optionally pin the extension ID in config once it is stable.

## 2026-12-02 · Chunk 9: Focus adapters
- Built: `adapters/base.py`: frozen `FocusEvent(pid, title, ts)` dataclass and `FocusAdapter.events()`, plus `detect()` (fail open, None off Hyprland); `adapters/hyprland.py`: listens on socket2 for `activewindowv2>>`, debounces 1.5 s, then reads pid/title from `hyprctl -j activewindow`, reconnects with backoff (0.5 s up to 30 s, gives up quietly after 8 failed connects), and `python -m warden.adapters.hyprland` prints events live; 54 tests against a fake socket2 server and a stubbed hyprctl, 412 in the suite.
- Decided: `FocusEvent` lives in `adapters/base.py`, not `models.py` (the models are untouched); `pid=None` means focus moved to no window; the first event is the window focused at start (and again after a reconnect if focus moved); a switch that ends on the window last reported emits nothing; titles keep their text as data, control characters become U+FFFD and length caps at 512, with redaction left to `warden.redact`; only `activewindowv2` counts, so title changes within one window don't emit.
- Next: Chunk 6 runs `detect()` once, consumes `events()` in a task, logs each as a `focus` adapter event, and sets `App.focused`/`title` by pid (via `warden.redact`); Checkpoint B checks one line per settled switch.

## 2026-12-02 · Chunk 2: Group processes into apps
- Built: `sensors/groups.py`: pure `group(procs) -> list[App]` keyed by `app.slice` scope (services, session/background slices, init.scope and the compositor left out), terminal scopes split by process tree (`pid-<pid>-<start>` ids, terminal keeps the scope id), `python -m warden.sensors.groups [--fixture PATH]`; `protect.py`: `is_protected(app_or_proc)` (UID, PID 1, Warden and its ancestors, app/session scope only; Apps re-read live from /proc); 73 new tests on the four real fixtures, 431 in the suite.
- Decided: children left in an old scope follow a parent that moved into a scope named for its own pid (Chromium, Claude Desktop), plus orphaned helpers from the same program folder (crashpad); a process in a scope named for itself never follows (Steam's game scope); `foot -e prog` is prog's window; `own_scope` only when the app is alone in exactly one scope; Steam games are named from `steamapps/common/<dir>`; names never remove protection, and add it only in a login session scope (legacy fallback).
- Next: Chunk 3 fills `gpu_pct` and game markers; Checkpoint B confirms Steam, the game, Chromium and a terminal-launched app on the live desktop.

## 2026-12-02 · Chunk 3: GPU use and game markers
- Built: `sensors/gpu.py`: `GpuSampler.sample(pids)` (DRM fdinfo engine ns / capacity / xe cycles, deduped by driver+pdev+client id to the lowest pid, busiest engine per client; NVIDIA via optional NVML, then `nvidia-smi pmon -c 1`, added on top), `parse_fdinfo`, `parse_pmon`, `with_gpu`, `doctor()` for `warden doctor`; `sensors/games.py`: `detect_markers(app, procs)` (`steam_app_id=`, `steam_launch`, `proton`, `wine`, `wineserver`, `gamescope`, also from ancestors), which `group()` now fills; the groups printout shows GPU% and markers; 42 new tests, 473 in the suite.
- Decided: a sleeping NVIDIA dGPU (PCI runtime_status `suspended`) is never queried, so Warden doesn't keep it awake; a new DRM client reads None until it has a baseline, and before any DRM counters are seen every pid reads None; a Steam app id marks an app only on its top process or most of its processes (Steam's launch helper carries the game's id); markers look only at a process's own program, never its other args; split-off app ids are now `pid-<pid>` (psutil's start time jitters by a second between processes, which changed the id).
- Next: Checkpoint B on the live desktop with a game running (GPU% on the game app, markers, the dGPU staying asleep); Chunk 4 `build()` calls `with_gpu` + `group`.

## 2026-12-03 · Chunk 4: App table, redaction, diff and triggers
- Built: `redact.py` (`strip_url`, `redact` (one line, URL tails stripped, e-mails/key=value secrets/bearer/JWT/known key formats/UUIDs/long hex/opaque letter-digit runs → `[redacted]`, 80-char cap), `redact_path`, `redact_tab`); `apptable.py`: pure `build` (with_gpu → group → focused app + redacted title), `smooth` (EMA, τ 5 s, readings capped at 100), `diff` (new_app, focus_change, spike, pass_expired, periodic), `tab_trigger`, `to_prompt` (JSON lines in `<apps>`, ≤ 34 lines), `focused_app`; `[triggers]` config; 105 new tests, 710 in the suite.
- Decided: `diff` compares *smoothed* tables, so smoothing is its own pure step and a spike is a threshold crossing (CPU 60, GPU 40; capping makes it about ~5 s of load, not core count); periodic and pass expiry are boundaries in `(prev.ts, now]`, so no extra state; a terminal window showing exactly one program focuses that program; `tab_change` uses the domain as `app_id` (the web verdict key) and fires only for focused, non-browser pages; `to_prompt` escapes `<`, `>` and line separators so no title can close the block.
- Next: Chunk 6 runs build → smooth → diff each tick, sends `session_start` after the first snapshot, calls `tab_trigger` on browser events and logs raw tables; new_app fires for every short-lived program started in a terminal, so watch the trigger rate in Checkpoint C.
