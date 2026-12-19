"""The store gives back exactly what a session logged, and a recorded session loads from plain
files without the database.

Most tests log one fake session: a physics worksheet, during which a Steam game starts, the
agent wakes, and the game gets a notification, then a freeze. ``FAKE`` holds its rows as
reading them back should give them.
"""

import json
import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import pytest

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
    ActionRecord,
    AdapterEvent,
    OverrideRecord,
    Recording,
    SessionRecord,
    Store,
    StoreError,
    ToolCallRecord,
    Trace,
    default_db_path,
    load_recording,
)
from warden.store import SessionLog as StoredSessionLog

T0 = 1_796_169_600.25  # 2026-12-02T00:00:00.25Z
SID = "2026-12-02-physics"
OKULAR = "app-okular-11.scope"
CHROMIUM = "app-chromium-12.scope"
GAME = "app-steam-1234.scope"
DISCORD = "app-discord-7.scope"

PROFILE = TaskProfile(
    task="physics worksheet",
    minutes=45,
    allowed_apps=["okular", "obsidian"],
    allowed_domains=["wikipedia.org"],
    keywords=["physics", "kinematics"],
    forbidden=["steam", "youtube shorts"],
)
START = SessionState(session_id=SID, task=PROFILE, started_at=T0, ends_at=T0 + 45 * 60)

OKULAR_APP = App(
    app_id=OKULAR,
    name="okular",
    pids=[2101],
    cpu_pct=1.5,
    rss_mb=180.0,
    gpu_pct=None,
    is_game_likely=False,
    game_markers=[],
    first_seen=T0 - 600,
    focused=True,
    title="worksheet-3.pdf",
    own_scope=True,
)
CHROMIUM_APP = App(
    app_id=CHROMIUM,
    name="chromium",
    pids=[2200, 2201, 2202],
    cpu_pct=12.0,
    rss_mb=900.0,
    gpu_pct=3.5,
    is_game_likely=False,
    game_markers=[],
    first_seen=T0 - 900,
    own_scope=True,
)
GAME_APP = App(
    app_id=GAME,
    name="Elden Ring",
    pids=[4242, 4243],
    cpu_pct=87.5,
    rss_mb=6144.0,
    gpu_pct=93.25,
    is_game_likely=True,
    game_markers=["steam_app_id=1245620", "proton"],
    first_seen=T0 + 60,
    focused=True,
    title="ELDEN RING™",
    own_scope=True,
)
OKULAR_IN_BACKGROUND = OKULAR_APP.model_copy(update={"focused": False, "title": None})

SESSION_START = Trigger(kind="session_start", app_id=None, ts=T0 + 1)
NEW_GAME = Trigger(
    kind="new_app",
    app_id=GAME,
    ts=T0 + 61,
    detail={"gpu_pct": 93.25, "markers": ["steam_app_id=1245620", "proton"], "previous": None},
)
PERIODIC = Trigger(kind="periodic", app_id=None, ts=T0 + 301)
GAME_OFF = Verdict(
    app_id=GAME,
    ts=T0 + 62.75,
    verdict="off",
    reason="a Steam game during a physics worksheet",
    source="agent",
)
WIKIPEDIA_ON = Verdict(
    app_id="en.wikipedia.org",
    ts=T0 + 3.5,
    verdict="on",
    reason="allowed domain",
    source="profile",
    scope="domain",
)
NOTIFY = Action(kind="notify", app_id=GAME, message="Is this part of the physics worksheet?")
FREEZE = Action(kind="freeze", app_id=GAME)


@dataclass
class SessionLog:
    """Everything one session logs, as reading it back should give it."""

    start: SessionState
    latest: SessionState
    ended_at: float
    snapshots: list[AppTable]
    events: list[AdapterEvent]
    triggers: list[Trigger]
    verdicts: list[Verdict]
    actions: list[ActionRecord]
    overrides: list[OverrideRecord]
    traces: list[Trace]


