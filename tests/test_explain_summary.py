"""Chunk 18: `warden explain` and `warden summary`, on stores logged the daemon's way.

Each session below is logged through the real `Store` writer API, row by row as the daemon
logs it: snapshots at every change and every 10 s, focus and tab events, triggers, the
agent's wakes and verdicts, the ladder's actions (dry run), overrides, the end.

- `physics`: 2026-12-02 09:00, 45 min, focus adapter. A full game episode: Geometry Dash
  starts (new_app) → the agent inspects it, judges it off and words the nudge → focus moves
  to it → notify, warn, freeze (dry run) → a 5-min override pass → thaw → back to okular.
  Then YouTube in Chromium (tab_change → off) → notify → an override denied → back to
  work → `warden end` 20 min early with a reason.
- `essay`: 2026-12-02 14:00, 30 min, no focus adapter. Its editor is "on" from memory;
  discord starts, the first wake fails (timeout), the periodic check judges it off,
  notify/warn/freeze, discord quits; ends at its planned time.
- `reading`: 2026-12-03 20:00, 60 min, still running at 20:10.

Times are in a fixed UTC+7 zone passed to the core, so the tests pass in any TZ; the CLI
tests set TZ to the same zone.
"""

import hashlib
import json
import time
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from warden import cli
from warden.apptable import diff, smooth, tab_trigger
from warden.explain import (
    ActionEntry,
    Explanation,
    OverrideEntry,
    SessionEntry,
    TriggerEntry,
    VerdictEntry,
    clean,
    explain,
    format_explanation,
    match_session,
    parse_window,
    resolve_time,
    session_end,
    sessions_near,
)
from warden.models import (
    Action,
    App,
    AppTable,
    BrowserTab,
    Pass,
    SessionState,
    TaskProfile,
    Trigger,
    Verdict,
)
from warden.store import (
    SessionLog,
    Store,
    ToolCallRecord,
    Trace,
    default_db_path,
    load_recording,
)
from warden.summary import (
    format_summary,
    parse_date,
    segments,
    sessions_on,
    summarize,
)

TZ = timezone(timedelta(hours=7), "ICT")
TZ_ENV = "ICT-7"  # the same zone, as a POSIX TZ string (no tz database needed)
DAY = date(2026, 12, 2)
NEXT_DAY = date(2026, 12, 3)


def at(clock: str, day: date = DAY) -> float:
    h, m, s = (int(part) for part in clock.split(":"))
    return datetime(day.year, day.month, day.day, h, m, s, tzinfo=TZ).timestamp()


T1 = at("09:00:00")  # physics
T2 = at("14:00:00")  # essay
T3 = at("20:00:00", NEXT_DAY)  # reading, still running at NOW3
NOW = at("18:00:00")  # the afternoon of DAY: physics and essay are over
NOW3 = at("20:10:00", NEXT_DAY)

OKULAR = "app-okular-11.scope"
CHROMIUM = "app-chromium-12.scope"
FOOT = "app-foot-13.scope"
GAME = "app-steam-app322170-22858.scope"
WRITER = "app-libreoffice-21.scope"
DISCORD = "app-discord-22.scope"
YOUTUBE = "www.youtube.com"

NUDGE = "Back to the physics worksheet?"
GAME_OFF = "a game, not part of a physics worksheet"


def make_app(
    app_id: str, name: str, *, title: str | None = None, game: bool = False, markers=()
) -> App:
    return App(
        app_id=app_id,
        name=name,
        pids=[100],
        cpu_pct=1.0,
        rss_mb=100.0,
        gpu_pct=None,
        is_game_likely=game,
        game_markers=list(markers),
        first_seen=T1 - 600,
        title=title,
        own_scope=True,
    )


OKULAR_APP = make_app(OKULAR, "okular", title="worksheet-3.pdf")
CHROMIUM_APP = make_app(CHROMIUM, "chromium", title="Funny cats - YouTube - Chromium")
FOOT_APP = make_app(FOOT, "foot", title="~/physics")
GAME_APP = make_app(
    GAME, "Geometry Dash", title="Geometry Dash", game=True, markers=("steam_app_id=322170",)
)
WRITER_APP = make_app(WRITER, "libreoffice", title="essay.odt")
DISCORD_APP = make_app(DISCORD, "discord", title="#general")


class Session:
    """Logs one session through the real Store writer API, the way the daemon does."""

    def __init__(
        self, store: Store, sid: str, task: str, start: float, minutes: int, allowed=()
    ) -> None:
        self.store, self.sid, self.start = store, sid, start
        profile = TaskProfile(
            task=task,
            minutes=minutes,
            allowed_apps=list(allowed),
            allowed_domains=[],
            keywords=[],
            forbidden=[],
        )
        self.state = SessionState(
            session_id=sid, task=profile, started_at=start, ends_at=start + minutes * 60
        )
        store.log_session(self.state)

    def t(self, seconds: float) -> float:
        return self.start + seconds

    def tables(self, plan: dict, *, until: float, focus: bool = True, every: float = 10.0):
        """``plan``: seconds into the session -> (apps, focused app id). A snapshot at each
        change and every ``every`` s, like ``[daemon] snapshot_every_s``; with ``focus``, a
        focus event at each change of focus, as a focus adapter reports it."""
        changes = sorted(plan.items())
        times = set(plan)
        tick = changes[0][0]
        while tick < until:
            times.add(tick)
            tick += every
        focused_before: object = object()
        for tick in sorted(times):
            apps, focused = [value for when, value in changes if when <= tick][-1]
            table = AppTable(
                ts=self.t(tick),
                apps=[
                    a.model_copy(
                        update={
                            "focused": a.app_id == focused,
                            "title": a.title if a.app_id == focused else None,
                        }
                    )
                    for a in apps
                ],
            )
            if focus and focused != focused_before:
                title = next((a.title for a in apps if a.app_id == focused), None)
                data = {"pid": 100 if focused else None, "title": title}
                self.store.log_event(self.sid, "focus", data, ts=self.t(tick))
                focused_before = focused
            self.store.log_snapshot(self.sid, table)

    def tab(self, seconds: float, domain: str, *, focused: bool, title: str = "", path: str = "/"):
        tab = BrowserTab(
            ts=self.t(seconds), domain=domain, path=path, title=title, tab_id=7, focused=focused
        )
        self.store.log_event(self.sid, "browser_tab", tab, ts=tab.ts)

    def trigger(self, seconds: float, kind: str, key: str | None = None, **detail) -> Trigger:
        trigger = Trigger(kind=kind, app_id=key, ts=self.t(seconds), detail=detail)
        self.store.log_trigger(self.sid, trigger)
        return trigger

    def verdict(
        self, seconds: float, key: str, verdict: str, source: str, reason: str, scope="app"
    ) -> None:
        self.store.log_verdict(
            self.sid,
            Verdict(
                app_id=key,
                ts=self.t(seconds),
                verdict=verdict,
                reason=reason,
                source=source,
                scope=scope,
            ),
        )

    def wake(
        self,
        seconds: float,
        trigger: Trigger,
        calls: list[tuple[str, dict, object]],
        *,
        latency: float,
        action: Action | None = None,
        error: str | None = None,
    ) -> None:
        trace = Trace(
            ts=self.t(seconds),
            trigger=trigger,
            prompt_version="warden-v2",
            tool_calls=[ToolCallRecord(name=n, args=a, result=r) for n, a, r in calls],
            action=action,
            latency_s=latency,
            error=error,
        )
        self.store.log_trace(self.sid, trace)

    def act(
        self,
        seconds: float,
        kind: str,
        key: str | None,
        message: str | None = None,
        *,
        dry_run: bool = True,
        ok: bool = True,
        detail: str | None = None,
    ) -> None:
        result = {
            "kind": kind,
            "app_id": key,
            "ok": ok,
            "dry_run": dry_run,
            "detail": detail or f"dry run: would {kind} {key}",
        }
        action = Action(kind=kind, app_id=key, message=message)
        self.store.log_action(self.sid, action, ts=self.t(seconds), dry_run=dry_run, result=result)

    def override(
        self, seconds: float, action: str, key: str | None, minutes: float | None, reason: str
    ) -> None:
        self.store.log_override(
            self.sid, ts=self.t(seconds), app_id=key, action=action, minutes=minutes, reason=reason
        )

    def end(self, seconds: float, *, reason: str | None = None, **state: object) -> None:
        """End the session as the daemon does: its last state, the end, and (ended early
        by the user) an ``end_session`` override with their reason."""
        if state:
            self.store.log_session(self.state.model_copy(update=state))
        self.store.end_session(self.sid, ts=self.t(seconds))
        if reason is not None:
            self.override(seconds, "end_session", None, None, reason)


