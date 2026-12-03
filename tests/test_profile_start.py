"""Starting a session with a task profile (Chunk 12): `warden start` compiles the profile,
shows it, lets the user edit it, and the daemon keeps what the user accepted."""

import asyncio
import builtins
import json
import shutil
import tempfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

from warden import cli
from warden.agent.profile import compile_profile, empty_profile
from warden.cli import main, split_duration
from warden.config import Config
from warden.daemon import Daemon
from warden.llm import Message, RecordingBackend, Response, ScriptedBackend
from warden.models import TaskProfile
from warden.sensors.procs import load_fixture
from warden.store import Store

FIXTURES = Path(__file__).parent / "fixtures"

PHYSICS = {
    "allowed_apps": ["Zathura", "xournalpp"],
    "allowed_domains": ["https://www.khanacademy.org/science/physics", "desmos.com"],
    "keywords": ["physics", "kinematics"],
    "forbidden": ["steam", "youtube.com"],
}


@pytest.fixture
def short_dir() -> Iterator[Path]:
    path = Path(tempfile.mkdtemp(prefix="wpr-"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


class Sense:
    def __call__(self):
        return load_fixture(FIXTURES / "idle.json"), {}


def make_daemon(store: Store, socket_path: Path) -> Daemon:
    return Daemon(
        Config(),
        store,
        socket_path=socket_path,
        sense=Sense(),
        focus_detect=lambda: None,
        browser=None,
        autotick=False,
    )


@pytest.fixture
async def daemon(short_dir, tmp_path) -> AsyncIterator[Daemon]:
    with Store(tmp_path / "w.db") as store:
        d = make_daemon(store, short_dir / "warden.sock")
        ready = asyncio.Event()
        runner = asyncio.create_task(d.run(ready=ready))
        await asyncio.wait_for(ready.wait(), 2)
        yield d
        d.stop()
        await asyncio.wait_for(runner, 2)


def started_profile(d: Daemon) -> TaskProfile | None:
    records = d.store.sessions()
    return records[-1].state.task if records else None


def replay_config(tmp_path: Path, cassettes: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(f'[llm]\nbackend = "replay"\ncassette_dir = "{cassettes}"\n')
    return path


async def record_physics(cassettes: Path) -> None:
    """A cassette for "physics worksheet", as the real backend in record mode would write."""
    answer = Response(
        message=Message(role="assistant", content=json.dumps(PHYSICS)), model="scripted"
    )
    await compile_profile(
        RecordingBackend(ScriptedBackend([answer]), cassettes), "physics worksheet", 45
    )


@pytest.fixture
async def physics_config(tmp_path) -> Path:
    cassettes = tmp_path / "cassettes"
    await record_physics(cassettes)
    return replay_config(tmp_path, cassettes)


@pytest.fixture
def no_model_config(tmp_path) -> Path:
    empty = tmp_path / "no-cassettes"
    empty.mkdir()
    return replay_config(tmp_path, empty)


async def warden(*argv: str, socket: Path, config: Path | None = None) -> int:
    args = ["--socket", str(socket)]
    if config is not None:
        args += ["--config", str(config)]
    return await asyncio.to_thread(main, [*args, *argv])


class Keyboard:
    """The user typing answers in order; Ctrl-D after the last one."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []

    def __call__(self, prompt: str = "") -> str:
        self.prompts.append(prompt)
        if not self.answers:
            raise EOFError
        return self.answers.pop(0)


@pytest.fixture
def at_a_terminal(monkeypatch):
    """stdin is a terminal; returns a function that sets what the user types."""
    monkeypatch.setattr(cli, "_can_ask", lambda: True)

    def typing(*answers: str) -> Keyboard:
        keyboard = Keyboard(*answers)
        monkeypatch.setattr(builtins, "input", keyboard)
        return keyboard

    return typing


# --- the daemon keeps the profile it is given -----------------------------------------------------


async def test_start_session_takes_a_profile_and_cleans_it(short_dir, tmp_path):
    with Store(tmp_path / "w.db") as store:
        d = make_daemon(store, short_dir / "warden.sock")
        state = await d.start_session("physics worksheet", 45, profile=PHYSICS)
        assert state.task == TaskProfile(
            task="physics worksheet",
            minutes=45,
            allowed_apps=["zathura", "xournalpp"],
            allowed_domains=["khanacademy.org", "desmos.com"],
            keywords=["physics", "kinematics"],
            forbidden=["steam", "youtube.com"],
        )
        assert store.sessions()[-1].state.task == state.task
        await d.shutdown()


async def test_start_session_without_a_profile_has_an_empty_one(short_dir, tmp_path):
    with Store(tmp_path / "w.db") as store:
        d = make_daemon(store, short_dir / "warden.sock")
        state = await d.start_session("essay", 30)
        assert state.task == empty_profile("essay", 30)
        await d.shutdown()


async def test_a_bad_profile_is_refused_and_starts_nothing(short_dir, tmp_path):
    with Store(tmp_path / "w.db") as store:
        d = make_daemon(store, short_dir / "warden.sock")
        reply = await d.handle(
            {"cmd": "start", "task": "essay", "minutes": 30, "profile": {"blocked": ["steam"]}}
        )
        assert reply["ok"] is False
        assert "profile" in reply["error"]
        assert "blocked" in reply["error"]
        assert d.status()["session"] is None
        assert store.sessions() == []


async def test_the_control_socket_carries_the_profile(short_dir, tmp_path):
    with Store(tmp_path / "w.db") as store:
        d = make_daemon(store, short_dir / "warden.sock")
        reply = await d.handle(
            {"cmd": "start", "task": "physics worksheet", "minutes": 45, "profile": PHYSICS}
        )
        assert reply["ok"] is True
        assert store.sessions()[-1].state.task.allowed_domains == ["khanacademy.org", "desmos.com"]
        await d.shutdown()


async def test_a_resumed_session_keeps_its_profile(short_dir, tmp_path):
    with Store(tmp_path / "w.db") as store:
        first = make_daemon(store, short_dir / "warden.sock")
        state = await first.start_session("physics worksheet", 45, profile=PHYSICS)
        await first.shutdown()
        second = make_daemon(store, short_dir / "warden.sock")
        resumed = await second.resume()
        assert resumed is not None
        assert resumed.task == state.task
        await second.shutdown()


# --- warden start ---------------------------------------------------------------------------------


async def test_start_compiles_and_shows_the_profile(daemon, physics_config, capsys):
    assert (
        await warden(
            "start", "physics worksheet", "45m", socket=daemon.socket_path, config=physics_config
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "Compiling a task profile" in out
    assert 'Task profile for "physics worksheet" (45 min):' in out
    assert "zathura, xournalpp" in out
    assert "khanacademy.org, desmos.com" in out
    assert 'Started "physics worksheet" for 45 min' in out
    assert started_profile(daemon) == TaskProfile(
        task="physics worksheet",
        minutes=45,
        allowed_apps=["zathura", "xournalpp"],
        allowed_domains=["khanacademy.org", "desmos.com"],
        keywords=["physics", "kinematics"],
        forbidden=["steam", "youtube.com"],
    )


async def test_the_user_edits_the_profile_before_it_starts(
    daemon, physics_config, at_a_terminal, capsys
):
    keyboard = at_a_terminal("e", "+okular", "-desmos.com", "", "+discord", "y")
    assert (
        await warden(
            "start", "physics worksheet", "45m", socket=daemon.socket_path, config=physics_config
        )
        == 0
    )
    assert keyboard.answers == []
    profile = started_profile(daemon)
    assert profile is not None
    assert profile.allowed_apps == ["zathura", "xournalpp", "okular"]
    assert profile.allowed_domains == ["khanacademy.org"]
    assert profile.forbidden == ["steam", "youtube.com", "discord"]
    assert "Started" in capsys.readouterr().out


async def test_declining_the_profile_starts_nothing(daemon, physics_config, at_a_terminal, capsys):
    at_a_terminal("n")
    assert (
        await warden(
            "start", "physics worksheet", "45m", socket=daemon.socket_path, config=physics_config
        )
        == 1
    )
    assert "Not started." in capsys.readouterr().out
    assert daemon.status()["session"] is None
    assert started_profile(daemon) is None


async def test_ctrl_d_at_the_question_starts_nothing(daemon, physics_config, at_a_terminal, capsys):
    at_a_terminal()
    assert (
        await warden(
            "start", "physics worksheet", "45m", socket=daemon.socket_path, config=physics_config
        )
        == 1
    )
    assert "Not started." in capsys.readouterr().out
    assert daemon.status()["session"] is None


async def test_yes_starts_without_asking(daemon, physics_config, at_a_terminal, capsys):
    keyboard = at_a_terminal()
    assert (
        await warden(
            "start",
            "physics worksheet",
            "45m",
            "--yes",
            socket=daemon.socket_path,
            config=physics_config,
        )
        == 0
    )
    assert keyboard.prompts == []
    assert started_profile(daemon) is not None
    assert started_profile(daemon).allowed_apps == ["zathura", "xournalpp"]


async def test_no_profile_asks_no_model(daemon, no_model_config, at_a_terminal, capsys):
    keyboard = at_a_terminal()
    assert (
        await warden(
            "start",
            "essay",
            "30m",
            "--no-profile",
            socket=daemon.socket_path,
            config=no_model_config,
        )
        == 0
    )
    out, err = capsys.readouterr()
    assert "Compiling" not in out
    assert "Task profile" not in out
    assert "couldn't" not in err
    assert keyboard.prompts == []
    assert started_profile(daemon) == empty_profile("essay", 30)


async def test_a_failed_compile_fails_open_to_an_empty_profile(daemon, no_model_config, capsys):
    assert (
        await warden(
            "start", "physics worksheet", "45m", socket=daemon.socket_path, config=no_model_config
        )
        == 0
    )
    out, err = capsys.readouterr()
    assert "couldn't compile a task profile" in err
    assert "no cassette" in err
    assert "Started" in out
    assert started_profile(daemon) == empty_profile("physics worksheet", 45)


async def test_after_a_failed_compile_the_user_can_fill_it_in(
    daemon, no_model_config, at_a_terminal
):
    at_a_terminal("e", "zathura", "", "physics", "steam", "y")
    assert (
        await warden(
            "start", "physics worksheet", "45m", socket=daemon.socket_path, config=no_model_config
        )
        == 0
    )
    profile = started_profile(daemon)
    assert profile is not None
    assert (profile.allowed_apps, profile.keywords, profile.forbidden) == (
        ["zathura"],
        ["physics"],
        ["steam"],
    )


async def test_the_duration_can_end_the_task(daemon, capsys):
    assert (
        await warden(
            "start", "physics worksheet, 45 min", "--no-profile", socket=daemon.socket_path
        )
        == 0
    )
    assert 'Started "physics worksheet" for 45 min' in capsys.readouterr().out
    assert started_profile(daemon) == empty_profile("physics worksheet", 45)


async def test_a_task_with_no_duration_is_a_usage_error(daemon, capsys):
    assert (
        await warden("start", "physics worksheet", "--no-profile", socket=daemon.socket_path) == 2
    )
    assert "how long" in capsys.readouterr().err
    assert daemon.status()["session"] is None


async def test_a_running_session_is_refused_before_the_model_is_asked(
    daemon, no_model_config, capsys
):
    assert await warden("start", "essay", "30m", "--no-profile", socket=daemon.socket_path) == 0
    capsys.readouterr()
    assert (
        await warden("start", "other", "5m", socket=daemon.socket_path, config=no_model_config) == 1
    )
    out, err = capsys.readouterr()
    assert "already running" in err
    assert "Compiling" not in out
    assert "couldn't compile" not in err


async def test_no_daemon_means_no_model_call(short_dir, no_model_config, capsys):
    sock = short_dir / "warden.sock"
    assert await warden("start", "essay", "30m", socket=sock, config=no_model_config) == 1
    out, err = capsys.readouterr()
    assert "systemctl --user start warden" in err
    assert "Compiling" not in out


async def test_ctrl_c_while_compiling_starts_nothing(daemon, physics_config, monkeypatch, capsys):
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_compile_profile", interrupted)
    assert (
        await warden(
            "start", "physics worksheet", "45m", socket=daemon.socket_path, config=physics_config
        )
        == 130
    )
    assert "Not started." in capsys.readouterr().out
    assert daemon.status()["session"] is None


# --- a duration at the end of the task ------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "split"),
    [
        ("physics worksheet, 45 min", ("physics worksheet", 45)),
        ("physics worksheet 45m", ("physics worksheet", 45)),
        ("Physics worksheet, 45 MIN.", ("Physics worksheet", 45)),
        ("essay for 2 hours", ("essay", 120)),
        ("thesis — 1h30", ("thesis", 90)),
        ("thesis, 1 hour 30 minutes", ("thesis", 90)),
        ("thesis 1 hr 30 min", ("thesis", 90)),
        ("read (40 min)", ("read", 40)),
        ("read chapter 4", ("read chapter 4", None)),
        ("physics worksheet", ("physics worksheet", None)),
        ("45 min", ("45 min", None)),
        ("worksheet45m", ("worksheet45m", None)),
        ("1h30 of reading", ("1h30 of reading", None)),
        ("practice for 0 min", ("practice for 0 min", None)),
    ],
)
def test_split_duration(text, split):
    assert split_duration(text) == split