FAKE = SessionLog(
    start=START,
    latest=SessionState(
        session_id=SID,
        task=PROFILE,
        started_at=T0,
        ends_at=T0 + 45 * 60,
        verdicts={GAME: GAME_OFF, "en.wikipedia.org": WIKIPEDIA_ON},
        offtask_since={GAME: T0 + 61},
        strikes={GAME: 3},
        frozen={GAME, DISCORD},
        passes=[Pass(app_id=DISCORD, until=T0 + 840, reason="group project call")],
        overrides_used=1,
    ),
    ended_at=T0 + 1800.5,
    snapshots=[
        AppTable(ts=T0 + 1, apps=[OKULAR_APP, CHROMIUM_APP]),
        AppTable(
            ts=T0 + 3,
            apps=[
                OKULAR_IN_BACKGROUND,
                CHROMIUM_APP.model_copy(update={"focused": True, "title": "Kinematics — Wiki"}),
            ],
        ),
        AppTable(ts=T0 + 61, apps=[OKULAR_IN_BACKGROUND, CHROMIUM_APP, GAME_APP]),
    ],
    events=[
        AdapterEvent(
            kind="focus", ts=T0 + 2, data={"pid": 2200, "title": "Kinematics — Wiki", "ts": T0 + 2}
        ),
        AdapterEvent(
            kind="browser_tab",
            ts=T0 + 2.5,
            data={
                "ts": T0 + 2.5,
                "domain": "en.wikipedia.org",
                "path": "/wiki/Kinematics",
                "title": "Kinematics — Wikipedia",
                "tab_id": 17,
                "focused": True,
            },
        ),
        AdapterEvent(
            kind="focus", ts=T0 + 60.5, data={"pid": 4242, "title": "ELDEN RING™", "ts": T0 + 60.5}
        ),
    ],
    triggers=[
        SESSION_START,
        Trigger(kind="focus_change", app_id=CHROMIUM, ts=T0 + 3),
        NEW_GAME,
        PERIODIC,
    ],
    verdicts=[WIKIPEDIA_ON, GAME_OFF],
    actions=[
        ActionRecord(ts=T0 + 81, action=NOTIFY, dry_run=True),
        ActionRecord(
            ts=T0 + 181,
            action=FREEZE,
            dry_run=False,
            result={"ok": True, "how": "systemctl --user freeze"},
        ),
        ActionRecord(
            ts=T0 + 200,
            action=Action(
                kind="redirect_tab",
                app_id=CHROMIUM,
                message="Back to the physics worksheet",
                tab_id=17,
            ),
            dry_run=True,
            result="dry run: not sent",
        ),
    ],
    overrides=[
        OverrideRecord(
            ts=T0 + 240, app_id=DISCORD, action="grant", minutes=10, reason="group project call"
        ),
        OverrideRecord(
            ts=T0 + 1800, app_id=None, action="end_session", minutes=None, reason="worksheet done"
        ),
    ],
    traces=[
        Trace(
            ts=T0 + 61,
            trigger=NEW_GAME,
            prompt_version="warden-v1",
            tool_calls=[
                ToolCallRecord(
                    name="inspect_app",
                    args={"app_id": GAME},
                    result={"markers": ["steam_app_id=1245620", "proton"], "gpu_pct": 93.25},
                ),
                ToolCallRecord(
                    name="remember_verdict",
                    args={"app_id": GAME, "verdict": "off", "reason": "a game", "scope": "app"},
                    result="ok",
                ),
                ToolCallRecord(
                    name="notify",
                    args={"app_id": GAME, "message": "Is this part of the physics worksheet?"},
                ),
            ],
            action=NOTIFY,
            latency_s=1.84,
        ),
        Trace(
            ts=T0 + 301,
            trigger=PERIODIC,
            prompt_version="warden-v1",
            latency_s=3.0,
            error="model timed out after 3 s",
        ),
    ],
)


