"""The study notebook: subjects, tasks, the study log and the daily goal.

The window's notebook pages (Today, Tracker, Tasks) used to keep these in its own
localStorage. They live here now, in ``$XDG_DATA_HOME/warden/notebook.db`` next to the
session log, and the daemon serves them on the control socket:

- ``{"cmd": "notebook"}`` answers ``{"notebook": {subjects, tasks, log, goalMinutes}}``, in the
  shapes the window's ``study/store.ts`` uses (camelCase keys, as the window wrote them);
- ``{"cmd": "notebook_apply", "ops": [...]}`` applies at most ``MAX_OPS`` operations, all or
  none: ``put_subject`` / ``put_task`` / ``put_log`` (an upsert by id), ``del_subject`` /
  ``del_task`` / ``del_log`` (by id; a missing id is not an error) and ``goal``.

Operations rather than the whole notebook, because a request is capped at 64 KiB
(``control.MAX_LINE``) and the log keeps growing; and because each one is idempotent, the
window can queue them while the daemon is down and send them again later.

The daemon also closes the log entry of a Warden session when that session ends
(``finish_session``), so the log is right even when the window wasn't open.

Every string here was typed by the user; it is stored and returned, never interpreted.
"""

import sqlite3
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from warden.store import default_db_path

MAX_OPS: Final = 200  # operations in one notebook_apply
MAX_SUBJECTS: Final = 200
MAX_TASKS: Final = 5_000
MAX_LOG: Final = 50_000
DEFAULT_GOAL: Final = 120

type Ink = Literal["yellow", "mint", "pink", "blue", "lavender", "peach"]
_Id = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]
_Day = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]


class NotebookError(Exception):
    """An operation was refused; the message says why, in one sentence for the user."""


