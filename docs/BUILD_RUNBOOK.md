# Warden — Build Runbook (orchestrator + waves)

How to drive the build with Claude Code on your Arch machine. One **orchestrator** session runs each wave. Inside a wave it spawns **one subagent per chunk**, each in its **own git worktree**, then merges and tests. **You** do a short hands-on checkpoint between waves, because some things can only be confirmed on your real desktop (GPU stats, cgroups, Hyprland, Chromium).

Read with: `docs/BUILD_PLAN.md` (the chunks) and `AGENTS.md` (the rules).

---

## Why not one-shot all 18 chunks

- **Dependencies.** Most chunks need earlier ones. Run them all at once and agents guess at interfaces, which gives you merge conflicts and code that doesn't fit together.
- **Your machine is the test rig.** Steam/Proton markers, GPU fdinfo, `app-*.scope` cgroups, the Hyprland socket and the extension can only be confirmed on your Arch box, with a real game running. Agents can't fake those fixtures well.
- **The agent core is the graded part.** Chunk 13 (agent loop), Chunk 14 (override) and Chunk 16 (evals) need your judgement, and you have to explain them to judges.
- **Usage limits.** Parallel subagents use quota fast. Waves of 3–4 is a good ceiling.

---

## Ground rules for the orchestrator

1. `src/warden/models.py` is **frozen after Wave 0**. Subagents may not edit it. If a chunk needs a contract change, the subagent reports it and the orchestrator asks you. Before merging any branch, run `git diff --quiet models-v1 <branch> -- src/warden/models.py`; non-zero exit = stop and ask me.
2. One subagent = one chunk = one branch `chunk-<N>` in its own worktree.
3. Subagents follow the BUILD_PLAN §4 prompt: tests first, only their chunk's files, `ruff` + `pytest` green.
4. Merge one branch at a time into `main`, run the full suite after each merge, fix before moving on.
5. **Stop at the end of every wave.** Never start the next wave without you.
6. Dry-run stays on. Real freeze/kill tests only target a dummy process (`systemd-run --user --scope sleep 600`).

Permissions: pre-approve `uv run pytest`, `uv run ruff`, `git` and `python` so subagents don't stall on prompts. Don't grant blanket shell permission.

---

## Before you start (5 min)

```bash
sudo pacman -S --needed python uv git libnotify chromium sqlite   # + nvidia-utils if NVIDIA
mkdir -p ~/Projects && tar -xzf ~/Downloads/warden-starter.tar.gz -C ~/Projects
cd ~/Projects/warden && git init
claude    # start Claude Code here
```

---

## This afternoon: Waves 0–3 → a working dry-run session

Target by evening: `warden start "test" 10m` runs as a systemd user service and logs apps, GPU, focus and browser tabs to SQLite, without acting on anything.

### Wave 0 — Foundation (sequential, ~30 min)

Paste:
```
Read docs/BUILD_PLAN.md. Do Wave 0 yourself, no subagents:
- Create AGENTS.md from §0 (also symlink CLAUDE.md -> AGENTS.md).
- Create the §1.2 repo layout with a uv project (pyproject.toml, deps and dev deps as listed), empty modules, and tests/ + tests/fixtures/ + evals/ + docs/log.md.
- Implement src/warden/models.py exactly as §1.3 (pydantic v2) and src/warden/config.py (TOML at ~/.config/warden/config.toml, with defaults including dry_run = true and the escalation thresholds).
- Add a test that every model round-trips through JSON.
- Run ruff and pytest, commit to main, then stop and show me models.py.
```
**You (5 min):** read `models.py`. It's the contract every later agent builds against. Change anything you want now; after this it's frozen.

### Wave 1 — Independent cores (4 in parallel, ~45–60 min)

Paste:
```
You are the orchestrator for Wave 1. Read AGENTS.md, docs/BUILD_PLAN.md and docs/BUILD_RUNBOOK.md ground rules.
Spawn one subagent per chunk, each in its own git worktree on branch chunk-<N>:
  Chunk 1 (process snapshot, including record_fixture and a `python -m warden.sensors.procs` live printout)
  Chunk 5 (store)
  Chunk 7 (policy engine, pure, full table-driven tests)
  Chunk 11 (LLM backends: base, ollama, cloud, replay with --record)
Give each subagent the BUILD_PLAN §4 prompt for its chunk. models.py is frozen.
When all finish: merge one at a time into main, run the full suite after each merge, fix failures.
Then stop and report: what merged, test counts, any requested contract changes, and the exact commands for my Checkpoint A.
```

### Checkpoint A — Record real fixtures (you, ~20 min)

This is the most valuable 20 minutes of the day: real fixtures make every later test honest.
```bash
uv run python -m warden.sensors.procs                      # does the live table look right?
# record snapshots in four states:
uv run python -m warden.sensors.procs --record tests/fixtures/idle.json        # plain desktop
uv run python -m warden.sensors.procs --record tests/fixtures/browser.json     # Chromium with several tabs
uv run python -m warden.sensors.procs --record tests/fixtures/terminal_app.json # an app launched from a terminal
uv run python -m warden.sensors.procs --record tests/fixtures/game.json        # a Steam/Proton game running
# GPU raw data for Chunk 3, while the game is running:
GAME_PID=<pid of the game exe>
grep -h drm /proc/$GAME_PID/fdinfo/* > tests/fixtures/fdinfo_game.txt 2>/dev/null   # AMD/Intel
nvidia-smi pmon -c 1 > tests/fixtures/nvidia_pmon.txt 2>/dev/null                   # NVIDIA
cat /proc/$GAME_PID/cgroup > tests/fixtures/game_cgroup.txt
git add tests/fixtures && git commit -m "Real fixtures from my machine"
```
Check the fixtures don't contain anything private before committing (the recorder should already drop environment variables and long cmdlines).

