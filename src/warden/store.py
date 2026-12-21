"""SQLite store (Chunk 5): what happens in each session, and recordings to replay it.

``Store`` logs sessions, app-table snapshots, adapter events, triggers, verdicts, actions,
overrides and agent traces to ``$XDG_DATA_HOME/warden/warden.db``, normally
``~/.local/share/warden/warden.db``. Log a session (``log_session``) before anything else
in it, since every other row refers to it. The readers (``snapshots()``, ``triggers()``
and so on) give back models equal to the ones logged, in time order, for one session or
all of them, optionally within a ``since <= ts < until`` window.

Every table keeps the whole record as JSON in its ``json`` column, next to ``session_id``,
``ts`` (Unix seconds) and a few columns for queries (``_SCHEMA`` below), so the sqlite3
shell works too::

    sqlite3 ~/.local/share/warden/warden.db \\
        "select kind, app_id, ts from triggers order by ts desc limit 20;"

The API is synchronous and each call is short. A Store holds one connection behind a lock,
so threads may share it (the daemon can call it through ``asyncio.to_thread``). The file
runs in WAL mode, so other processes, such as ``warden explain`` or the sqlite3 shell, can
read while the daemon writes. A file with another schema version is refused (StoreError).

``Store(path, read_only=True)`` only reads: it never creates the file, its directory or the
tables, and every write fails. ``warden explain`` and ``warden summary`` open it that way,
and read one session's rows at once with ``session_log(session_id)``.

Recordings
----------
``Store.record_session(dir)`` writes one session as plain files, and ``load_recording(dir)``
reads them back with no database. Format 1 is three files in one directory::

    session.json     {"format": 1,
                      "session": <SessionState as first logged, i.e. as the session started>,
                      "ended_at": <Unix seconds, or null if it hadn't ended>}
    snapshots.jsonl  one AppTable per line, as model_dump_json() writes it, in ts order
    events.jsonl     one adapter event per line, in ts order:
                     {"kind": "browser_tab", "ts": 1796169602.75, "data": {...}}

An event's ``kind`` names what its ``data`` holds, e.g. "focus" for a focus adapter event
(Chunk 9) or "browser_tab" for a ``BrowserTab`` (Chunk 10), which ``data`` holds as JSON.
``Recording.timeline()`` merges both files in the order a replay feeds them: by ts, and at
equal ts an event before a snapshot. A recording holds window titles, tab titles and
domains as they were logged, so read it before committing it as a test fixture.
"""

import json
import os
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import TracebackType
from typing import Any, Final, Self

from pydantic import BaseModel, Field, JsonValue, TypeAdapter

from warden.models import Action, AppTable, SessionState, Trigger, Verdict, WardenModel

RECORDING_FORMAT: Final = 1
_SESSION_FILE: Final = "session.json"
_SNAPSHOTS_FILE: Final = "snapshots.jsonl"
_EVENTS_FILE: Final = "events.jsonl"

_SCHEMA_VERSION: Final = 1  # PRAGMA user_version of a database this module created
_BUSY_TIMEOUT_S: Final = 5.0  # how long a write waits while another connection writes


class StoreError(Exception):
    """The database can't be used, e.g. a newer Warden wrote it. The message names the file."""


class SessionRecord(WardenModel):
    """A session as the store holds it."""

    state: SessionState  # as last logged
    ended_at: float | None  # None until end_session; SessionState.ends_at is the planned end


class AdapterEvent(WardenModel):
    """Something a focus adapter or the browser extension reported."""

    kind: str  # what data holds, e.g. "focus" (Chunk 9) or "browser_tab" (a BrowserTab, Chunk 10)
    ts: float
    data: dict[str, JsonValue]


class ActionRecord(WardenModel):
    """An action as it was carried out, or only logged under dry_run."""

    ts: float
    action: Action
    dry_run: bool  # True: logged only, nothing ran
    result: JsonValue = None  # what the actuator reported, as JSON


class OverrideRecord(WardenModel):
    """One override decision (Chunk 14's submit_decision, or `warden end`)."""

    ts: float
    app_id: str | None
    action: str  # "grant", "deny", "end_session" or "pause"
    minutes: float | None  # the pass granted, after clamping; None when there is none
    reason: str