def log_everything(store: Store, log: SessionLog) -> None:
    """Log a whole session through the public API, the way the daemon and agent will."""
    sid = log.start.session_id
    store.log_session(log.start)
    for table in log.snapshots:
        store.log_snapshot(sid, table)
    for event in log.events:
        store.log_event(sid, event.kind, event.data, ts=event.ts)
    for trigger in log.triggers:
        store.log_trigger(sid, trigger)
    for verdict in log.verdicts:
        store.log_verdict(sid, verdict)
    for record in log.actions:
        store.log_action(
            sid, record.action, ts=record.ts, dry_run=record.dry_run, result=record.result
        )
    for override in log.overrides:
        store.log_override(
            sid,
            ts=override.ts,
            app_id=override.app_id,
            action=override.action,
            minutes=override.minutes,
            reason=override.reason,
        )
    for trace in log.traces:
        store.log_trace(sid, trace)
    store.log_session(log.latest)
    store.end_session(sid, ts=log.ended_at)


def test_a_logged_session_reads_back_unchanged(tmp_path):
    path = tmp_path / "warden.db"
    with Store(path) as store:
        log_everything(store, FAKE)
    with Store(path) as store:  # a fresh connection: everything comes back from the file
        assert store.session(SID) == SessionRecord(state=FAKE.latest, ended_at=FAKE.ended_at)
        assert store.snapshots(SID) == FAKE.snapshots
        assert store.events(SID) == FAKE.events
        assert store.triggers(SID) == FAKE.triggers
        assert store.verdicts(SID) == FAKE.verdicts
        assert store.actions(SID) == FAKE.actions
        assert store.overrides(SID) == FAKE.overrides
        assert store.traces(SID) == FAKE.traces


def test_a_recorded_session_loads_without_the_database(tmp_path):
    db_dir = tmp_path / "db"
    db_dir.mkdir()
    with Store(db_dir / "warden.db") as store:
        log_everything(store, FAKE)
        store.record_session(tmp_path / "recording")
    shutil.rmtree(db_dir)
    assert load_recording(tmp_path / "recording") == Recording(
        session=FAKE.start,  # as the session started: no verdicts, strikes or passes yet
        ended_at=FAKE.ended_at,
        snapshots=FAKE.snapshots,
        events=FAKE.events,
    )


def read_json_lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_a_recording_is_plain_json_files(tmp_path):
    # The format the module docstring documents, read with nothing but the json module.
    with Store(tmp_path / "warden.db") as store:
        log_everything(store, FAKE)
        assert store.record_session(tmp_path / "rec") == SID
    rec = tmp_path / "rec"
    assert sorted(path.name for path in rec.iterdir()) == [
        "events.jsonl",
        "session.json",
        "snapshots.jsonl",
    ]
    header = json.loads((rec / "session.json").read_text(encoding="utf-8"))
    assert (header["format"], header["ended_at"]) == (1, T0 + 1800.5)
    assert header["session"]["session_id"] == SID
    assert header["session"]["task"]["task"] == "physics worksheet"
    assert (header["session"]["strikes"], header["session"]["frozen"]) == ({}, [])
    snapshots = read_json_lines(rec / "snapshots.jsonl")
    assert [(line["ts"], len(line["apps"])) for line in snapshots] == [
        (T0 + 1, 2),
        (T0 + 3, 2),
        (T0 + 61, 3),
    ]
    assert snapshots[2]["apps"][2]["title"] == "ELDEN RING™"
    events = read_json_lines(rec / "events.jsonl")
    assert [(line["kind"], line["ts"]) for line in events] == [
        ("focus", T0 + 2),
        ("browser_tab", T0 + 2.5),
        ("focus", T0 + 60.5),
    ]
    assert events[1]["data"] == {
        "ts": T0 + 2.5,
        "domain": "en.wikipedia.org",
        "path": "/wiki/Kinematics",
        "title": "Kinematics — Wikipedia",
        "tab_id": 17,
        "focused": True,
    }


