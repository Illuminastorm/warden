# Focus Agent — Hackathon Plan (Dec 2026)

Track: **AI Agents — "Agent Mode: ON". Design an AI helper that does one job well, and test it.**
The one job: **keep you on the task you said you'd do.**
Platform: **any Linux desktop.** It senses at the process level, so it works on any window manager or compositor (X11 or Wayland). Optional adapters add focus info. Developed on Arch (Omarchy → Hyprland, Waybar, mako, Chromium).
Solo, ~1 month, $40 budget.

Working name: **Warden** (rename freely).

---

## 1. What it does

1. **You declare a session:** "Finish the physics worksheet, 45 min." That task text is what the agent judges everything against.
2. **It watches the system, not the window manager:** which apps are running and what they consume (CPU, RAM, **GPU**), what launched since the session began, plus focus and the browser tab when those adapters are available.
3. **It investigates and judges context.** A new GPU-heavy process under Proton with a Steam AppId is a game. YouTube showing "MIT 18.06" while you do maths is on-task; Shorts isn't. The agent uses tools to look closer when it's unsure. This is where the AI earns its place over a blocklist.
4. **It escalates gently:** nudge → warning → freeze the app → close it.
5. **Override = a conversation.** You talk it through, and a good reason gets a **time-boxed** pass.
6. **It reports:** time on task, distractions, overrides and their reasons.

**Agent stays off outside sessions.** It only senses and judges once you start one.

---

## 2. Architecture

```
 SENSORS (WM-independent core)                 OPTIONAL ADAPTERS
 /proc + psutil: processes, cmdline, exe       focus: Hyprland | Sway | X11 | KDE | GNOME ext
 cgroups: app-*.scope → group procs into apps  browser extension: active tab URL/title
 GPU per process: fdinfo (AMD/Intel), NVML
 game markers: SteamAppId, proton/wine, gamescope
            │
            v
 App table builder  → groups processes into apps, drops system services,
                      ranks by GPU/CPU/RAM, marks NEW and FOCUSED, redacts cmdlines
            │  diff vs last snapshot
            v
 Wake triggers      → new app · focus change · resource spike · pass expiry · periodic check
            │
            v
 ┌──────── AGENT LOOP (the model decides; the harness constrains) ─────────┐
 │ observation: task profile + app-table diff + session state              │
 │ tools: inspect_app, list_apps, get_focus, get_browser_tab, ask_user,    │
 │        remember_verdict, notify, freeze_app, thaw_app, close_app        │
 │ harness: tool allowlist, escalation-order check, protected-app list,    │
 │          max 5 tool calls per wake, timeout, fail-open                  │
 └─────────────────────────────────────────────────────────────────────────┘
            │
            v
 Actuators (WM-independent): notify-send · cgroup freeze/thaw · SIGTERM
            + browser extension tab redirect · optional WM adapter (hide window)
            │
 Trace log (SQLite) → warden explain · replay · evals
```

### Sensing details
- **Group processes into apps.** A game is many processes (reaper, proton, wine, wineserver, the exe). Systemd-based desktops (GNOME, KDE, uwsm/Omarchy) launch apps into `app-*.scope` cgroups; read `/proc/<pid>/cgroup`. Fall back to the parent-process tree.
- **Resources rank what to look at; they don't decide.** Heavy ≠ distracting (Blender, Unity, compilers, the browser). Light ≠ fine (Discord, YouTube). **GPU use** is the strongest game signal. CPU% is noisy, so smooth it over a few seconds.
- **Game markers:** `SteamAppId` / `STEAM_COMPAT_APP_ID` in `/proc/<pid>/environ` (same user), `SteamLaunch AppId=` in the reaper's cmdline, proton/wine/gamescope ancestry, GameMode registration if used.
- **Focus adapters (optional):** each one maps the focused window → PID → app. With no adapter, the agent knows what's running but not what you're looking at, so it acts more cautiously.
- **Browser:** the process level only sees "chromium". The extension (WM-independent) gives the tab URL and title.
- **Privacy:** cmdlines and environments can hold tokens and paths. Send only exe basename, app name, resource numbers, game markers and redacted titles/domains to the model. Never screenshots or video.

### Agent harness rules
- **Event-driven, not polling the model.** The sensor polls cheaply (~1–2 s); the agent wakes only on triggers, with a compact diff.
- **Cheap path first:** the task profile (compiled once at session start) and remembered verdicts settle most apps without waking the model.
- **The model decides, the harness constrains:** tools enforce the escalation order (no close before warn + freeze unless it's a confirmed game), protected apps (compositor, terminal, editor, system.slice, other users' processes), pass limits, and a per-wake tool budget.
- **Fail open:** model error or timeout → no action.
- **Window titles and process names are untrusted input** (prompt injection). They're passed as delimited data.
- **Never lock yourself out.** `systemctl --user stop warden` always works, and it thaws anything frozen on exit.

---

## 3. Escalation ladder (per distraction)

| Step | Trigger | Action |
|------|---------|--------|
| 0 | Off-task < 20 s | nothing (grace) |
| 1 | Off-task 20 s | notification: "Is this part of *physics worksheet*?" |
| 2 | Still there at 60 s, or 2nd offence | firmer message + status goes red |
| 3 | 2 min, or 3rd offence | **freeze the app** (cgroup freezer, reversible) / redirect tab |
| 4 | Games, or repeated step 3 | close the app (SIGTERM) / close tab |