def log_physics(store: Store) -> str:
    s = Session(store, "physics-0001", "physics worksheet", T1, 45, allowed=["okular"])
    desk = [OKULAR_APP, CHROMIUM_APP, FOOT_APP]
    s.tables(
        {
            2: (desk, OKULAR),
            300: ([*desk, GAME_APP], OKULAR),
            302: ([*desk, GAME_APP], GAME),
            600: ([*desk, GAME_APP], OKULAR),
            700: (desk, OKULAR),
            900: (desk, CHROMIUM),
            960: (desk, OKULAR),
        },
        until=1500,
    )
    s.tab(900, YOUTUBE, focused=True, title="Funny cats - YouTube", path="/watch")
    s.tab(960, YOUTUBE, focused=False, title="Funny cats - YouTube", path="/watch")
    s.trigger(2, "session_start", apps=3)
    s.verdict(2, OKULAR, "on", "profile", "the task profile allows it")
    s.verdict(2, CHROMIUM, "on", "rule", "judged by what it shows")
    s.verdict(2, FOOT, "on", "rule", "judged by what it shows")
    new_game = s.trigger(
        300,
        "new_app",
        GAME,
        name="Geometry Dash",
        game_likely=True,
        markers=["steam_app_id=322170"],
    )
    s.trigger(300, "periodic", n=1)
    s.wake(
        300,
        new_game,
        [
            (
                "inspect_app",
                {"app_id": GAME},
                '{"app_id": "app-steam-app322170-22858.scope", "game_likely": true, '
                '"name": "Geometry Dash", "running_s": 0}',
            ),
            (
                "remember_verdict",
                {"app_id": GAME, "verdict": "off", "reason": GAME_OFF},
                "recorded: off",
            ),
            ("notify", {"app_id": GAME, "message": NUDGE}, "recorded: the ladder will use this"),
        ],
        latency=2.3,
        action=Action(kind="notify", app_id=GAME, message=NUDGE),
    )
    s.verdict(300, GAME, "off", "agent", GAME_OFF)
    s.trigger(302, "focus_change", GAME, **{"from": OKULAR})
    s.act(322, "notify", GAME, NUDGE)
    s.act(362, "warn", GAME, NUDGE)
    s.act(422, "freeze", GAME, 'Frozen: this is not part of "physics worksheet".')
    s.override(450, "grant", GAME, 5, "a short break after question 3")
    s.act(452, "thaw", GAME)
    s.trigger(600, "focus_change", OKULAR, **{"from": GAME})
    s.trigger(600, "periodic", n=2)
    s.trigger(752, "pass_expired", GAME, until=T1 + 750)
    s.trigger(900, "focus_change", CHROMIUM, **{"from": OKULAR})
    s.trigger(900, "periodic", n=3)
    tab = s.trigger(
        900, "tab_change", YOUTUBE, tab_id=7, path="/watch", title="Funny cats - YouTube"
    )
    s.wake(
        900,
        tab,
        [
            ("get_browser_tab", {}, '{"domain": "www.youtube.com", "path": "/watch"}'),
            (
                "remember_verdict",
                {"app_id": YOUTUBE, "verdict": "off", "reason": "a video site"},
                "recorded: off",
            ),
        ],
        latency=1.9,
    )
    s.verdict(900, YOUTUBE, "off", "agent", "a video site, not the worksheet", scope="domain")
    s.act(920, "notify", YOUTUBE, 'Is this part of "physics worksheet"?')
    s.override(940, "deny", YOUTUBE, None, "you said you'd finish the worksheet first")
    s.trigger(960, "focus_change", OKULAR, **{"from": CHROMIUM})
    s.trigger(1200, "periodic", n=4)
    s.end(
        1500,
        reason="finished the worksheet early",
        overrides_used=1,
        strikes={GAME: 1, YOUTUBE: 1},
        passes=[Pass(app_id=GAME, until=T1 + 750, reason="a short break after question 3")],
    )
    return s.sid


def log_essay(store: Store) -> str:
    s = Session(store, "essay-0002", "essay draft", T2, 30)
    desk = [WRITER_APP, FOOT_APP]
    s.tables(
        {2: (desk, None), 600: ([*desk, DISCORD_APP], None), 1200: (desk, None)},
        until=1800,
        focus=False,
    )
    s.trigger(2, "session_start", apps=2)
    s.verdict(2, WRITER, "on", "memory", "you wrote with it before")
    s.verdict(2, FOOT, "on", "rule", "judged by what it shows")
    s.trigger(300, "spike", WRITER, resource="cpu", cpu_pct=85.0, gpu_pct=None)
    s.trigger(300, "periodic", n=1)
    new = s.trigger(600, "new_app", DISCORD, name="discord", game_likely=False, markers=[])
    s.trigger(600, "periodic", n=2)
    s.wake(
        600,
        new,
        [("inspect_app", {"app_id": DISCORD}, '{"name": "discord"}')],
        latency=15.0,
        error="no verdict within 15 s",
    )
    check = s.trigger(900, "periodic", n=3)
    s.wake(
        900,
        check,
        [
            (
                "remember_verdict",
                {"app_id": DISCORD, "verdict": "off", "reason": "a chat app"},
                "recorded: off",
            )
        ],
        latency=2.0,
    )
    s.verdict(900, DISCORD, "off", "agent", "a chat app, not the essay")
    s.act(920, "notify", DISCORD, 'Is this part of "essay draft"?')
    s.act(960, "warn", DISCORD, 'Still off-task: this is not part of "essay draft".')
    s.act(1020, "freeze", DISCORD, 'Frozen: this is not part of "essay draft".')
    s.trigger(1200, "periodic", n=4)
    s.trigger(1500, "periodic", n=5)
    s.act(1800, "thaw", DISCORD)
    s.end(1800, strikes={DISCORD: 1})
    return s.sid


def log_reading(store: Store) -> str:
    s = Session(store, "reading-0003", "reading notes", T3, 60, allowed=["okular"])
    s.tables({2: ([OKULAR_APP, FOOT_APP], OKULAR)}, until=598)
    s.trigger(2, "session_start", apps=2)
    s.verdict(2, OKULAR, "on", "profile", "the task profile allows it")
    s.verdict(2, FOOT, "on", "rule", "judged by what it shows")
    return s.sid


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with Store(tmp_path / "warden.db") as opened:
        yield opened