def test_default_db_path_follows_xdg_data_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert default_db_path() == tmp_path / "warden" / "warden.db"


@pytest.mark.parametrize("xdg", [None, "", "relative/dir"], ids=["unset", "empty", "relative"])
def test_default_db_path_falls_back_to_local_share(tmp_path, monkeypatch, xdg):
    monkeypatch.setenv("HOME", str(tmp_path))
    if xdg is None:
        monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    else:
        monkeypatch.setenv("XDG_DATA_HOME", xdg)
    assert default_db_path() == tmp_path / ".local" / "share" / "warden" / "warden.db"


def test_a_store_without_a_path_opens_the_default_db(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))  # set after import: read at call time
    with Store() as store:
        store.log_session(START)
    with Store(tmp_path / "warden" / "warden.db") as store:
        assert store.session(SID) == SessionRecord(state=START, ended_at=None)


def periodic(ts, app_id=None):
    return Trigger(kind="periodic", app_id=app_id, ts=ts)


def test_threads_can_share_one_store(tmp_path):
    # The daemon may hand store calls to worker threads (asyncio.to_thread).
    with Store(tmp_path / "warden.db") as store:
        store.log_session(START)

        def log_fifty(worker):
            for i in range(50):
                store.log_trigger(SID, periodic(T0 + i, app_id=f"worker-{worker}"))

        def read_ten(_):
            for _ in range(10):
                assert all(trigger.kind == "periodic" for trigger in store.triggers(SID))

        with ThreadPoolExecutor(max_workers=8) as pool:
            jobs = [pool.submit(log_fifty, w) for w in range(4)]
            jobs += [pool.submit(read_ten, r) for r in range(4)]
            for job in jobs:
                job.result()  # re-raises anything a thread raised
        assert len(store.triggers(SID)) == 200


def test_two_stores_on_one_file_can_log_at_once(tmp_path):
    with Store(tmp_path / "warden.db") as first, Store(tmp_path / "warden.db") as second:
        first.log_session(START)

        def log_hundred(store):
            for i in range(100):
                store.log_trigger(SID, periodic(T0 + i))

        with ThreadPoolExecutor(max_workers=2) as pool:
            for job in [pool.submit(log_hundred, store) for store in (first, second)]:
                job.result()
        assert len(second.triggers(SID)) == 200


def test_logging_goes_on_while_another_connection_reads(tmp_path):
    # `warden explain`, or the sqlite3 shell at Checkpoint C, may read while the daemon logs.
    path = tmp_path / "warden.db"
    with Store(path) as store:
        store.log_session(START)
        reader = sqlite3.connect(path, autocommit=True)
        try:
            reader.execute("BEGIN")
            assert reader.execute("SELECT count(*) FROM triggers").fetchone() == (0,)
            store.log_trigger(SID, SESSION_START)  # must not wait for the reader to finish
            reader.execute("COMMIT")
        finally:
            reader.close()
        assert store.triggers(SID) == [SESSION_START]


def session_starting(session_id, started_at):
    return SessionState(
        session_id=session_id, task=PROFILE, started_at=started_at, ends_at=started_at + 2700
    )


def test_reads_filter_by_session_and_time_window(tmp_path):
    # `warden explain 10:42` asks for a window; the daily summary for a day across sessions.
    with Store(tmp_path / "warden.db") as store:
        for session_id, start in (("morning", T0), ("evening", T0 + 100)):
            store.log_session(session_starting(session_id, start))
            for offset in (0, 10, 20):
                store.log_trigger(session_id, periodic(start + offset))

        def times(triggers):
            return [trigger.ts - T0 for trigger in triggers]

        assert times(store.triggers("morning")) == [0, 10, 20]
        assert times(store.triggers()) == [0, 10, 20, 100, 110, 120]
        assert times(store.triggers(since=T0 + 10, until=T0 + 110)) == [10, 20, 100]
        assert times(store.triggers("evening", since=T0 + 110)) == [110, 120]