Freeze caveats: online games will disconnect, and the compositor may show "not responding". Thaw on override, session end or daemon stop.

---

## 4. The override conversation

1. Ask **why** and **for how long**.
2. Reflect progress: "You've done 31 of 45 min."
3. Offer an alternative first: a 5-min break, or ending the session properly.
4. If the reason holds up, grant a **time-boxed pass** for that app/site only, then check back.
5. "End session" is a plain button that skips the model. The model can never block stopping.
6. Max N overrides per session.
7. Log the reason.

**Must-have:** the model ends with `submit_decision(action, target, minutes, reason)`. The daemon clamps minutes, requires the target to be the currently blocked app, and enforces the override budget. Fresh context per override, ~6-turn cap.

---

## 5. Testing ("…and test it": half the grade)

| Test | How | Metric |
|------|-----|--------|
| **Judge accuracy** | Labelled dataset of (task, app-table entry, focus, tab) → on/off, from your real logs + tricky cases | accuracy, **false-positive rate**, unsure-rate |
| **Rules vs agent** | Same dataset through rules-only vs rules + agent | shows the AI adds value |
| **Replay tests** | Record app-table snapshots + adapter events; replay with a fake clock. Runs in CI with no window manager | right actions at the right times; nothing on-task touched |
| **Agent behaviour** | Check tool traces: did it inspect before acting when unsure? stay within budget? | tool-use correctness, calls per wake |
| **Adversarial** | Process/window names containing instructions; heavy on-task apps (Blender, compile) | never acts on injected text; no false freezes |
| **Override evals** | Simulated-user model with scripted goals incl. jailbreaks | right decision rate; clamps never exceeded |
| **Portability** | Run on Hyprland + one other (X11 session or KDE/GNOME VM) | same verdicts with/without focus adapter |
| **Latency** | New app → verdict → action | < 1 s rules, < 3 s with agent |
| **Dogfooding** | 10+ real sessions | % time on-task, false alarms/session, annoyance 1–5 |

---

## 6. Budget ($40)

- **LLM API credits** (~$10–15), or $0 with a local model via Ollama.
- **Optional demo prop (~$10–15):** ESP32 + arcade "I want to stop" button that opens the override chat.
- Rest is buffer.

---

## 7. Month workflow (Dec 2 → ~Jan 1)

### Days 1–2 (Dec 2–3): Scope
- [ ] Pitch + the demo you want to film.
- [ ] Repo: `daemon/` (sensors, agent, harness, actuators), `adapters/` (focus), `extension/`, `ui/`, `tests/`, `docs/log.md`.
- [ ] Cloud model or local Ollama.
- [ ] Spike: script that prints the grouped app table (cgroup + GPU) live, and spot a running Steam game.

### Week 1 (Dec 4–10): Sense + log (WM-independent)
- [ ] App table builder: psutil + cgroups + GPU + game markers + redaction.
- [ ] Snapshot diff + wake triggers.
- [ ] Hyprland focus adapter (first adapter); adapter interface for the rest.
- [ ] Chromium extension MVP: active tab → localhost WebSocket.
- [ ] `warden start "task" 45m` / `warden stop`; systemd user service; SQLite trace log; status module.
- [ ] `--dry-run` from day one; start recording snapshots (they become test data).
- **Milestone (Dec 10):** a session is logged accurately with apps, resources, focus and tabs.

### Week 2 (Dec 11–17): Agent + act
- [ ] Task-profile compilation at session start.
- [ ] Agent loop with tools + harness constraints.
- [ ] Actuators: notify, cgroup freeze/thaw, SIGTERM, tab redirect.
- [ ] Label first ~150 cases; first accuracy run.
- **Milestone (Dec 17):** launch a game mid-session → agent inspects → nudge → freeze → close. Blender or a lecture video → left alone.

### Week 3 (Dec 18–24): Override + test suite
- [ ] Override chat + hotkey (+ ESP32 button if doing it).
- [ ] Replay tests, adversarial set, simulated-user override evals, `warden explain`.
- [ ] Second focus adapter (X11 or Sway) for the portability test.
- **Milestone (Dec 24):** all tests run with one command and produce a results table.

### Week 4 (Dec 25–29): Dogfood + tune
- [ ] Real sessions; tune thresholds; daily summary; polish.

### Dec 30 – Jan 1: Ship
- [ ] 60–90 s video: start session → launch a game → agent's tool trace on screen → freeze → override conversation → results chart.
- [ ] README: problem, architecture, **test results**, portability, safety/privacy, install.

---

## 8. Daily rhythm
1. One thing that must work by the end of the session.
2. Use Warden (dry-run first) on your own hackathon sessions from week 1.
3. 3 lines in `docs/log.md` + a short screen recording.
4. Milestone slips > 2 days → cut scope (ESP32 button, then second adapter), never the testing.

## 9. Risks
| Risk | Fallback |
|------|----------|
| Heavy on-task apps flagged | Resources only rank; task profile + agent inspection decide; protected list |
| No focus adapter on a desktop | Agent works from the app table + browser extension; acts more cautiously |
| No cgroup app scopes | Group by parent-process tree |
| GPU stats unavailable (driver) | Fall back to game markers + CPU/RAM |
| Too many false alarms | Grace periods; "unsure" = ask, not act |
| Agent slow/costly | Event-driven wakes, remembered verdicts, small/local model |
| You talk it into anything | Harness clamps; the model only proposes |
| Freeze breaks something | Always reversible; thaw on stop; never freeze protected apps |