@pytest.fixture
def day(store: Store) -> list[SessionLog]:
    """DAY's two sessions, read back."""
    return [store.session_log(log_physics(store)), store.session_log(log_essay(store))]


def physics_log(day: list[SessionLog]) -> SessionLog:
    return day[0]


def essay_log(day: list[SessionLog]) -> SessionLog:
    return day[1]


def around(logs: list[SessionLog], clock: str, window: float = 60.0, **kw) -> Explanation:
    t = at(clock)
    return explain(logs, at=t, since=t - window, until=t + window, now=NOW, **kw)


def kinds(result: Explanation) -> list[tuple[str, str | None]]:
    out = []
    for entry in result.entries:
        if isinstance(entry, TriggerEntry):
            out.append((f"trigger:{entry.trigger}", entry.key))
        elif isinstance(entry, VerdictEntry):
            out.append((f"verdict:{entry.verdict}", entry.key))
        elif isinstance(entry, ActionEntry):
            out.append((f"action:{entry.action}", entry.key))
        elif isinstance(entry, OverrideEntry):
            out.append((f"override:{entry.decision}", entry.key))
        else:
            out.append((entry.kind, None))
    return out


# --- explain: the core ----------------------------------------------------------------------


def test_explain_shows_the_trigger_the_wake_its_tool_calls_the_verdict_and_the_action(day):
    result = around(day, "09:05:10")
    assert (result.since, result.until) == (at("09:04:10"), at("09:06:10"))
    assert kinds(result) == [
        ("trigger:new_app", GAME),
        ("verdict:off", GAME),  # settled by that wake: right under it
        ("trigger:periodic", None),
        ("trigger:focus_change", GAME),
        ("action:notify", GAME),
        ("action:warn", GAME),
    ]
    new_app = result.entries[0]
    assert isinstance(new_app, TriggerEntry)
    assert new_app.name == "Geometry Dash"
    wake = new_app.wake
    assert wake is not None
    assert [c.name for c in wake.calls] == ["inspect_app", "remember_verdict", "notify"]
    assert wake.calls[1].args == {"app_id": GAME, "verdict": "off", "reason": GAME_OFF}
    assert wake.calls[1].result == "recorded: off"
    assert wake.calls[0].result.startswith('{"app_id": "app-steam-app322170-22858.scope"')
    assert (wake.action, wake.message, wake.error, wake.latency_s) == ("notify", NUDGE, None, 2.3)
    assert result.entries[2].wake is None  # the periodic check at the same moment woke nothing
    verdict = result.entries[1]
    assert isinstance(verdict, VerdictEntry)
    assert (verdict.source, verdict.reason, verdict.name) == ("agent", GAME_OFF, "Geometry Dash")
    notify = result.entries[4]
    assert isinstance(notify, ActionEntry)
    assert (notify.dry_run, notify.message, notify.ok) == (True, NUDGE, True)
    assert notify.detail == f"dry run: would notify {GAME}"


def test_explain_names_the_session_and_what_was_in_focus(day):
    result = around(day, "09:07:00")
    assert result.session is not None
    assert (result.session.session_id, result.session.task) == ("physics-0001", "physics worksheet")
    assert result.session.running is False
    focus = result.focus
    assert focus is not None
    assert (focus.key, focus.name, focus.title, focus.domain) == (
        GAME,
        "Geometry Dash",
        "Geometry Dash",
        None,
    )
    assert focus.verdict is not None
    assert (focus.verdict.verdict, focus.verdict.source, focus.verdict.ts) == (
        "off",
        "agent",
        T1 + 300,
    )


def test_explain_in_a_browser_puts_the_site_in_focus(day):
    focus = around(day, "09:15:30").focus
    assert focus is not None
    assert (focus.key, focus.name, focus.domain) == (YOUTUBE, YOUTUBE, YOUTUBE)
    assert (focus.app, focus.title) == ("chromium", "Funny cats - YouTube")
    assert focus.verdict is not None
    assert focus.verdict.verdict == "off"


def test_explain_says_where_an_earlier_verdict_came_from_and_the_ladder_so_far(day):
    result = around(day, "09:07:00")
    assert kinds(result) == [
        ("action:warn", GAME),
        ("action:freeze", GAME),
        ("override:grant", GAME),
        ("action:thaw", GAME),
    ]
    grant = result.entries[2]
    assert isinstance(grant, OverrideEntry)
    assert (grant.minutes, grant.reason) == (5, "a short break after question 3")
    [origin] = result.origins
    assert (origin.key, origin.verdict, origin.source, origin.ts, origin.reason) == (
        GAME,
        "off",
        "agent",
        T1 + 300,
        GAME_OFF,
    )
    [ladder] = result.ladders
    assert ladder.key == GAME
    assert [(r.action, r.ts, r.dry_run) for r in ladder.steps] == [
        ("notify", T1 + 322, True),
        ("warn", T1 + 362, True),
        ("freeze", T1 + 422, True),
        ("thaw", T1 + 452, True),
    ]


def test_explain_traces_a_verdict_from_memory_or_a_rule_back_to_where_it_came_from(day):
    result = around(day, "14:05:00")
    assert kinds(result) == [("trigger:spike", WRITER), ("trigger:periodic", None)]
    [origin] = result.origins
    assert (origin.key, origin.name, origin.source, origin.verdict, origin.ts) == (
        WRITER,
        "libreoffice",
        "memory",
        "on",
        T2 + 2,
    )
    assert result.focus is None  # no focus adapter in that session


def test_explain_shows_the_error_that_stopped_a_wake(day):
    result = around(day, "14:10:00", 5)
    new_app = result.entries[0]
    assert isinstance(new_app, TriggerEntry)
    assert (new_app.trigger, new_app.key) == ("new_app", DISCORD)
    assert new_app.wake is not None
    assert new_app.wake.error == "no verdict within 15 s"
    assert new_app.wake.action is None
    assert not [e for e in result.entries if isinstance(e, VerdictEntry)]


def test_nothing_in_the_window_points_at_the_nearest_things_before_and_after(day):
    result = around(day, "09:21:30")
    assert result.entries == []
    assert isinstance(result.before, TriggerEntry)
    assert (result.before.trigger, result.before.ts) == ("periodic", T1 + 1200)
    assert isinstance(result.after, SessionEntry)
    assert (result.after.kind, result.after.ts) == ("session_end", T1 + 1500)
    assert result.after.reason == "finished the worksheet early"
    assert result.after.early_s == 1200


def test_between_sessions_there_is_no_session_and_the_nearest_are_in_the_neighbours(day):
    result = around(day, "12:00:00")
    assert result.session is None
    assert result.entries == []
    assert isinstance(result.before, SessionEntry)
    assert (result.before.kind, result.before.session_id) == ("session_end", "physics-0001")
    assert isinstance(result.after, SessionEntry)
    assert (result.after.kind, result.after.session_id) == ("session_start", "essay-0002")


def test_explain_filters_by_app_name_or_id(day):
    by_name = around(day, "09:15:30", app="youtube")
    assert kinds(by_name) == [
        ("trigger:tab_change", YOUTUBE),
        ("verdict:off", YOUTUBE),
        ("action:notify", YOUTUBE),
        ("override:deny", YOUTUBE),
    ]
    by_id = around(day, "09:05:10", app=GAME)
    assert [k for _, k in kinds(by_id)] == [GAME] * 5
    by_part = around(day, "09:05:10", app="geometry")
    assert kinds(by_part) == kinds(by_id)