def test_rows_read_back_in_time_order_however_they_were_logged(tmp_path):
    # Adapters stamp their own events, so they can arrive a little out of order.
    with Store(tmp_path / "warden.db") as store:
        store.log_session(START)
        for offset in (3, 1, 2):
            store.log_event(SID, "focus", {"pid": offset}, ts=T0 + offset)
        store.record_session(tmp_path / "rec")
        assert [event.data["pid"] for event in store.events(SID)] == [1, 2, 3]
    assert [event.data["pid"] for event in load_recording(tmp_path / "rec").events] == [1, 2, 3]


def test_sessions_are_listed_by_start_time(tmp_path):
    with Store(tmp_path / "warden.db") as store:
        for session_id, start in (("noon", T0 + 50), ("morning", T0), ("evening", T0 + 100)):
            store.log_session(session_starting(session_id, start))
        store.end_session("morning", ts=T0 + 40)

        def ids(records):
            return [record.state.session_id for record in records]

        assert ids(store.sessions()) == ["morning", "noon", "evening"]
        assert ids(store.sessions(since=T0 + 50)) == ["noon", "evening"]
        assert ids(store.sessions(until=T0 + 50)) == ["morning"]
        assert [record.ended_at for record in store.sessions()] == [T0 + 40, None, None]


def test_rows_need_their_session_logged_first(tmp_path):
    with Store(tmp_path / "warden.db") as store:
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            store.log_trigger("never-started", SESSION_START)
        assert store.triggers() == []


def test_a_session_ends_once(tmp_path):
    with Store(tmp_path / "warden.db") as store:
        store.log_session(START)
        store.end_session(SID, ts=T0 + 600)  # `warden stop`...
        store.end_session(SID, ts=T0 + 605)  # ...then the service's own cleanup
        assert store.session(SID) == SessionRecord(state=START, ended_at=T0 + 600)


def test_an_unknown_session_reads_as_none_and_cannot_be_ended(tmp_path):
    with Store(tmp_path / "warden.db") as store:
        assert store.session("nope") is None
        with pytest.raises(KeyError, match="nope"):
            store.end_session("nope", ts=T0)


def test_record_session_defaults_to_the_session_that_started_last(tmp_path):
    with Store(tmp_path / "warden.db") as store:
        store.log_session(session_starting("morning", T0))
        store.log_session(session_starting("evening", T0 + 3600))
        store.log_session(session_starting("noon", T0 + 1800))  # logged last, started earlier
        assert store.record_session(tmp_path / "latest") == "evening"
        assert store.record_session(tmp_path / "chosen", session_id="noon") == "noon"
    assert load_recording(tmp_path / "latest").session.session_id == "evening"
    assert load_recording(tmp_path / "chosen").session.session_id == "noon"


def test_record_session_will_not_overwrite_files(tmp_path):
    rec = tmp_path / "rec"
    rec.mkdir()
    (rec / "notes.txt").write_text("keep me")
    with Store(tmp_path / "warden.db") as store:
        store.log_session(START)
        with pytest.raises(FileExistsError, match="rec"):
            store.record_session(rec)
    assert [path.name for path in rec.iterdir()] == ["notes.txt"]


def test_record_session_needs_a_session(tmp_path):
    with Store(tmp_path / "warden.db") as store:
        with pytest.raises(LookupError, match="no session"):
            store.record_session(tmp_path / "none")
        store.log_session(START)
        with pytest.raises(KeyError, match="nope"):
            store.record_session(tmp_path / "unknown", session_id="nope")
    assert not (tmp_path / "none").exists()
    assert not (tmp_path / "unknown").exists()