### Wave 2 — Sensing + inputs (3 in parallel, ~60 min)

Paste:
```
Orchestrator, Wave 2. Same rules. Real fixtures are now in tests/fixtures/ — tests must use them.
Subagents (own worktrees):
  A: Chunk 2 (grouping + protect.py), then Chunk 3 (GPU + game markers) in the same subagent, in that order.
  B: Chunk 9 (focus adapter base + Hyprland adapter), built standalone: it yields FocusEvent; wiring into the daemon happens in Wave 3. Include `python -m warden.adapters.hyprland` that prints focus events live.
  C: Chunk 10 (MV3 Chromium extension + browser.py WebSocket server), standalone: `python -m warden.browser` prints BrowserTab events.
Merge one at a time, full suite after each, then stop and give me Checkpoint B commands.
```

### Checkpoint B — Inputs on your desktop (you, ~15 min)

- `uv run python -m warden.sensors.groups` (or whatever printout the agent added): Steam, the game, Chromium and the terminal app show up as separate apps; nothing from system services; terminal-launched app has `own_scope = False`.
- `uv run python -m warden.adapters.hyprland`: switch windows; focus events print once per settled switch, not in bursts.
- Chromium → `chrome://extensions` → Developer mode → Load unpacked → `extension/`. Run `uv run python -m warden.browser`; switching tabs prints domain + title, no query strings.

### Wave 3 — Wire it together (sequential chain, one subagent or the orchestrator itself, ~60–90 min)

Paste:
```
Orchestrator, Wave 3. Sequential, one chunk at a time, merge and test after each:
  Chunk 4 (app table, redaction, diff, triggers — pure diff, tests on the real fixtures)
  Chunk 6 (daemon, control socket, CLI, systemd user unit; wire in the focus adapter and browser server from Wave 2; no agent yet, just log triggers)
  Chunk 8 (actuators, dry-run by default; real-mode test only against `systemd-run --user --scope sleep 600`)
Then stop and give me Checkpoint C commands.
```

### Checkpoint C — First real session (you, ~20 min)

```bash
uv tool install -e .               # puts `warden` on PATH
systemctl --user link "$PWD/packaging/warden.service"   # or copy it to ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now warden
warden doctor                      # which GPU path, which focus adapter, extension connected?
warden start "test session" 10m
# use the desktop normally; launch the game for a minute; switch tabs
warden status
warden stop
sqlite3 ~/.local/share/warden/warden.db "select kind, app_id, ts from triggers order by ts desc limit 20;"
```
Done for today if triggers match what you did. Run `warden record` during your own work sessions from now on; those recordings become replay tests.

---

## Tomorrow onwards: the agent (don't parallelise the core)

### Wave 4 (~half a day)
```
Orchestrator, Wave 4. Parallel: Chunk 12 (task profile compiler) and Chunk 15 (status bar).
Then STOP. I'll do Chunk 13 with you directly.
```
To watch both agents work side by side, start them with `scripts/wave.sh 12 15` instead (see [Watching agents in tmux](#watching-agents-in-tmux)). The orchestrator then only merges.
**Chunk 13 (agent loop) — you + one agent, no subagents.** Do it interactively: write the system prompt together, look at tool traces from replayed sessions, and decide the harness limits yourself. This is the part judges will ask about.

### Wave 5
- Chunk 14 (override) interactively, same reason.
- Chunk 16 (evals) as a subagent for the runner and reports; **you** label the judge dataset (150–300 cases) from your recordings, using the `unsure` answers you gave as a head start.

### Wave 6 (parallel)
- Chunk 17 (portability: X11 or Sway adapter + a VM run) and Chunk 18 (explain + summary).

---

## If something goes wrong

| Symptom | Do this |
|---------|---------|
| Two subagents changed the same file | Re-run the later one after the first is merged, telling it the merged state |
| A subagent wants to change models.py | Decide yourself; if yes, change it on main, then rebase open branches |
| Tests pass on fixtures but live output looks wrong | Record a new fixture of the wrong case, add a failing test, then fix |
| Running out of usage mid-wave | Finish merging what's done; resume the remaining chunks in the next session with the same wave prompt |
| A wave takes > 2× the estimate | Stop, cut the chunk to its "Done when" minimum, move on |

---

## Watching agents in tmux

In-process subagents can't be watched live. To see every chunk's agent at once, run them as separate Claude Code sessions in tiled tmux panes:
```bash
scripts/wave.sh 12 15     # per chunk: worktree ../warden-chunk-<N> on branch chunk-<N>, and a pane; then attaches
```
- **Layout:** one window, `agents`, in tmux session `warden-wave`. The chunk panes come first, in order, then an `orchestrator` pane (a shell in the main repo). Each pane's top border shows its name.
- **Moving around:**
  - Click a pane to type in it.
  - Prefix + `z` zooms a pane and back. The prefix is `Ctrl-Space` or `Ctrl-b`.
  - Prefix + `d` detaches; `tmux attach -t warden-wave` brings it back.
- **Trust prompt:** a pane may first ask you to trust its new worktree folder. Click it and accept.
- **Permissions:** agents run with `--permission-mode auto`. Run `WARDEN_CLAUDE_FLAGS= scripts/wave.sh ...` to have them ask before each tool call instead.
- **When agents finish:** each ends with `DONE` and one unmerged commit on its branch, and its pane drops to a shell in the worktree. Merge one branch at a time, as in the ground rules, either from the orchestrator pane (run `claude` there) or from your own orchestrator session.
- **Adding chunks:** run the script again; a chunk that already has a pane is skipped.
- **Afterwards:** `tmux kill-session -t warden-wave`, then `git worktree remove ../warden-chunk-<N>` for each chunk.