def test_the_app_filter_keeps_a_wake_whose_tool_calls_were_about_the_app(day):
    result = around(day, "14:15:00", 5, app="discord")
    [periodic, verdict] = result.entries
    assert isinstance(periodic, TriggerEntry)
    assert (periodic.trigger, periodic.key) == ("periodic", None)
    assert periodic.wake is not None
    assert isinstance(verdict, VerdictEntry)
    assert verdict.key == DISCORD


def test_explain_a_whole_session(day):
    log = physics_log(day)
    result = explain([log], at=None, since=T1, until=T1 + 1500, now=NOW)
    assert result.entries[0].kind == "session_start"
    assert result.entries[-1].kind == "session_end"
    assert len([e for e in result.entries if isinstance(e, TriggerEntry)]) == 12
    assert len([e for e in result.entries if isinstance(e, ActionEntry)]) == 5
    # The end_session override is the session's end, not a separate line.
    assert [e.decision for e in result.entries if isinstance(e, OverrideEntry)] == ["grant", "deny"]
    assert result.focus is None


def test_a_still_running_session(store):
    log = store.session_log(log_reading(store))
    result = explain([log], at=NOW3 - 300, since=NOW3 - 360, until=NOW3 - 240, now=NOW3)
    assert result.session is not None
    assert result.session.running is True
    assert result.focus is not None
    assert result.focus.key == OKULAR
    assert session_end(log.session, NOW3) == NOW3


# --- explain: times, windows and sessions ---------------------------------------------------


def records(day: list[SessionLog]):
    return [log.session for log in day]


def test_resolve_time_today(day):
    assert resolve_time("09:07", records(day), now=NOW, tz=TZ) == at("09:07:00")
    assert resolve_time("9:07:30", records(day), now=NOW, tz=TZ) == at("09:07:30")


def test_resolve_time_falls_back_to_the_last_session_around_that_time(day):
    later = at("12:00:00", date(2026, 12, 5))
    assert resolve_time("09:07", records(day), now=later, tz=TZ) == at("09:07:00")
    assert resolve_time("14:10:05", records(day), now=later, tz=TZ) == at("14:10:05")
    # A session that ends a moment before that time still counts: the window reaches it.
    assert resolve_time("09:25:30", records(day), now=later, tz=TZ) == at("09:25:30")


def test_resolve_time_picks_the_most_recent_of_several_days(day, store):
    s = Session(store, "physics-0004", "physics again", at("09:00:00", NEXT_DAY), 30)
    s.end(1800)
    sessions = store.sessions()
    later = at("08:00:00", date(2026, 12, 5))
    assert resolve_time("09:10", sessions, now=later, tz=TZ) == at("09:10:00", NEXT_DAY)


def test_resolve_time_with_nothing_around_it_is_today(day):
    later = at("12:00:00", date(2026, 12, 5))
    assert resolve_time("03:00", records(day), now=later, tz=TZ) == at(
        "03:00:00", date(2026, 12, 5)
    )
    assert resolve_time("03:00", [], now=later, tz=TZ) == at("03:00:00", date(2026, 12, 5))


def test_resolve_time_with_a_date(day):
    assert resolve_time("2026-12-02 14:10", [], now=NOW, tz=TZ) == at("14:10:00")
    assert resolve_time("2026-12-03T20:05:09", [], now=NOW, tz=TZ) == at("20:05:09", NEXT_DAY)


@pytest.mark.parametrize(
    "text", ["", "9", "25:00", "10:61", "10:00:61", "yesterday", "2026-13-01 10:00", "10h42"]
)
def test_resolve_time_refuses(text):
    with pytest.raises(ValueError, match="not a time"):
        resolve_time(text, [], now=NOW, tz=TZ)


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("60s", 60), ("2m", 120), ("90", 90), ("1m30s", 90), ("1h", 3600), (" 45S ", 45)],
)
def test_parse_window(text, seconds):
    assert parse_window(text) == seconds


@pytest.mark.parametrize("text", ["", "0", "0s", "-5s", "abc", "1.5m", "s"])
def test_parse_window_refuses(text):
    with pytest.raises(ValueError):
        parse_window(text)


def test_match_session_by_prefix(day):
    assert match_session(records(day), "phys").state.session_id == "physics-0001"
    with pytest.raises(LookupError, match="no session"):
        match_session(records(day), "zzz")
    with pytest.raises(LookupError, match="2 sessions"):
        match_session(records(day), "")


def test_sessions_near_a_window(day, store):
    log_reading(store)
    everything = store.sessions()
    ids = lambda chosen: [r.state.session_id for r in chosen]  # noqa: E731
    assert ids(sessions_near(everything, at("09:05:00"), at("09:06:00"), now=NOW3)) == [
        "physics-0001",
        "essay-0002",
    ]
    assert ids(sessions_near(everything, at("16:00:00"), at("16:01:00"), now=NOW3)) == [
        "essay-0002",
        "reading-0003",
    ]


# --- summary: the core ----------------------------------------------------------------------


def test_time_on_task_follows_focus_and_the_verdict_in_force(day):
    log = physics_log(day)
    spans = [(s.start - T1, s.end - T1, s.state, s.keys, s.on_pass) for s in segments(log, now=NOW)]
    assert spans == [
        (0, 2, "unknown", (), False),  # before the first snapshot
        (2, 302, "on", (OKULAR,), False),
        (302, 450, "off", (GAME,), False),
        (450, 600, "off", (GAME,), True),  # the override pass
        (600, 900, "on", (OKULAR,), False),
        (900, 960, "off", (YOUTUBE,), False),  # Chromium in focus, showing YouTube
        (960, 1500, "on", (OKULAR,), False),
    ]


def test_summary_of_a_session_with_a_full_game_episode(day):
    s = summarize([physics_log(day)], now=NOW).sessions[0]
    assert (s.session_id, s.task, s.method) == ("physics-0001", "physics worksheet", "focus")
    assert (s.planned_s, s.actual_s) == (2700, 1500)
    assert (s.running, s.ended_early, s.early_s) == (False, True, 1200)
    assert s.end_reason == "finished the worksheet early"
    assert s.time.on_s == pytest.approx(1140)
    assert s.time.off_s == pytest.approx(358)
    assert s.time.pass_s == pytest.approx(150)
    assert s.time.unknown_s == pytest.approx(2)
    assert [(d.name, d.off_s, d.episodes) for d in s.distractions] == [
        ("Geometry Dash", pytest.approx(298), 1),
        (YOUTUBE, pytest.approx(60), 1),
    ]
    assert [(a.kind, a.count, a.dry_run) for a in s.actions] == [
        ("notify", 2, 2),
        ("warn", 1, 1),
        ("freeze", 1, 1),
        ("thaw", 1, 1),
    ]
    o = s.overrides
    assert (o.asked, o.granted, o.denied, o.minutes, o.used, o.allowed) == (2, 1, 1, 5, 1, 3)
    assert [(i.decision, i.name, i.minutes, i.reason) for i in o.items] == [
        ("grant", "Geometry Dash", 5, "a short break after question 3"),
        ("deny", YOUTUBE, None, "you said you'd finish the worksheet first"),
    ]
    w = s.wakes
    assert (w.count, w.failed, w.p50_s, w.errors) == (2, 0, pytest.approx(2.1), [])