def test_load_recording_refuses_another_format(tmp_path):
    with Store(tmp_path / "warden.db") as store:
        store.log_session(START)
        store.record_session(tmp_path / "rec")
    header_path = tmp_path / "rec" / "session.json"
    header = json.loads(header_path.read_text(encoding="utf-8"))
    header_path.write_text(json.dumps({**header, "format": 2}), encoding="utf-8")
    with pytest.raises(ValueError, match="format 2"):
        load_recording(tmp_path / "rec")


def test_a_database_from_a_newer_warden_is_refused(tmp_path):
    path = tmp_path / "warden.db"
    Store(path).close()
    newer = sqlite3.connect(path)  # what a later Warden with a changed schema would leave
    newer.execute("PRAGMA user_version = 2")
    newer.close()
    with pytest.raises(StoreError, match="version 2"):
        Store(path)


def test_timeline_merges_snapshots_and_events_in_time_order():
    first = AppTable(ts=T0 + 1, apps=[OKULAR_APP])
    second = AppTable(ts=T0 + 3, apps=[GAME_APP])
    focus = AdapterEvent(kind="focus", ts=T0 + 2, data={"pid": 4242})
    tab = AdapterEvent(kind="browser_tab", ts=T0 + 3, data={"tab_id": 17})
    recording = Recording(
        session=START, ended_at=None, snapshots=[first, second], events=[focus, tab]
    )
    # At equal ts the event goes first: a snapshot taken at that moment already reflects it.
    assert recording.timeline() == [first, focus, tab, second]


@dataclass
class FocusEvent:  # stands in for Chunk 9's event type, which arrives in Wave 2
    pid: int
    title: str | None
    ts: float


def test_event_data_can_be_a_model_a_dataclass_or_a_mapping(tmp_path):
    tab = BrowserTab(
        ts=T0 + 2.5,
        domain="en.wikipedia.org",
        path="/wiki/Kinematics",
        title="Kinematics — Wikipedia",
        tab_id=17,
        focused=True,
    )
    with Store(tmp_path / "warden.db") as store:
        store.log_session(START)
        store.log_event(SID, "browser_tab", tab, ts=tab.ts)
        store.log_event(
            SID, "focus", FocusEvent(pid=4242, title="ELDEN RING™", ts=T0 + 60), ts=T0 + 60
        )
        store.log_event(SID, "focus", {"pid": 2101, "title": None, "ts": T0 + 90}, ts=T0 + 90)
        events = store.events(SID)
    assert [event.data for event in events] == [
        {
            "ts": T0 + 2.5,
            "domain": "en.wikipedia.org",
            "path": "/wiki/Kinematics",
            "title": "Kinematics — Wikipedia",
            "tab_id": 17,
            "focused": True,
            "audible": False,
        },
        {"pid": 4242, "title": "ELDEN RING™", "ts": T0 + 60},
        {"pid": 2101, "title": None, "ts": T0 + 90},
    ]
    assert BrowserTab.model_validate(events[0].data) == tab  # what a replay does with it


@pytest.mark.parametrize(
    "data",
    [[4242, "ELDEN RING™"], "focus", object(), {"pid": object()}],
    ids=["list", "str", "object", "dict-holding-an-object"],
)
def test_event_data_must_be_a_json_object(tmp_path, data):
    with Store(tmp_path / "warden.db") as store:
        store.log_session(START)
        with pytest.raises(TypeError, match="JSON"):
            store.log_event(SID, "focus", data, ts=T0)
        assert store.events(SID) == []


@dataclass
class ActuatorReport:  # stands in for Chunk 8's ActionResult
    ok: bool
    detail: str


def test_an_actuator_report_is_kept_as_json(tmp_path):
    with Store(tmp_path / "warden.db") as store:
        store.log_session(START)
        store.log_action(
            SID, FREEZE, ts=T0 + 181, dry_run=False, result=ActuatorReport(ok=True, detail="frozen")
        )
        assert store.actions(SID) == [
            ActionRecord(
                ts=T0 + 181, action=FREEZE, dry_run=False, result={"ok": True, "detail": "frozen"}
            )
        ]


