"""Checkpoint C's real session, replayed (`tests/fixtures/sessions/checkpoint_c/`).

Recorded with `warden record` on 2026-12-03: a 2-minute dry-run session ("test session") on
Hyprland. In order: focus on a terminal, Chromium's Warden options page, YouTube (search,
then a video), Steam launched, Geometry Dash (Proton, AppId 322170) launched from it, back
to the terminal, the game again, the game quit, Chromium, the terminal, `warden stop`.
The terminal title's user and host were replaced with `user@host`; nothing else was edited.

Replaying the logged snapshots through `smooth` and `diff` (and the focused tab reports
through `tab_trigger`) must give the triggers the daemon logged live. Spikes are the one
exception: the daemon logs an unchanged table only every `snapshot_every_s` (10 s), so the
replay smooths over fewer, longer steps than the live 2 s ticks and its spikes can land on
other snapshots. The same apps spike either way.
"""

from pathlib import Path

from warden.apptable import diff, focused_app, smooth, tab_trigger, to_prompt
from warden.models import AppTable, BrowserTab, Trigger
from warden.redact import redact
from warden.store import load_recording

RECORDING = Path(__file__).parent / "fixtures" / "sessions" / "checkpoint_c"
CHROMIUM = "app-org.chromium.Chromium-20524.scope"
STEAM = r"app-Hyprland-gtk\x2dlaunch-9373476d.scope"
GAME = "app-steam-app322170-22858.scope"
TERMINAL = r"app-Hyprland-xdg\x2dterminal\x2dexec-a09acd7b.scope"

# What the daemon logged live (kind, app_id, seconds into the session), spikes left out.
LIVE = [
    ("session_start", None, 2.2),
    ("focus_change", CHROMIUM, 24.2),
    ("tab_change", "www.youtube.com", 25.3),
    ("new_app", STEAM, 30.8),
    ("focus_change", None, 30.8),  # Steam starting: focus on no window for a moment
    ("focus_change", CHROMIUM, 35.2),
    ("focus_change", STEAM, 48.7),
    ("new_app", GAME, 57.8),
    ("focus_change", CHROMIUM, 57.8),
    ("focus_change", GAME, 67.0),
    ("focus_change", TERMINAL, 71.4),
    ("focus_change", GAME, 86.7),
    ("focus_change", None, 110.9),  # the game quit while focused
    ("focus_change", CHROMIUM, 113.0),
    ("focus_change", TERMINAL, 115.3),
]
LIVE_SPIKES = {CHROMIUM, STEAM, GAME}


def replay() -> list[Trigger]:
    recording = load_recording(RECORDING)
    state = recording.session
    triggers: list[Trigger] = []
    prev: AppTable | None = None
    last_tab: BrowserTab | None = None
    for item in recording.timeline():
        if isinstance(item, AppTable):
            cur = smooth(prev, item)
            if prev is None:
                triggers.append(Trigger(kind="session_start", app_id=None, ts=item.ts))
            else:
                triggers += diff(prev, cur, state, item.ts)
            prev = cur
        elif item.kind == "browser_tab":
            tab = BrowserTab.model_validate(item.data)
            if tab.focused:
                trigger = tab_trigger(last_tab, tab)
                last_tab = tab
                if trigger is not None:
                    triggers.append(trigger)
    return triggers


def test_the_recording_loads():
    recording = load_recording(RECORDING)
    assert recording.session.task.task == "test session"
    assert recording.ended_at is not None
    assert round(recording.ended_at - recording.session.started_at) == 119
    assert len(recording.snapshots) == 19
    assert [e.kind for e in recording.events].count("focus") == 12
    assert [e.kind for e in recording.events].count("browser_tab") == 10


def test_replay_gives_the_triggers_logged_live():
    start = load_recording(RECORDING).session.started_at
    replayed = [(t.kind, t.app_id, round(t.ts - start, 1)) for t in replay() if t.kind != "spike"]
    assert replayed == LIVE


def test_replay_spikes_the_same_apps():
    assert {t.app_id for t in replay() if t.kind == "spike"} == LIVE_SPIKES


def test_the_game_is_new_and_marked_a_game():
    [game] = [t for t in replay() if t.kind == "new_app" and t.app_id == GAME]
    assert game.detail["name"] == "Geometry Dash"
    assert game.detail["game_likely"] is True
    assert "steam_app_id=322170" in game.detail["markers"]


def test_youtube_is_one_tab_change_whatever_page_is_open():
    tabs = [t for t in replay() if t.kind == "tab_change"]
    assert [(t.app_id, t.detail["path"]) for t in tabs] == [("www.youtube.com", "/")]


def test_gpu_readings_were_live_for_the_game():
    recording = load_recording(RECORDING)
    readings = [
        app.gpu_pct for table in recording.snapshots for app in table.apps if app.app_id == GAME
    ]
    assert readings
    assert all(r is not None for r in readings)
    assert max(r for r in readings if r is not None) > 5


def test_what_was_logged_is_already_redacted_and_short():
    recording = load_recording(RECORDING)
    titles = [app.title for t in recording.snapshots for app in t.apps if app.title]
    titles += [e.data["title"] for e in recording.events if isinstance(e.data.get("title"), str)]
    assert titles
    for title in titles:
        assert redact(title) == title
    for table in recording.snapshots:
        assert len(to_prompt(table).splitlines()) <= 40
        focused = focused_app(table)
        assert focused is None or focused.focused