def test_summary_without_a_focus_adapter_counts_what_was_running(day):
    log = essay_log(day)
    spans = [(s.start - T2, s.end - T2, s.state, s.keys) for s in segments(log, now=NOW)]
    assert spans == [
        (0, 2, "unknown", ()),
        (2, 600, "on", ()),
        (600, 900, "unknown", ()),  # discord running, not judged: the wake failed
        (900, 1200, "off", (DISCORD,)),
        (1200, 1800, "on", ()),
    ]
    s = summarize([log], now=NOW).sessions[0]
    assert s.method == "running"
    assert (s.ended_early, s.early_s, s.end_reason) == (False, 0, None)
    assert (s.time.on_s, s.time.off_s, s.time.unknown_s) == (
        pytest.approx(1198),
        pytest.approx(300),
        pytest.approx(302),
    )
    assert [(d.name, d.off_s, d.episodes) for d in s.distractions] == [
        ("discord", pytest.approx(300), 1)
    ]
    w = s.wakes
    assert (w.count, w.failed, w.p50_s, w.errors) == (
        2,
        1,
        pytest.approx(8.5),
        ["no verdict within 15 s"],
    )
    assert (s.overrides.asked, s.overrides.used, s.overrides.allowed) == (0, 0, 3)


def test_summary_of_a_session_still_running_counts_up_to_now(store):
    s = summarize([store.session_log(log_reading(store))], now=NOW3).sessions[0]
    assert (s.running, s.ended_early) == (True, False)
    assert (s.planned_s, s.actual_s) == (3600, 600)
    assert (s.time.on_s, s.time.off_s, s.time.unknown_s) == (
        pytest.approx(598),
        0,
        pytest.approx(2),
    )


def test_a_day_with_two_sessions_adds_up(day):
    result = summarize(day, now=NOW, day=DAY)
    assert result.date == "2026-12-02"
    assert [s.session_id for s in result.sessions] == ["physics-0001", "essay-0002"]
    total = result.total
    assert (total.sessions, total.planned_s, total.actual_s) == (2, 4500, 3300)
    assert total.time.on_s == pytest.approx(1140 + 1198)
    assert total.time.off_s == pytest.approx(358 + 300)
    assert total.time.unknown_s == pytest.approx(2 + 302)
    assert [(d.name, d.episodes) for d in total.distractions] == [
        ("discord", 1),
        ("Geometry Dash", 1),
        (YOUTUBE, 1),
    ]
    assert [(a.kind, a.count, a.dry_run) for a in total.actions] == [
        ("notify", 3, 3),
        ("warn", 2, 2),
        ("freeze", 2, 2),
        ("thaw", 2, 2),
    ]
    o = total.overrides
    assert (o.asked, o.granted, o.denied, o.minutes, o.used, o.allowed) == (2, 1, 1, 5, 1, 6)
    assert (total.wakes.count, total.wakes.failed) == (4, 1)
    assert total.wakes.p50_s == pytest.approx(2.15)


def test_episodes_count_each_return_to_a_distraction(store):
    s = Session(store, "episodes", "physics worksheet", T1, 10)
    desk = [OKULAR_APP, GAME_APP]
    s.tables(
        {2: (desk, OKULAR), 100: (desk, GAME), 130: (desk, OKULAR), 200: (desk, GAME)},
        until=260,
    )
    s.verdict(2, OKULAR, "on", "profile", "allowed")
    s.verdict(2, GAME, "off", "agent", GAME_OFF)
    s.end(260, reason="done")
    [summary] = summarize([store.session_log("episodes")], now=NOW).sessions
    [game] = summary.distractions
    assert (game.name, game.off_s, game.episodes) == ("Geometry Dash", pytest.approx(90), 2)


def test_unjudged_time_is_never_on_or_off(store):
    s = Session(store, "unjudged", "physics worksheet", T1, 10)
    s.tables({2: ([OKULAR_APP, DISCORD_APP], DISCORD)}, until=300)
    s.verdict(2, OKULAR, "on", "profile", "allowed")
    s.verdict(100, DISCORD, "unsure", "agent", "can't tell")
    s.end(300)
    [summary] = summarize([store.session_log("unjudged")], now=NOW).sessions
    assert (summary.time.on_s, summary.time.off_s) == (0, 0)
    assert summary.time.unknown_s == pytest.approx(300)


def test_a_gap_in_the_snapshots_is_unknown(store):
    """The daemon logs a table at least every 10 s while it senses; a long gap means it
    wasn't watching (stopped, or sensing failed), so that time is unknown."""
    s = Session(store, "gap", "physics worksheet", T1, 30)
    s.tables({2: ([OKULAR_APP], OKULAR)}, until=100)
    s.tables({700: ([OKULAR_APP], OKULAR)}, until=800)
    s.verdict(2, OKULAR, "on", "profile", "allowed")
    s.end(800, reason="done")
    log = store.session_log("gap")
    [summary] = summarize([log], now=NOW).sessions
    # The last table before the gap (at 92 s) still counts for 60 s (STALE_S).
    assert summary.time.on_s == pytest.approx((152 - 2) + (800 - 700))
    assert summary.time.unknown_s == pytest.approx(2 + (700 - 152))
    [longer] = summarize([log], now=NOW, stale_s=1000).sessions
    assert longer.time.unknown_s == pytest.approx(2)


def test_sessions_on_a_day(day, store):
    log_reading(store)
    everything = store.sessions()
    ids = lambda chosen: [r.state.session_id for r in chosen]  # noqa: E731
    assert ids(sessions_on(everything, DAY, now=NOW3, tz=TZ)) == ["physics-0001", "essay-0002"]
    assert ids(sessions_on(everything, NEXT_DAY, now=NOW3, tz=TZ)) == ["reading-0003"]
    assert ids(sessions_on(everything, date(2026, 12, 1), now=NOW3, tz=TZ)) == []


def test_a_session_across_midnight_belongs_to_both_days(store):
    s = Session(store, "late", "night reading", at("23:30:00"), 60)
    s.end(3600)
    everything = store.sessions()
    ids = lambda chosen: [r.state.session_id for r in chosen]  # noqa: E731
    assert ids(sessions_on(everything, DAY, now=NOW3, tz=TZ)) == ["late"]
    assert ids(sessions_on(everything, NEXT_DAY, now=NOW3, tz=TZ)) == ["late"]


@pytest.mark.parametrize("text", ["2026-12-02", " 2026-12-02 "])
def test_parse_date(text):
    assert parse_date(text) == DAY


@pytest.mark.parametrize("text", ["", "today", "2026-12-32", "02/12/2026"])
def test_parse_date_refuses(text):
    with pytest.raises(ValueError, match="not a date"):
        parse_date(text)


def test_an_empty_day(day):
    result = summarize([], now=NOW, day=date(2026, 12, 5))
    assert result.sessions == []
    assert result.total.sessions == 0
    assert result.total.wakes.p50_s is None


# --- text -----------------------------------------------------------------------------------