class ToolCallRecord(WardenModel):
    """One tool call the model made during a wake, and what the harness answered."""

    name: str
    args: dict[str, JsonValue] = Field(default_factory=dict)
    result: JsonValue = None  # what the tool returned to the model, refusals included


class Trace(WardenModel):
    """One agent wake: Chunk 13 logs one per wake."""

    ts: float  # when the wake started
    trigger: Trigger
    prompt_version: str
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    action: Action | None = None  # the wake's final action; None if it took none
    latency_s: float
    error: str | None = None  # why the wake stopped early: model error, timeout, harness refusal


class SessionLog(WardenModel):
    """Everything logged about one session, each list in time order: what ``warden explain``
    and ``warden summary`` read (``Store.session_log``)."""

    session: SessionRecord
    snapshots: list[AppTable]
    events: list[AdapterEvent]
    triggers: list[Trigger]
    verdicts: list[Verdict]
    actions: list[ActionRecord]
    overrides: list[OverrideRecord]
    traces: list[Trace]


class Recording(WardenModel):
    """One session as ``Store.record_session`` wrote it: what a replay feeds through Warden."""

    session: SessionState  # as first logged, i.e. as the session started
    ended_at: float | None
    snapshots: list[AppTable]
    events: list[AdapterEvent]

    def timeline(self) -> list[AppTable | AdapterEvent]:
        """Snapshots and events in the order a replay feeds them: by ts, and at equal ts
        events first, since a snapshot taken at that moment already reflects them."""
        merged: list[AppTable | AdapterEvent] = [*self.events, *self.snapshots]
        return sorted(merged, key=lambda item: (item.ts, isinstance(item, AppTable)))


def default_db_path() -> Path:
    """``$XDG_DATA_HOME/warden/warden.db``; ``~/.local/share`` stands in when the variable is
    unset, empty or relative, as the XDG base-directory spec says."""
    xdg = Path(os.environ.get("XDG_DATA_HOME", ""))
    base = xdg if xdg.is_absolute() else Path.home() / ".local" / "share"
    return base / "warden" / "warden.db"