def test_checkpoint_c_query_lists_the_latest_triggers(tmp_path):
    # BUILD_RUNBOOK Checkpoint C reads the triggers table with the sqlite3 shell.
    path = tmp_path / "warden.db"
    with Store(path) as store:
        log_everything(store, FAKE)
    shell = sqlite3.connect(path)
    try:
        rows = shell.execute(
            "select kind, app_id, ts from triggers order by ts desc limit 20;"
        ).fetchall()
    finally:
        shell.close()
    assert rows == [
        ("periodic", None, T0 + 301),
        ("new_app", GAME, T0 + 61),
        ("focus_change", CHROMIUM, T0 + 3),
        ("session_start", None, T0 + 1),
    ]


# --- Chunk 18: reading the log back, read-only ------------------------------------------------


def test_a_read_only_store_reads_what_a_writer_logged(tmp_path):
    path = tmp_path / "warden.db"
    with Store(path) as writer:
        log_everything(writer, FAKE)
        with Store(path, read_only=True) as reader:
            assert reader.session(SID) == SessionRecord(state=FAKE.latest, ended_at=FAKE.ended_at)
            assert reader.traces(SID) == FAKE.traces
            writer.log_trigger(SID, periodic(T0 + 601))  # the daemon goes on logging meanwhile
            assert reader.triggers(SID)[-1] == periodic(T0 + 601)


def test_a_read_only_store_writes_nothing(tmp_path):
    path = tmp_path / "warden.db"
    with Store(path) as writer:
        writer.log_session(START)
    with Store(path, read_only=True) as reader:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            reader.log_trigger(SID, periodic(T0 + 5))
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            reader.end_session(SID, ts=T0 + 10)
    with Store(path) as store:
        assert store.triggers(SID) == []
        assert store.session(SID) == SessionRecord(state=START, ended_at=None)


def test_a_read_only_store_never_creates_the_file(tmp_path):
    path = tmp_path / "nothing" / "warden.db"
    with pytest.raises(StoreError, match="can't read"):
        Store(path, read_only=True)
    assert not path.parent.exists()


def test_a_read_only_store_refuses_an_empty_or_foreign_file(tmp_path):
    empty = tmp_path / "empty.db"
    empty.touch()
    with pytest.raises(StoreError, match="no Warden data"):
        Store(empty, read_only=True)
    assert empty.stat().st_size == 0
    newer = tmp_path / "newer.db"
    Store(newer).close()
    conn = sqlite3.connect(newer)
    conn.execute("PRAGMA user_version = 2")
    conn.close()
    with pytest.raises(StoreError, match="version 2"):
        Store(newer, read_only=True)
    junk = tmp_path / "junk.db"
    junk.write_text("not a database at all, just some text that is long enough " * 20)
    with pytest.raises(StoreError, match="can't read"):
        Store(junk, read_only=True)


def test_session_log_holds_everything_one_session_logged(tmp_path):
    path = tmp_path / "warden.db"
    with Store(path) as store:
        log_everything(store, FAKE)
        other = START.model_copy(update={"session_id": "other", "started_at": T0 + 5000})
        store.log_session(other)
        store.log_trigger("other", periodic(T0 + 5001))
    with Store(path, read_only=True) as store:
        log = store.session_log(SID)
        assert store.session_log("nope") is None
    assert log == StoredSessionLog(
        session=SessionRecord(state=FAKE.latest, ended_at=FAKE.ended_at),
        snapshots=FAKE.snapshots,
        events=FAKE.events,
        triggers=FAKE.triggers,
        verdicts=FAKE.verdicts,
        actions=FAKE.actions,
        overrides=FAKE.overrides,
        traces=FAKE.traces,
    )