EXPLAIN_09_05 = """\
Around 09:05:10 on Wed 2 Dec 2026 (09:04:10 to 09:06:10).
Session: "physics worksheet" (physics-), from 09:00 to 09:25, ended 20 min early.
In focus: Geometry Dash, window "Geometry Dash". Judged off task by the agent at 09:05:00: \
"a game, not part of a physics worksheet"

09:05:00  New app: Geometry Dash (looks like a game: steam_app_id=322170).
          The agent woke (prompt warden-v2, 2.3 s) and made 3 tool calls:
            1. inspect_app(app_id="app-steam-app322170-22858.scope") -> {"app_id": \
"app-steam-app322170-22858.scope", "game_likely": true, "name": "Geometry Dash", "runnin…
            2. remember_verdict(app_id="app-steam-app322170-22858.scope", verdict="off", \
reason="a game, not part of a physics worksheet") -> recorded: off
            3. notify(app_id="app-steam-app322170-22858.scope", message="Back to the physics \
worksheet?") -> recorded: the ladder will use this
          It worded the nudge for Geometry Dash: "Back to the physics worksheet?"
09:05:00  Verdict: Geometry Dash is off task, by the agent: "a game, not part of a physics worksheet"
09:05:00  Periodic check.
09:05:02  Focus moved to Geometry Dash.
09:05:22  Nudged Geometry Dash: "Back to the physics worksheet?" (dry run: nothing was done).
09:06:02  Warned Geometry Dash: "Back to the physics worksheet?" (dry run: nothing was done).

Ladder so far:
  Geometry Dash: nudge 09:05:22, warning 09:06:02 (all dry run)"""

EXPLAIN_NOTHING = """\
Around 09:21:30 on Wed 2 Dec 2026 (09:20:30 to 09:22:30).
Session: "physics worksheet" (physics-), from 09:00 to 09:25, ended 20 min early.
In focus: okular, window "worksheet-3.pdf". Judged on task by the task profile at 09:00:02: \
"the task profile allows it"

Nothing happened between 09:20:30 and 09:22:30.
Before that, Wed 2 Dec 2026 09:20:00: Periodic check.
After that, Wed 2 Dec 2026 09:25:00: Session ended 20 min early (physics-). Reason: \
"finished the worksheet early\""""

SUMMARY_DAY = """\
Warden summary for Wed 2 Dec 2026: 2 sessions.

"physics worksheet" (physics-), 09:00 to 09:25
  Length: planned 45 min, took 25 min. Ended 20 min early. Reason: "finished the worksheet early"
  Time: on task 19 min (76%), off task 6 min (24%), unknown 2 s (0%).
  Of the time off task, 3 min was on an override pass.
  Top distractions: Geometry Dash 5 min (1 episode), www.youtube.com 1 min (1 episode).
  Actions: 2 nudges, 1 warning, 1 freeze, 1 thaw (all dry run).
  Overrides: 2 asked, 1 granted (5 min), 1 denied; 1 of 3 used.
    09:07:30 granted Geometry Dash for 5 min: "a short break after question 3"
    09:15:40 denied www.youtube.com: "you said you'd finish the worksheet first"
  Agent: 2 wakes, none failed, median 2.1 s.

"essay draft" (essay-00), 14:00 to 14:30
  Length: planned 30 min, took 30 min.
  Time: on task 20 min (67%), off task 5 min (17%), unknown 5 min (17%).
  No focus adapter: time is counted by what was running.
  Top distractions: discord 5 min (1 episode).
  Actions: 1 nudge, 1 warning, 1 freeze, 1 thaw (all dry run).
  Overrides: none asked; 0 of 3 used.
  Agent: 2 wakes, 1 failed (no verdict within 15 s), median 8.5 s.

Total: 2 sessions
  Length: planned 1h15, took 55 min.
  Time: on task 39 min (71%), off task 11 min (20%), unknown 5 min (9%).
  Of the time off task, 3 min was on an override pass.
  Top distractions: discord 5 min (1 episode), Geometry Dash 5 min (1 episode), \
www.youtube.com 1 min (1 episode).
  Actions: 3 nudges, 2 warnings, 2 freezes, 2 thaws (all dry run).
  Overrides: 2 asked, 1 granted (5 min), 1 denied; 1 of 6 used.
  Agent: 4 wakes, 1 failed (no verdict within 15 s), median 2.1 s.

Unknown is time Warden can't count: nothing judged yet, unsure, or not watching."""

SUMMARY_RUNNING = """\
Warden summary for one session.

"reading notes" (reading-), Thu 3 Dec 2026, from 20:00, still running
  Length: planned 1h00, 10 min so far, 50 min left.
  Time: on task 10 min (100%), off task 0 min (0%), unknown 2 s (0%).
  No distractions.
  Actions: none.
  Overrides: none asked; 0 of 3 used.
  Agent: no wakes."""


def test_explain_text(day):
    assert format_explanation(around(day, "09:05:10"), tz=TZ) == EXPLAIN_09_05


def test_explain_text_with_nothing_in_the_window(day):
    assert format_explanation(around(day, "09:21:30"), tz=TZ) == EXPLAIN_NOTHING


def test_explain_text_marks_a_failed_wake_and_an_action_that_was_not_done(store):
    s = Session(store, "fails", "physics worksheet", T1, 10)
    s.tables({2: ([OKULAR_APP, GAME_APP], GAME)}, until=200)
    new = s.trigger(100, "new_app", GAME, name="Geometry Dash", game_likely=True, markers=[])
    s.wake(100, new, [], latency=15.0, error="no verdict within 15 s")
    s.act(150, "freeze", GAME, dry_run=False, ok=False, detail="the app is no longer running")
    text = format_explanation(around([store.session_log("fails")], "09:02:00"), tz=TZ)
    assert "The agent woke (prompt warden-v2, 15.0 s) and made no tool calls." in text
    assert "It stopped early: no verdict within 15 s. Nothing it decided was used." in text
    assert "Froze Geometry Dash (not done: the app is no longer running)." in text
    assert 'In focus: Geometry Dash, window "Geometry Dash". No verdict yet.' in text


def test_summary_text(day):
    assert format_summary(summarize(day, now=NOW, day=DAY), tz=TZ) == SUMMARY_DAY


def test_summary_text_of_a_running_session(store):
    result = summarize([store.session_log(log_reading(store))], now=NOW3)
    assert format_summary(result, tz=TZ) == SUMMARY_RUNNING


def test_summary_text_of_an_empty_day():
    empty = summarize([], now=NOW, day=date(2026, 12, 5))
    assert format_summary(empty, tz=TZ) == "No sessions on Sat 5 Dec 2026."


def test_summary_text_lists_most_episodes_when_it_differs_from_most_time(store):
    s = Session(store, "often", "physics worksheet", T1, 10)
    desk = [OKULAR_APP, GAME_APP, DISCORD_APP]
    s.tables(
        {
            2: (desk, OKULAR),
            100: (desk, GAME),  # one long stretch on the game
            300: (desk, DISCORD),  # then three short ones on discord
            310: (desk, OKULAR),
            320: (desk, DISCORD),
            330: (desk, OKULAR),
            340: (desk, DISCORD),
            350: (desk, OKULAR),
        },
        until=400,
    )
    s.verdict(2, OKULAR, "on", "profile", "allowed")
    s.verdict(2, GAME, "off", "agent", GAME_OFF)
    s.verdict(2, DISCORD, "off", "agent", "a chat app")
    s.end(400, reason="done")
    text = format_summary(summarize([store.session_log("often")], now=NOW), tz=TZ)
    assert "Top distractions: Geometry Dash 3 min (1 episode), discord 30 s (3 episodes)." in text
    assert "Most episodes: discord 3, Geometry Dash 1." in text


# --- untrusted text can't reach the terminal ------------------------------------------------

ESC = "\x1b"
EVIL_NAME = "evil\x1b[2J\x1b]0;pwned\x07game"
EVIL_TITLE = "\x1b[31mred title\r\n09:00:00  Froze everything (dry run: nothing was done)."
EVIL_REASON = "fine\n09:00:00  Session ended at its planned time.\u202e"