class Store:
    """Warden's log of sessions, in one SQLite file (see the module docstring)."""

    def __init__(self, path: Path | str | None = None, *, read_only: bool = False) -> None:
        """Open the database at ``path`` (``default_db_path()`` when None), creating the file
        and its directory if needed. Raises StoreError for a file with another schema.

        ``read_only``: open an existing file only to read it. Nothing is created, every
        write raises ``sqlite3.OperationalError``, and a file that is missing, isn't a
        database or holds no Warden tables raises StoreError."""
        self.path = default_db_path() if path is None else Path(path)
        self._lock = threading.RLock()
        if read_only:
            self._conn = self._open_read_only()
            return
        # 0o700: the log holds window titles, tab titles and the user's tasks.
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            self.path, timeout=_BUSY_TIMEOUT_S, autocommit=True, check_same_thread=False
        )
        try:
            self._conn.execute("PRAGMA journal_mode = WAL")
            # WAL's usual partner: commits skip the fsync; a power cut can lose the last
            # few rows but never corrupts the file.
            self._conn.execute("PRAGMA synchronous = NORMAL")
            self._conn.execute("PRAGMA foreign_keys = ON")  # no rows for an unlogged session
            self._create_schema()
        except BaseException:
            self._conn.close()
            raise

    def _open_read_only(self) -> sqlite3.Connection:
        uri = f"{self.path.absolute().as_uri()}?mode=ro"  # as_uri escapes "?" and "#"
        try:
            conn = sqlite3.connect(
                uri, uri=True, timeout=_BUSY_TIMEOUT_S, autocommit=True, check_same_thread=False
            )
        except sqlite3.Error as e:
            raise StoreError(f"{self.path}: can't read it ({e})") from e
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            tables = conn.execute("SELECT count(*) FROM sqlite_schema").fetchone()[0]
        except sqlite3.Error as e:
            conn.close()
            raise StoreError(f"{self.path}: can't read it ({e})") from e
        if version == 0 and tables == 0:
            conn.close()
            raise StoreError(f"{self.path} holds no Warden data yet")
        if version != _SCHEMA_VERSION:
            conn.close()
            raise StoreError(
                f"{self.path}: database schema version {version}, but this Warden reads"
                f" version {_SCHEMA_VERSION}; was it written by a newer Warden?"
            )
        return conn

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    # Sessions

    def log_session(self, state: SessionState) -> None:
        """Save a session's state. Log it when the session starts, before anything else in
        it, and again whenever it changes; the first state logged is the one a recording
        replays from."""
        state_json = state.model_dump_json()
        self._write(
            """
            INSERT INTO sessions (session_id, task, started_at, ends_at, start_state, state)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (session_id) DO UPDATE SET
                task = excluded.task,
                started_at = excluded.started_at,
                ends_at = excluded.ends_at,
                state = excluded.state
            """,
            (
                state.session_id,
                state.task.task,
                state.started_at,
                state.ends_at,
                state_json,
                state_json,
            ),
        )

    def end_session(self, session_id: str, *, ts: float) -> None:
        """Record when a session ended. A session ends once: later calls change nothing.
        Raises KeyError if the session was never logged."""
        touched = self._write(
            "UPDATE sessions SET ended_at = coalesce(ended_at, ?) WHERE session_id = ?",
            (ts, session_id),
        )
        if not touched:
            raise KeyError(session_id)

    def session(self, session_id: str) -> SessionRecord | None:
        """The session's last logged state and when it ended; None if it was never logged."""
        rows = self._fetch(
            "SELECT state, ended_at FROM sessions WHERE session_id = ?", (session_id,)
        )
        return _session_record(*rows[0]) if rows else None

    def sessions(
        self, *, since: float | None = None, until: float | None = None
    ) -> list[SessionRecord]:
        """Sessions that started in the window (since <= started_at < until), oldest first."""
        where, params = _where(None, since, until, ts_column="started_at")
        rows = self._fetch(
            f"SELECT state, ended_at FROM sessions{where} ORDER BY started_at, rowid", params
        )
        return [_session_record(*row) for row in rows]

    # What happens during a session

    def log_snapshot(self, session_id: str, table: AppTable) -> None:
        self._insert("snapshots", session_id, table, ts=table.ts)

    def log_event(self, session_id: str, kind: str, data: object, *, ts: float) -> None:
        """Log an adapter event. ``data`` is a pydantic model, a dataclass or a mapping, and
        is kept as a JSON object; ``kind`` names what it is, e.g. "focus" or "browser_tab".
        Raises TypeError for data that isn't a JSON object."""
        event = AdapterEvent(kind=kind, ts=ts, data=_json_object(data, "event data"))
        self._insert("events", session_id, event, ts=ts, kind=kind)

    def log_trigger(self, session_id: str, trigger: Trigger) -> None:
        self._insert(
            "triggers", session_id, trigger, ts=trigger.ts, kind=trigger.kind, app_id=trigger.app_id
        )

    def log_verdict(self, session_id: str, verdict: Verdict) -> None:
        self._insert(
            "verdicts",
            session_id,
            verdict,
            ts=verdict.ts,
            app_id=verdict.app_id,
            verdict=verdict.verdict,
            source=verdict.source,
        )

    def log_action(
        self,
        session_id: str,
        action: Action,
        *,
        ts: float,
        dry_run: bool,
        result: object = None,
    ) -> None:
        """Log an action. ``dry_run`` says whether it only got logged; ``result`` is what the
        actuator reported (a model, dataclass or JSON value), kept as JSON."""
        record = ActionRecord(ts=ts, action=action, dry_run=dry_run, result=_jsonable(result))
        self._insert(
            "actions",
            session_id,
            record,
            ts=ts,
            kind=action.kind,
            app_id=action.app_id,
            dry_run=dry_run,
        )

    def log_override(
        self,
        session_id: str,
        *,
        ts: float,
        app_id: str | None,
        action: str,
        minutes: float | None,
        reason: str,
    ) -> None:
        """Log an override decision: ``action`` is "grant", "deny", "end_session" or
        "pause" (a break, with its minutes)."""
        record = OverrideRecord(ts=ts, app_id=app_id, action=action, minutes=minutes, reason=reason)
        self._insert(
            "overrides",
            session_id,
            record,
            ts=ts,
            app_id=app_id,
            action=action,
            minutes=record.minutes,
            reason=reason,
        )

    def log_trace(self, session_id: str, trace: Trace) -> None:
        """Log one agent wake."""
        self._insert(
            "traces",
            session_id,
            trace,
            ts=trace.ts,
            trigger_kind=trace.trigger.kind,
            app_id=trace.trigger.app_id,
            prompt_version=trace.prompt_version,
            action_kind=None if trace.action is None else trace.action.kind,
            latency_s=trace.latency_s,
        )

    # Reading back. Every reader gives rows in time order. Pass a session_id for one
    # session's rows, and since/until for a window: since <= ts < until.

    def snapshots(
        self,
        session_id: str | None = None,
        *,
        since: float | None = None,
        until: float | None = None,
    ) -> list[AppTable]:
        return self._select("snapshots", AppTable, session_id, since, until)

    def events(
        self,
        session_id: str | None = None,
        *,
        since: float | None = None,
        until: float | None = None,
    ) -> list[AdapterEvent]:
        return self._select("events", AdapterEvent, session_id, since, until)

    def triggers(
        self,
        session_id: str | None = None,
        *,
        since: float | None = None,
        until: float | None = None,
    ) -> list[Trigger]:
        return self._select("triggers", Trigger, session_id, since, until)

    def verdicts(
        self,
        session_id: str | None = None,
        *,
        since: float | None = None,
        until: float | None = None,
    ) -> list[Verdict]:
        return self._select("verdicts", Verdict, session_id, since, until)

    def actions(
        self,
        session_id: str | None = None,
        *,
        since: float | None = None,
        until: float | None = None,
    ) -> list[ActionRecord]:
        return self._select("actions", ActionRecord, session_id, since, until)

    def overrides(
        self,
        session_id: str | None = None,
        *,
        since: float | None = None,
        until: float | None = None,
    ) -> list[OverrideRecord]:
        return self._select("overrides", OverrideRecord, session_id, since, until)

    def traces(
        self,
        session_id: str | None = None,
        *,
        since: float | None = None,
        until: float | None = None,
    ) -> list[Trace]:
        return self._select("traces", Trace, session_id, since, until)

    def session_log(self, session_id: str) -> SessionLog | None:
        """Every row one session logged, read in one transaction so the lists agree with
        each other; None if the session was never logged."""
        with self._transaction():
            record = self.session(session_id)
            if record is None:
                return None
            return SessionLog(
                session=record,
                snapshots=self.snapshots(session_id),
                events=self.events(session_id),
                triggers=self.triggers(session_id),
                verdicts=self.verdicts(session_id),
                actions=self.actions(session_id),
                overrides=self.overrides(session_id),
                traces=self.traces(session_id),
            )

    # Recordings

    def record_session(self, directory: Path | str, session_id: str | None = None) -> str:
        """Write a session's snapshots and adapter events into ``directory`` as plain files
        (format in the module docstring) and return the session's id. Records the session
        that started last unless ``session_id`` names one.

        Raises FileExistsError if ``directory`` holds anything, KeyError for an unknown
        ``session_id``, and LookupError when there is no session at all.
        """
        directory = Path(directory)
        if directory.exists() and any(directory.iterdir()):
            raise FileExistsError(f"{directory} is not empty; record into a new directory")
        with self._transaction():  # one read transaction: the files agree with each other
            if session_id is None:
                rows = self._fetch(
                    "SELECT session_id, start_state, ended_at FROM sessions"
                    " ORDER BY started_at DESC, rowid DESC LIMIT 1"
                )
                if not rows:
                    raise LookupError("no session to record")
            else:
                rows = self._fetch(
                    "SELECT session_id, start_state, ended_at FROM sessions WHERE session_id = ?",
                    (session_id,),
                )
                if not rows:
                    raise KeyError(session_id)
            recorded_id, start_state, ended_at = rows[0]
            snapshots = self._json_column("snapshots", recorded_id)
            events = self._json_column("events", recorded_id)

        directory.mkdir(parents=True, exist_ok=True)
        header = {
            "format": RECORDING_FORMAT,
            "session": json.loads(start_state),
            "ended_at": ended_at,
        }
        (directory / _SESSION_FILE).write_text(
            json.dumps(header, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        for name, lines in ((_SNAPSHOTS_FILE, snapshots), (_EVENTS_FILE, events)):
            (directory / name).write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
        return recorded_id

    # Plumbing: every use of the connection holds the lock.

    def _create_schema(self) -> None:
        """Create the tables in a new file; refuse a file with any other schema version."""
        version = self._fetch("PRAGMA user_version")[0][0]
        if version == 0:
            # IMMEDIATE takes the write lock up front, so of two Stores opening a new file
            # at once, only the first creates the tables.
            with self._transaction("BEGIN IMMEDIATE"):
                if self._fetch("PRAGMA user_version")[0][0] == 0:
                    self._conn.executescript(_SCHEMA)  # stays inside this transaction
                    self._conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
            version = self._fetch("PRAGMA user_version")[0][0]
        if version != _SCHEMA_VERSION:
            raise StoreError(
                f"{self.path}: database schema version {version}, but this Warden reads"
                f" version {_SCHEMA_VERSION}; was it written by a newer Warden?"
            )

    @contextmanager
    def _transaction(self, begin: str = "BEGIN") -> Iterator[None]:
        """Hold the lock and one transaction: committed if the block finishes, else rolled
        back. Several reads inside it see the same data."""
        with self._lock:
            self._conn.execute(begin)
            try:
                yield
            except BaseException:
                if self._conn.in_transaction:  # SQLite may already have rolled it back
                    self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def _write(self, sql: str, params: Sequence[object] = ()) -> int:
        """Run one statement that changes the database; return how many rows it touched."""
        with self._lock:
            return self._conn.execute(sql, params).rowcount

    def _fetch(self, sql: str, params: Sequence[object] = ()) -> list[Any]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def _insert(
        self, table: str, session_id: str, record: BaseModel, *, ts: float, **columns: object
    ) -> None:
        row = {"session_id": session_id, "ts": ts, **columns, "json": record.model_dump_json()}
        self._write(
            f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
            tuple(row.values()),
        )

    def _json_column(
        self,
        table: str,
        session_id: str | None,
        since: float | None = None,
        until: float | None = None,
    ) -> list[str]:
        where, params = _where(session_id, since, until)
        rows = self._fetch(f"SELECT json FROM {table}{where} ORDER BY ts, id", params)
        return [text for (text,) in rows]

    def _select[M: BaseModel](
        self,
        table: str,
        model: type[M],
        session_id: str | None,
        since: float | None,
        until: float | None,
    ) -> list[M]:
        texts = self._json_column(table, session_id, since, until)
        return [model.model_validate_json(text) for text in texts]


def load_recording(directory: Path | str) -> Recording:
    """Read a recording that ``Store.record_session`` wrote; needs no database. Raises
    ValueError for another format, and pydantic's ValidationError for a bad record."""
    directory = Path(directory)
    header = json.loads((directory / _SESSION_FILE).read_text(encoding="utf-8"))
    found = header.pop("format", None) if isinstance(header, dict) else None
    if found != RECORDING_FORMAT:
        raise ValueError(
            f"{directory}: recording format {found!r}; this Warden reads format {RECORDING_FORMAT}"
        )
    return Recording.model_validate(
        {
            **header,
            "snapshots": _read_json_lines(directory / _SNAPSHOTS_FILE),
            "events": _read_json_lines(directory / _EVENTS_FILE),
        }
    )


# Every table but sessions has the same frame: the session, a ts (Unix seconds), a few
# columns for queries, and the whole record as JSON, which is what the readers give back.
_SCHEMA: Final = """
CREATE TABLE sessions (
    session_id  TEXT PRIMARY KEY,
    task        TEXT NOT NULL,      -- what the user declared, e.g. "physics worksheet"
    started_at  REAL NOT NULL,
    ends_at     REAL NOT NULL,      -- planned end
    ended_at    REAL,               -- actual end; NULL until end_session
    start_state TEXT NOT NULL,      -- SessionState JSON as first logged
    state       TEXT NOT NULL       -- SessionState JSON as last logged
);
CREATE TABLE snapshots (
    id         INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions (session_id),
    ts         REAL NOT NULL,
    json       TEXT NOT NULL        -- AppTable
);
CREATE TABLE events (
    id         INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions (session_id),
    ts         REAL NOT NULL,
    kind       TEXT NOT NULL,
    json       TEXT NOT NULL        -- AdapterEvent
);
CREATE TABLE triggers (
    id         INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions (session_id),
    ts         REAL NOT NULL,
    kind       TEXT NOT NULL,
    app_id     TEXT,
    json       TEXT NOT NULL        -- Trigger
);
CREATE TABLE verdicts (
    id         INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions (session_id),
    ts         REAL NOT NULL,
    app_id     TEXT NOT NULL,
    verdict    TEXT NOT NULL,
    source     TEXT NOT NULL,
    json       TEXT NOT NULL        -- Verdict
);
CREATE TABLE actions (
    id         INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions (session_id),
    ts         REAL NOT NULL,
    kind       TEXT NOT NULL,
    app_id     TEXT,
    dry_run    INTEGER NOT NULL,    -- 1: logged only, nothing ran
    json       TEXT NOT NULL        -- ActionRecord
);
CREATE TABLE overrides (
    id         INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions (session_id),
    ts         REAL NOT NULL,
    app_id     TEXT,
    action     TEXT NOT NULL,
    minutes    REAL,
    reason     TEXT NOT NULL,
    json       TEXT NOT NULL        -- OverrideRecord
);
CREATE TABLE traces (
    id             INTEGER PRIMARY KEY,
    session_id     TEXT NOT NULL REFERENCES sessions (session_id),
    ts             REAL NOT NULL,
    trigger_kind   TEXT NOT NULL,
    app_id         TEXT,
    prompt_version TEXT NOT NULL,
    action_kind    TEXT,            -- NULL: the wake took no action
    latency_s      REAL NOT NULL,
    json           TEXT NOT NULL    -- Trace
);
CREATE INDEX snapshots_by_session ON snapshots (session_id, ts);
CREATE INDEX events_by_session ON events (session_id, ts);
CREATE INDEX triggers_by_session ON triggers (session_id, ts);
CREATE INDEX verdicts_by_session ON verdicts (session_id, ts);
CREATE INDEX actions_by_session ON actions (session_id, ts);
CREATE INDEX overrides_by_session ON overrides (session_id, ts);
CREATE INDEX traces_by_session ON traces (session_id, ts);
"""

_ANY: Final = TypeAdapter(Any)


def _jsonable(value: object) -> JsonValue:
    """``value`` as plain JSON data: pydantic models and dataclasses become dicts."""
    try:
        return _ANY.dump_python(value, mode="json")
    except ValueError as e:  # pydantic's PydanticSerializationError
        raise TypeError(f"can't store {type(value).__name__!r} data as JSON: {e}") from e


def _json_object(value: object, what: str) -> dict[str, JsonValue]:
    """``value`` (a pydantic model, dataclass or mapping) as a JSON object."""
    data = _jsonable(value)
    if not isinstance(data, dict):
        raise TypeError(
            f"{what} must be a JSON object (a pydantic model, dataclass or mapping),"
            f" not {type(value).__name__!r}"
        )
    return data


def _where(
    session_id: str | None, since: float | None, until: float | None, *, ts_column: str = "ts"
) -> tuple[str, list[object]]:
    """A WHERE clause (or "") and its parameters for the readers' filters."""
    clauses: list[str] = []
    params: list[object] = []
    for clause, value in (
        ("session_id = ?", session_id),
        (f"{ts_column} >= ?", since),
        (f"{ts_column} < ?", until),
    ):
        if value is not None:
            clauses.append(clause)
            params.append(value)
    return (f" WHERE {' AND '.join(clauses)}" if clauses else ""), params


def _session_record(state_json: str, ended_at: float | None) -> SessionRecord:
    return SessionRecord(state=SessionState.model_validate_json(state_json), ended_at=ended_at)


def _read_json_lines(path: Path) -> list[Any]:
    with path.open(encoding="utf-8") as lines:
        return [json.loads(line) for line in lines if line.strip()]
