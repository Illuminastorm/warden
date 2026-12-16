"""The study notebook (``warden.notebook``) and the daemon's ``notebook`` commands: a real
SQLite file in a temp dir, nothing else."""

import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from warden.config import Config
from warden.daemon import Daemon
from warden.notebook import MAX_OPS, MAX_SUBJECTS, Notebook, NotebookError, parse_ops
from warden.store import Store

T0 = 1_796_212_200.0

PHYSICS = {"id": "phy", "name": "Physics", "ink": "blue"}
TASK = {
    "id": "t1",
    "title": "Problem set 6",
    "subjectId": "phy",
    "due": "2026-12-11",
    "done": False,
}


def entry(i: str = "e1", *, warden: str | None = None, seconds: float | None = None) -> dict:
    return {
        "id": i,
        "subjectId": "phy",
        "task": "Problem set 6",
        "start": T0,
        "plannedS": 2700,
        "seconds": seconds,
        "warden": warden,
    }


@pytest.fixture
def notebook(tmp_path) -> Iterator[Notebook]:
    nb = Notebook(tmp_path / "notebook.db")
    yield nb
    nb.close()


def test_an_empty_notebook_has_the_default_goal(notebook):
    assert notebook.snapshot() == {"subjects": [], "tasks": [], "log": [], "goalMinutes": 120}


def test_puts_round_trip_in_the_windows_shapes(notebook):
    ops = [
        {"op": "put_subject", "subject": PHYSICS},
        {"op": "put_task", "task": TASK},
        {"op": "put_log", "entry": entry()},
        {"op": "goal", "minutes": 90},
    ]
    notebook.apply(parse_ops(ops))
    assert notebook.snapshot() == {
        "subjects": [PHYSICS],
        "tasks": [TASK],
        "log": [entry()],
        "goalMinutes": 90,
    }


def test_a_put_is_an_upsert_that_keeps_the_order(notebook):
    other = {"id": "chem", "name": "Chemistry", "ink": "pink"}
    notebook.apply(parse_ops([{"op": "put_subject", "subject": s} for s in (PHYSICS, other)]))
    renamed = {**PHYSICS, "name": "Physics II"}
    notebook.apply(parse_ops([{"op": "put_subject", "subject": renamed}] * 2))  # idempotent
    assert notebook.snapshot()["subjects"] == [renamed, other]


def test_deletes_remove_and_a_missing_id_is_fine(notebook):
    notebook.apply(parse_ops([{"op": "put_task", "task": TASK}]))
    notebook.apply(parse_ops([{"op": "del_task", "id": "t1"}, {"op": "del_task", "id": "t1"}]))
    assert notebook.snapshot()["tasks"] == []


def test_a_bad_op_is_refused_and_nothing_is_applied(notebook):
    with pytest.raises(NotebookError):
        parse_ops([{"op": "put_subject", "subject": PHYSICS}, {"op": "drop_table"}])
    with pytest.raises(NotebookError):
        parse_ops([{"op": "put_subject", "subject": {**PHYSICS, "ink": "red"}}])
    with pytest.raises(NotebookError):
        parse_ops([{"op": "put_task", "task": {**TASK, "due": "next week"}}])
    with pytest.raises(NotebookError):
        parse_ops([{"op": "put_task", "task": {**TASK, "extra": 1}}])
    with pytest.raises(NotebookError):
        parse_ops([{"op": "goal", "minutes": 1}])
    with pytest.raises(NotebookError, match=str(MAX_OPS)):
        parse_ops([{"op": "del_task", "id": "x"}] * (MAX_OPS + 1))
    with pytest.raises(NotebookError):
        parse_ops("not a list")
    assert notebook.snapshot()["subjects"] == []


def test_a_batch_past_a_limit_is_rolled_back_whole(notebook):
    notebook.apply(parse_ops([{"op": "put_task", "task": TASK}]))
    subjects = [
        {"op": "put_subject", "subject": {"id": f"s{i}", "name": f"S{i}", "ink": "mint"}}
        for i in range(MAX_SUBJECTS + 1)
    ]
    with pytest.raises(NotebookError, match="at most"):
        notebook.apply(parse_ops(subjects[:MAX_OPS]) + parse_ops(subjects[MAX_OPS:]))
    assert notebook.snapshot()["subjects"] == []
    assert notebook.snapshot()["tasks"] == [TASK]


def test_user_text_is_stored_as_data(notebook):
    sneaky = {**PHYSICS, "name": "x'); DROP TABLE subjects; --"}
    notebook.apply(parse_ops([{"op": "put_subject", "subject": sneaky}]))
    assert notebook.snapshot()["subjects"] == [sneaky]


def test_finish_session_closes_only_that_sessions_open_entries(notebook):
    ops = [
        {"op": "put_log", "entry": entry("a", warden="s1")},
        {"op": "put_log", "entry": entry("b", warden="s2")},
        {"op": "put_log", "entry": entry("c", warden="s1", seconds=60)},
    ]
    notebook.apply(parse_ops(ops))
    assert notebook.finish_session("s1", 1200.4) == 1
    log = {e["id"]: e["seconds"] for e in notebook.snapshot()["log"]}
    assert log == {"a": 1200, "b": None, "c": 60}
    notebook.finish_session("s2", 99_999)
    assert notebook.snapshot()["log"][1]["seconds"] == 2700  # capped at the planned length


def test_the_notebook_survives_reopening(tmp_path):
    with_path = tmp_path / "nb.db"
    first = Notebook(with_path)
    first.apply(parse_ops([{"op": "put_subject", "subject": PHYSICS}]))
    first.close()
    second = Notebook(with_path)
    assert second.snapshot()["subjects"] == [PHYSICS]
    second.close()


# --- through the daemon -----------------------------------------------------------------------


@pytest.fixture
def short_dir() -> Iterator[Path]:
    path = Path(tempfile.mkdtemp(prefix="wd-"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


class Clock:
    now = T0

    def __call__(self) -> float:
        return self.now


async def test_the_daemon_serves_the_notebook_and_closes_a_sessions_entry(
    tmp_path, short_dir, notebook
):
    clock = Clock()
    with Store(tmp_path / "warden.db") as store:
        daemon = Daemon(
            Config(),
            store,
            socket_path=short_dir / "warden.sock",
            sense=lambda: ([], {}),
            focus_detect=lambda: None,
            browser=None,
            clock=clock,
            autotick=False,
            notebook=notebook,
        )
        state = await daemon.start_session("Problem set 6", 45)
        reply = await daemon.handle(
            {
                "cmd": "notebook_apply",
                "ops": [
                    {"op": "put_subject", "subject": PHYSICS},
                    {"op": "put_log", "entry": entry(warden=state.session_id)},
                ],
            }
        )
        assert reply == {"ok": True, "applied": 2}
        bad = await daemon.handle({"cmd": "notebook_apply", "ops": [{"op": "nope"}]})
        assert bad["ok"] is False
        clock.now += 600
        await daemon.end_session("done early")
        reply = await daemon.handle({"cmd": "notebook"})
        assert reply["ok"]
        assert reply["notebook"]["log"][0]["seconds"] == 600
        await daemon.shutdown()


async def test_without_a_notebook_the_commands_say_so(tmp_path, short_dir):
    with Store(tmp_path / "warden.db") as store:
        daemon = Daemon(Config(), store, socket_path=short_dir / "s", browser=None)
        reply = await daemon.handle({"cmd": "notebook"})
        assert reply == {"ok": False, "error": "the study notebook isn't open"}