class _Shape(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Subject(_Shape):
    id: _Id
    name: Annotated[str, Field(min_length=1, max_length=80)]
    ink: Ink


class Task(_Shape):
    id: _Id
    title: Annotated[str, Field(min_length=1, max_length=300)]
    subjectId: _Id | None  # camelCase: the window's own keys
    due: _Day | None
    done: bool


class LogEntry(_Shape):
    id: _Id
    subjectId: _Id | None
    task: Annotated[str, Field(max_length=500)]
    start: Annotated[float, Field(ge=0)]
    plannedS: Annotated[float, Field(ge=0, le=7 * 86_400)]
    seconds: Annotated[float, Field(ge=0, le=7 * 86_400)] | None
    warden: Annotated[str, Field(max_length=64)] | None


class PutSubject(_Shape):
    op: Literal["put_subject"]
    subject: Subject


class PutTask(_Shape):
    op: Literal["put_task"]
    task: Task


class PutLog(_Shape):
    op: Literal["put_log"]
    entry: LogEntry


class Delete(_Shape):
    op: Literal["del_subject", "del_task", "del_log"]
    id: _Id


class Goal(_Shape):
    op: Literal["goal"]
    minutes: Annotated[int, Field(ge=5, le=1440)]


type Op = Annotated[PutSubject | PutTask | PutLog | Delete | Goal, Field(discriminator="op")]
_OPS: TypeAdapter[list[Op]] = TypeAdapter(list[Op])


def parse_ops(raw: object) -> list[Op]:
    """The operations in a request, checked; raises ``NotebookError`` when any is no good."""
    if not isinstance(raw, list):
        raise NotebookError("ops must be a list")
    if len(raw) > MAX_OPS:
        raise NotebookError(f"at most {MAX_OPS} operations at once")
    try:
        return _OPS.validate_python(raw)
    except ValidationError as e:
        err = e.errors()[0]
        where = ".".join(str(p) for p in err["loc"])
        raise NotebookError(f"operation {where}: {err['msg']}") from None


def default_notebook_path() -> Path:
    """``notebook.db`` next to ``warden.db``."""
    return default_db_path().with_name("notebook.db")


class Notebook:
    """The notebook in one SQLite file. Thread-safe (one connection behind a lock), so the
    daemon can call it through ``asyncio.to_thread``."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = default_notebook_path() if path is None else Path(path)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, autocommit=True, check_same_thread=False)
        try:
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.executescript(_SCHEMA)
        except BaseException:
            self._conn.close()
            raise

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def snapshot(self) -> dict[str, Any]:
        """The whole notebook, in the window's shapes; rows in the order they were added."""
        with self._lock:
            c = self._conn
            subjects = [
                {"id": i, "name": n, "ink": k}
                for i, n, k in c.execute("SELECT id, name, ink FROM subjects ORDER BY rowid")
            ]
            tasks = [
                {"id": i, "title": t, "subjectId": s, "due": d, "done": bool(done)}
                for i, t, s, d, done in c.execute(
                    "SELECT id, title, subject_id, due, done FROM tasks ORDER BY rowid"
                )
            ]
            log = [
                {
                    "id": i,
                    "subjectId": s,
                    "task": t,
                    "start": start,
                    "plannedS": planned,
                    "seconds": seconds,
                    "warden": w,
                }
                for i, s, t, start, planned, seconds, w in c.execute(
                    "SELECT id, subject_id, task, start, planned_s, seconds, warden "
                    "FROM log ORDER BY rowid"
                )
            ]
            row = c.execute("SELECT value FROM settings WHERE key = 'goal_minutes'").fetchone()
        goal = int(row[0]) if row is not None else DEFAULT_GOAL
        return {"subjects": subjects, "tasks": tasks, "log": log, "goalMinutes": goal}

    def apply(self, ops: Iterable[Op]) -> None:
        """Apply ``ops`` in order, all or none. Raises ``NotebookError`` past a size limit."""
        with self._lock:
            c = self._conn
            c.execute("BEGIN IMMEDIATE")
            try:
                for op in ops:
                    _apply_one(c, op)
                for table, most in (
                    ("subjects", MAX_SUBJECTS),
                    ("tasks", MAX_TASKS),
                    ("log", MAX_LOG),
                ):
                    (count,) = c.execute(f"SELECT count(*) FROM {table}").fetchone()
                    if count > most:
                        raise NotebookError(f"the notebook holds at most {most} {table}")
            except BaseException:
                c.execute("ROLLBACK")
                raise
            c.execute("COMMIT")

    def finish_session(self, session_id: str, seconds: float) -> int:
        """Close the open log entries of Warden session ``session_id`` at ``seconds`` (capped
        at each one's planned length); how many were closed."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE log SET seconds = min(max(?, 0), planned_s) "
                "WHERE warden = ? AND seconds IS NULL",
                (round(seconds), session_id),
            )
            return cur.rowcount


def _apply_one(c: sqlite3.Connection, op: Op) -> None:
    match op:
        case PutSubject(subject=s):
            c.execute(
                "INSERT INTO subjects (id, name, ink) VALUES (?, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET name = excluded.name, ink = excluded.ink",
                (s.id, s.name, s.ink),
            )
        case PutTask(task=t):
            c.execute(
                "INSERT INTO tasks (id, title, subject_id, due, done) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET title = excluded.title, "
                "subject_id = excluded.subject_id, due = excluded.due, done = excluded.done",
                (t.id, t.title, t.subjectId, t.due, int(t.done)),
            )
        case PutLog(entry=e):
            c.execute(
                "INSERT INTO log (id, subject_id, task, start, planned_s, seconds, warden) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET subject_id = excluded.subject_id, "
                "task = excluded.task, start = excluded.start, planned_s = excluded.planned_s, "
                "seconds = excluded.seconds, warden = excluded.warden",
                (e.id, e.subjectId, e.task, e.start, e.plannedS, e.seconds, e.warden),
            )
        case Delete(op=kind, id=i):
            table = {"del_subject": "subjects", "del_task": "tasks", "del_log": "log"}[kind]
            c.execute(f"DELETE FROM {table} WHERE id = ?", (i,))
        case Goal(minutes=m):
            c.execute(
                "INSERT INTO settings (key, value) VALUES ('goal_minutes', ?) "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (str(m),),
            )


_SCHEMA = """
CREATE TABLE IF NOT EXISTS subjects (
    id   TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    ink  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id         TEXT PRIMARY KEY,
    title      TEXT NOT NULL,
    subject_id TEXT,              -- a subject's id; may name one since deleted
    due        TEXT,              -- YYYY-MM-DD
    done       INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS log (
    id         TEXT PRIMARY KEY,
    subject_id TEXT,
    task       TEXT NOT NULL,
    start      REAL NOT NULL,     -- Unix seconds
    planned_s  REAL NOT NULL,
    seconds    REAL,              -- NULL while it is still open
    warden     TEXT               -- the Warden session id, NULL when studied without it
);
CREATE INDEX IF NOT EXISTS log_warden ON log (warden);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""