def log_evil(store: Store) -> str:
    s = Session(store, "evil-0005", "physics \x1b[5mworksheet\x9b31m", T1, 10)
    evil = make_app("app-evil-1.scope", EVIL_NAME, title=EVIL_TITLE, game=True)
    s.tables({2: ([OKULAR_APP, evil], "app-evil-1.scope")}, until=300)
    new = s.trigger(2, "new_app", "app-evil-1.scope", name=EVIL_NAME, game_likely=True)
    s.wake(
        2,
        new,
        [("inspect_app", {"app_id": "app-evil-1.scope"}, f'{{"title": "{EVIL_TITLE}"}}')],
        latency=1.0,
        action=Action(kind="notify", app_id="app-evil-1.scope", message=EVIL_REASON),
    )
    s.verdict(2, "app-evil-1.scope", "off", "agent", EVIL_REASON)
    s.act(30, "notify", "app-evil-1.scope", EVIL_REASON)
    s.override(60, "grant", "app-evil-1.scope", 5, EVIL_REASON)
    s.end(300, reason=EVIL_REASON)
    return s.sid


def assert_terminal_safe(text: str) -> None:
    import unicodedata

    unsafe = [c for c in text if c != "\n" and unicodedata.category(c) in ("Cc", "Cf", "Cs")]
    assert unsafe == []
    lines = text.splitlines()
    assert not any(line.startswith("09:00:00  Froze everything") for line in lines)
    assert not any(line.startswith("09:00:00  Session ended at its planned") for line in lines)
    text.encode("utf-8")  # no lone surrogate: printing it can't fail


def test_clean_makes_one_safe_capped_line():
    assert clean("\x1b[31mred\x1b[0m") == "[31mred [0m"
    assert clean("a\nb\r\nc\u2028d") == "a b c d"
    assert clean("right\u202eto left\u2066x") == "right to left x"
    assert clean("c1\x9b31m csi") == "c1 31m csi"
    assert clean("lone\ud800surrogate") == "lone surrogate"
    assert clean("x" * 100, 10) == "x" * 9 + "…"
    assert clean(None) == "None"


def test_a_title_holding_terminal_escapes_cannot_reach_the_terminal(store):
    log = store.session_log(log_evil(store))
    text = format_explanation(explain([log], at=T1 + 30, since=T1, until=T1 + 300, now=NOW), tz=TZ)
    assert ESC not in text and "\x07" not in text
    assert "red title" in text  # shown, as inert text
    assert_terminal_safe(text)
    summary = format_summary(summarize([log], now=NOW, day=DAY), tz=TZ)
    assert ESC not in summary
    assert_terminal_safe(summary)


# --- the command line -----------------------------------------------------------------------


@pytest.fixture
def local_tz(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The CLI shows local time: pin it to TZ for the test, and put it back after."""
    monkeypatch.setenv("TZ", TZ_ENV)
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def history(local_tz) -> Path:
    """The default database (in the test's own XDG_DATA_HOME) with all three sessions."""
    with Store() as writer:
        log_physics(writer)
        log_essay(writer)
        log_reading(writer)
    return default_db_path()


def run(argv: list[str], monkeypatch: pytest.MonkeyPatch, now: float = NOW) -> int:
    monkeypatch.setattr(cli, "_clock", lambda: now)
    return cli.main(argv)


def test_cli_summary_of_a_day(history, monkeypatch, capsys):
    assert run(["summary", "--date", "2026-12-02"], monkeypatch) == 0
    assert capsys.readouterr().out == SUMMARY_DAY + "\n"


def test_cli_summary_defaults_to_today(history, monkeypatch, capsys):
    assert run(["summary"], monkeypatch) == 0
    assert capsys.readouterr().out == SUMMARY_DAY + "\n"
    assert run(["summary"], monkeypatch, now=at("09:00:00", date(2026, 12, 5))) == 0
    assert capsys.readouterr().out == "No sessions on Sat 5 Dec 2026.\n"


def test_cli_summary_of_one_session_as_json(history, monkeypatch, capsys):
    assert run(["summary", "--session", "read", "--json"], monkeypatch, now=NOW3) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["date"] is None
    [session] = data["sessions"]
    assert (session["task"], session["running"], session["actual_s"]) == (
        "reading notes",
        True,
        600,
    )


def test_cli_explain_with_the_day_in_two_words(history, monkeypatch, capsys):
    assert run(["explain", "2026-12-02", "09:05:10"], monkeypatch) == 0
    assert capsys.readouterr().out == EXPLAIN_09_05 + "\n"


def test_cli_explain_a_time_of_day_finds_the_last_session_then(history, monkeypatch, capsys):
    assert run(["explain", "09:21:30"], monkeypatch, now=at("12:00:00", date(2026, 12, 5))) == 0
    assert capsys.readouterr().out == EXPLAIN_NOTHING + "\n"


def test_cli_explain_a_whole_session_for_one_app_as_json(history, monkeypatch, capsys):
    argv = ["explain", "--session", "phys", "--app", "youtube", "--json"]
    assert run(argv, monkeypatch) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["at"] is None
    assert (data["since"], data["until"]) == (T1, T1 + 1500)
    assert [e["kind"] for e in data["entries"]] == ["trigger", "verdict", "action", "override"]
    assert {e["key"] for e in data["entries"]} == {YOUTUBE}


def test_cli_explain_with_a_window(history, monkeypatch, capsys):
    assert run(["explain", "2026-12-02 09:05:01", "--window", "1s"], monkeypatch) == 0
    out = capsys.readouterr().out
    assert "(09:05:00 to 09:05:02)" in out
    assert "Focus moved to Geometry Dash." in out
    assert "Nudged" not in out


def test_cli_explain_needs_a_time_or_a_session(history, monkeypatch, capsys):
    assert run(["explain"], monkeypatch) == 2
    assert "when?" in capsys.readouterr().err


def test_cli_refuses_a_bad_time_date_or_window(history, monkeypatch, capsys):
    assert run(["explain", "25:99"], monkeypatch) == 2
    assert "not a time" in capsys.readouterr().err
    assert run(["summary", "--date", "yesterday"], monkeypatch) == 2
    assert "not a date" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exc:
        run(["explain", "09:00", "--window", "0s"], monkeypatch)
    assert exc.value.code == 2
    assert "window" in capsys.readouterr().err


def test_cli_names_a_session_that_is_not_there(history, monkeypatch, capsys):
    assert run(["summary", "--session", "zzz"], monkeypatch) == 1
    assert "no session matches 'zzz'" in capsys.readouterr().err
    assert run(["explain", "--session", "zzz"], monkeypatch) == 1
    assert "no session matches 'zzz'" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [["summary"], ["summary", "--json"], ["explain", "10:00"], ["explain", "--session", "a"]],
)
def test_cli_without_a_database_says_so_and_creates_nothing(argv, local_tz, monkeypatch, capsys):
    assert run(argv, monkeypatch) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "No history yet" in captured.err
    assert "Traceback" not in captured.err
    assert not default_db_path().parent.exists()


def test_cli_with_an_empty_database(local_tz, monkeypatch, capsys):
    Store().close()  # the tables, and no session
    assert run(["summary"], monkeypatch) == 1
    assert "No sessions logged yet" in capsys.readouterr().err
    assert run(["explain", "10:00"], monkeypatch) == 1
    assert "No sessions logged yet" in capsys.readouterr().err
    default_db_path().unlink()
    default_db_path().touch()  # not even the tables
    assert run(["summary"], monkeypatch) == 1
    assert "holds no Warden data yet" in capsys.readouterr().err


def test_cli_reads_without_writing(history, monkeypatch, capsys):
    before = hashlib.sha256(history.read_bytes()).hexdigest()
    mtime = history.stat().st_mtime_ns
    assert run(["summary", "--date", "2026-12-02"], monkeypatch) == 0
    assert run(["explain", "2026-12-02 09:07", "--json"], monkeypatch) == 0
    assert hashlib.sha256(history.read_bytes()).hexdigest() == before
    assert history.stat().st_mtime_ns == mtime


def test_cli_reads_while_the_daemon_writes(history, monkeypatch, capsys):
    with Store() as daemon:  # the daemon's own connection, open meanwhile
        Session(daemon, "live-0006", "live session", NOW - 120, 30).tables(
            {2: ([OKULAR_APP], OKULAR)}, until=110
        )
        assert run(["summary"], monkeypatch) == 0
        assert '"live session" (live-000)' in capsys.readouterr().out


def test_cli_output_keeps_terminal_escapes_out(local_tz, monkeypatch, capsys):
    with Store() as writer:
        log_evil(writer)
    for argv in (
        ["summary", "--date", "2026-12-02"],
        ["explain", "--session", "evil"],
        ["explain", "2026-12-02 09:00:30"],
    ):
        assert run(argv, monkeypatch) == 0
        out = capsys.readouterr().out
        assert ESC not in out
        assert_terminal_safe(out)
        assert run([*argv, "--json"], monkeypatch) == 0
        raw = capsys.readouterr().out
        assert ESC not in raw and "\x07" not in raw
        assert all(c == "\n" or " " <= c <= "~" for c in raw)  # pure ASCII JSON
        json.loads(raw)


# --- Checkpoint C's real session ------------------------------------------------------------

RECORDING = Path(__file__).parent / "fixtures" / "sessions" / "checkpoint_c"
C_CHROMIUM = "app-org.chromium.Chromium-20524.scope"
C_STEAM = r"app-Hyprland-gtk\x2dlaunch-9373476d.scope"
C_GAME = "app-steam-app322170-22858.scope"
C_TERMINAL = r"app-Hyprland-xdg\x2dterminal\x2dexec-a09acd7b.scope"


def load_checkpoint_c(store: Store) -> SessionLog:
    """The recorded session in a store: its snapshots and events as recorded, the triggers
    a replay gives (as in test_recording_checkpoint_c), the verdicts Warden's judge gives
    in the Chunk 16 replay eval (browser and terminal on by rule; YouTube, Steam and the
    game off), and the end, by `warden stop`."""
    recording = load_recording(RECORDING)
    state = recording.session
    sid = state.session_id
    store.log_session(state)
    prev: AppTable | None = None
    last_tab: BrowserTab | None = None
    triggers: list[Trigger] = []
    for item in recording.timeline():
        if isinstance(item, AppTable):
            store.log_snapshot(sid, item)
            cur = smooth(prev, item)
            if prev is None:
                triggers.append(Trigger(kind="session_start", app_id=None, ts=item.ts))
            else:
                triggers += diff(prev, cur, state, item.ts)
            prev = cur
        else:
            store.log_event(sid, item.kind, item.data, ts=item.ts)
            if item.kind == "browser_tab":
                tab = BrowserTab.model_validate(item.data)
                if tab.focused:
                    found = tab_trigger(last_tab, tab)
                    last_tab = tab
                    if found is not None:
                        triggers.append(found)
    for trigger in triggers:
        store.log_trigger(sid, trigger)
    first = {(t.kind, t.app_id): t.ts for t in reversed(triggers)}
    start = first[("session_start", None)]
    for key in (C_TERMINAL, C_CHROMIUM):
        store.log_verdict(
            sid,
            Verdict(
                app_id=key, ts=start, verdict="on", reason="judged by what it shows", source="rule"
            ),
        )
    for kind, key, reason, scope in (
        ("tab_change", YOUTUBE, "a video site", "domain"),
        ("new_app", C_STEAM, "a game store", "app"),
        ("new_app", C_GAME, "a game", "app"),
    ):
        verdict = Verdict(
            app_id=key,
            ts=first[(kind, key)],
            verdict="off",
            reason=reason,
            source="agent",
            scope=scope,
        )
        store.log_verdict(sid, verdict)
    assert recording.ended_at is not None
    store.end_session(sid, ts=recording.ended_at)
    store.log_override(
        sid,
        ts=recording.ended_at,
        app_id=None,
        action="end_session",
        minutes=None,
        reason="warden stop",
    )
    log = store.session_log(sid)
    assert log is not None
    return log


def test_checkpoint_c_time_on_task(store):
    log = load_checkpoint_c(store)
    start = log.session.state.started_at
    [s] = summarize([log], now=NOW).sessions
    assert s.method == "focus"
    assert s.actual_s == pytest.approx(119.31, abs=0.01)
    assert s.time.on_s + s.time.off_s + s.time.unknown_s == pytest.approx(s.actual_s)
    # Terminal and Chromium's own pages on task; YouTube, Steam and the game off; focus on
    # no window (Steam starting, the game quitting) and before the first table unknown.
    assert s.time.on_s == pytest.approx(44.64, abs=0.01)
    assert s.time.off_s == pytest.approx(65.87, abs=0.01)
    assert s.time.unknown_s == pytest.approx(8.81, abs=0.01)
    assert [(d.name, round(d.off_s, 1), d.episodes) for d in s.distractions] == [
        ("Geometry Dash", 28.6, 2),
        (YOUTUBE, 28.2, 4),
        ("steam", 9.1, 1),
    ]
    # The extension never said Chromium lost focus when Steam and the game took it: the
    # focused app decides, so that time isn't put on YouTube.
    spans = {(round(p.start - start, 1), p.keys) for p in segments(log, now=NOW)}
    assert (48.7, (C_STEAM,)) in spans
    assert (67.0, (C_GAME,)) in spans
    assert (s.ended_early, s.end_reason) == (True, "warden stop")


def test_checkpoint_c_explain_the_game_starting(store):
    log = load_checkpoint_c(store)
    start = log.session.state.started_at
    result = explain([log], at=start + 58, since=start + 55, until=start + 61, now=NOW)
    text = format_explanation(result, tz=TZ)
    assert "New app: Geometry Dash (looks like a game: steam_app_id=322170" in text
    assert 'Verdict: Geometry Dash is off task, by the agent: "a game"' in text
    assert "Focus moved to chromium." in text
    # The site's own tab title, not the window title the last app table caught.
    assert (
        'In focus: www.youtube.com in chromium, tab "How The CIA Hacked Russia - YouTube".' in text
    )
    assert "Judged before this:\n  www.youtube.com: off task, by the agent" not in text


def test_checkpoint_c_through_the_cli(local_tz, monkeypatch, capsys):
    with Store() as writer:
        load_checkpoint_c(writer)
    assert run(["summary", "--session", "010afcdd"], monkeypatch) == 0
    out = capsys.readouterr().out
    # Recorded at 10:03 in UTC+8; the test's local time is UTC+7.
    assert '"test session" (010afcdd), Thu 3 Dec 2026, 09:03 to 09:05' in out
    assert "Most episodes: www.youtube.com 4, Geometry Dash 2, steam 1." in out
    assert run(["explain", "--session", "010a", "--app", "geometry"], monkeypatch) == 0
    out = capsys.readouterr().out
    assert "New app: Geometry Dash" in out
    assert "www.youtube.com" not in out
