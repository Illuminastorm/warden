"""The warden command line (Chunk 6), against a real daemon on a temp socket where needed."""

import asyncio
import json
import shutil
import tempfile
import tomllib
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

from warden import cli
from warden.cli import doctor_lines, format_status, main, parse_duration, waybar
from warden.config import Config
from warden.daemon import Daemon
from warden.models import AppTable, SessionState, TaskProfile
from warden.sensors.procs import load_fixture
from warden.store import Store, load_recording

REPO = Path(__file__).parent.parent
FIXTURES = Path(__file__).parent / "fixtures"
T0 = 1_796_212_200.0


@pytest.fixture
def short_dir() -> Iterator[Path]:
    path = Path(tempfile.mkdtemp(prefix="wcl-"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


# --- durations ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "minutes"),
    [
        ("45", 45),
        ("45m", 45),
        ("45min", 45),
        ("2h", 120),
        ("1h30m", 90),
        ("1h30", 90),
        (" 10M ", 10),
    ],
)
def test_parse_duration(text, minutes):
    assert parse_duration(text) == minutes


@pytest.mark.parametrize("text", ["", "m", "0", "0m", "1.5h", "45s", "-5", "h30", "forever"])
def test_parse_duration_refuses(text):
    with pytest.raises(ValueError):
        parse_duration(text)


def test_a_bad_duration_is_a_usage_error(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["start", "essay", "soon"])
    assert exc.value.code == 2
    assert "not a duration" in capsys.readouterr().err


# --- without a daemon -----------------------------------------------------------------------


def run_cli(*argv: str, socket: Path) -> int:
    return main(["--socket", str(socket), *argv])


def test_status_without_a_daemon(short_dir, capsys):
    sock = short_dir / "warden.sock"
    assert run_cli("status", socket=sock) == 1
    assert "Warden is not running" in capsys.readouterr().out
    assert run_cli("status", "--json", socket=sock) == 1
    assert json.loads(capsys.readouterr().out) == {"running": False}
    assert run_cli("status", "--waybar", socket=sock) == 0
    assert json.loads(capsys.readouterr().out) == {
        "text": "Warden off",
        "tooltip": "The warden daemon is not running",
        "class": "off",
    }


@pytest.mark.parametrize("argv", [["start", "essay", "25m"], ["stop"]])
def test_commands_without_a_daemon_say_how_to_start_it(short_dir, capsys, argv):
    assert run_cli(*argv, socket=short_dir / "warden.sock") == 1
    assert "systemctl --user start warden" in capsys.readouterr().err


# --- against a running daemon ---------------------------------------------------------------


class Sense:
    def __call__(self):
        return load_fixture(FIXTURES / "idle.json"), {}


@pytest.fixture
async def daemon(short_dir, tmp_path) -> AsyncIterator[Daemon]:
    with Store(tmp_path / "w.db") as store:
        d = Daemon(
            Config(),
            store,
            socket_path=short_dir / "warden.sock",
            sense=Sense(),
            focus_detect=lambda: None,
            browser=None,
            autotick=False,
        )
        ready = asyncio.Event()
        runner = asyncio.create_task(d.run(ready=ready))
        await asyncio.wait_for(ready.wait(), 2)
        yield d
        d.stop()
        await asyncio.wait_for(runner, 2)


async def cli_in_thread(*argv: str, socket: Path) -> int:
    return await asyncio.to_thread(run_cli, *argv, socket=socket)


async def test_start_status_stop(daemon, capsys):
    sock = daemon.socket_path
    assert (
        await cli_in_thread("start", "physics worksheet", "45m", "--no-profile", socket=sock) == 0
    )
    out = capsys.readouterr().out
    assert 'Started "physics worksheet" for 45 min' in out
    assert "Dry run" in out

    assert await cli_in_thread("start", "another", "5m", socket=sock) == 1
    assert "already running" in capsys.readouterr().err

    await daemon.tick()
    assert await cli_in_thread("status", socket=sock) == 0
    out = capsys.readouterr().out
    assert 'Session: "physics worksheet"' in out
    assert "dry run" in out

    assert await cli_in_thread("status", "--json", socket=sock) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["running"] is True
    assert status["session"]["minutes"] == 45
    assert status["session"]["apps"] == 8

    assert await cli_in_thread("status", "--waybar", socket=sock) == 0
    bar = json.loads(capsys.readouterr().out)
    assert bar["class"] == "active"
    assert "physics worksheet" in bar["text"]

    assert await cli_in_thread("stop", socket=sock) == 0
    assert 'Stopped "physics worksheet"' in capsys.readouterr().out
    assert await cli_in_thread("stop", socket=sock) == 0
    assert "No session is running" in capsys.readouterr().out


# --- formatting -----------------------------------------------------------------------------


def a_status(**session_over) -> dict:
    session = {
        "id": "abc",
        "task": "physics worksheet",
        "minutes": 45,
        "started_at": T0,
        "ends_at": T0 + 2700,
        "remaining_s": 1920.0,
        "focus_adapter": "hyprland",
        "apps": 9,
        "focused": {"app_id": "x", "name": "chromium", "title": "Physics - Wikipedia"},
        "triggers": 14,
        "offtask": [],
        "frozen": [],
        "strikes": {},
        "overrides_used": 0,
        "overrides_max": 3,
    }
    session.update(session_over)
    return {
        "pid": 1,
        "now": T0,
        "dry_run": True,
        "focus_adapter": "hyprland",
        "browser": {"listening": True, "connected": 1},
        "session": session,
    }


def test_format_status_with_a_session():
    text = format_status(a_status())
    assert 'Session: "physics worksheet", 32 min left of 45 min' in text
    assert "focused: chromium — Physics - Wikipedia" in text
    assert "triggers so far: 14" in text
    assert "Browser extension: connected" in text


def test_format_status_without_a_session():
    status = a_status()
    status["session"] = None
    status["browser"] = {"listening": True, "connected": 0}
    text = format_status(status)
    assert "No session" in text
    assert "Browser extension: not connected" in text


def test_waybar_states():
    assert waybar(None)["class"] == "off"
    idle = a_status()
    idle["session"] = None
    assert waybar(idle) == {"text": "", "tooltip": "Warden: no session", "class": "idle"}
    assert waybar(a_status())["class"] == "active"
    assert waybar(a_status())["text"] == "32 min · physics worksheet"
    assert waybar(a_status(offtask=["app-steam-app1-2.scope"]))["class"] == "offtask"
    long = waybar(a_status(task="a very long task name that goes on and on"))
    assert long["text"].endswith("…")
    assert waybar(a_status(remaining_s=5400.0))["text"].startswith("1h30")


# --- record ---------------------------------------------------------------------------------


def log_a_session(store: Store, session_id: str, started: float) -> SessionState:
    profile = TaskProfile(
        task="essay", minutes=10, allowed_apps=[], allowed_domains=[], keywords=[], forbidden=[]
    )
    state = SessionState(
        session_id=session_id, task=profile, started_at=started, ends_at=started + 600
    )
    store.log_session(state)
    store.log_snapshot(session_id, AppTable(ts=started + 2, apps=[]))
    store.log_event(session_id, "focus", {"pid": 1, "title": "t"}, ts=started + 3)
    return state


def test_record_dumps_the_last_session(tmp_path, capsys):
    with Store() as store:
        log_a_session(store, "aaaa1111", T0)
        log_a_session(store, "bbbb2222", T0 + 1000)
    target = tmp_path / "rec"
    assert main(["record", str(target)]) == 0
    assert "bbbb2222" in capsys.readouterr().out
    recording = load_recording(target)
    assert recording.session.session_id == "bbbb2222"
    assert len(recording.snapshots) == 1
    assert len(recording.events) == 1


def test_record_by_session_prefix_and_default_dir(capsys):
    with Store() as store:
        log_a_session(store, "aaaa1111", T0)
        log_a_session(store, "bbbb2222", T0 + 1000)
    assert main(["record", "--session", "aaaa"]) == 0
    [made] = list(cli.default_recordings_dir().iterdir())
    assert made.name.endswith("-aaaa1111")
    assert load_recording(made).session.session_id == "aaaa1111"
    assert main(["record", "--session", "zzzz"]) == 1
    assert "no session match" in capsys.readouterr().err


def test_record_refuses_without_sessions_or_into_a_full_dir(tmp_path, capsys):
    assert main(["record", str(tmp_path / "rec")]) == 1
    assert "No session to record" in capsys.readouterr().err
    with Store() as store:
        log_a_session(store, "aaaa1111", T0)
    full = tmp_path / "full"
    full.mkdir()
    (full / "keep.txt").write_text("mine")
    assert main(["record", str(full)]) == 1
    assert (full / "keep.txt").read_text() == "mine"


# --- doctor ---------------------------------------------------------------------------------


class Named:
    def __init__(self, name: str) -> None:
        self.name = name


def doctor(short_dir, **over) -> str:
    kwargs = {
        "socket_path": short_dir / "warden.sock",
        "ask": lambda: None,
        "detect_focus": lambda: Named("hyprland"),
        "gpu_lines": lambda: ["GPU: DRM fdinfo: ok (amdgpu 0000:c5:00.0)"],
        "count_apps": lambda: 9,
        "systemd_version": lambda: 258,
        "which": lambda name: f"/usr/bin/{name}",
    }
    kwargs.update(over)
    return "\n".join(doctor_lines(None, **kwargs))


def test_doctor_without_a_daemon(short_dir):
    text = doctor(short_dir)
    assert "config:" in text
    assert "dry_run = true" in text
    assert "daemon: not running" in text
    assert "systemd: 258 (ok)" in text
    assert "apps: 9 apps found" in text
    assert "GPU: DRM fdinfo: ok" in text
    assert "focus: hyprland" in text
    assert "browser: unknown" in text
    assert "notify-send found" in text
    assert "model: ollama qwen3:8b" in text


def test_doctor_with_a_daemon_that_sees_no_focus(short_dir):
    status = a_status()
    status["focus_adapter"] = None
    status["browser"] = {"listening": True, "connected": 0}
    text = doctor(short_dir, ask=lambda: status)
    assert "daemon: running (pid 1)" in text
    assert 'session: "physics worksheet", 32 min left' in text
    assert "the daemon sees none" in text
    assert "extension not connected" in text


def test_doctor_reports_problems_without_crashing(short_dir):
    def broken() -> int:
        raise PermissionError("no /proc")

    text = doctor(
        short_dir,
        count_apps=broken,
        systemd_version=lambda: 250,
        which=lambda name: None,
        detect_focus=lambda: None,
    )
    assert "apps: check failed (PermissionError: no /proc)" in text
    assert "systemd: 250 (too old" in text
    assert "notify-send missing" in text
    assert "focus: no adapter here" in text


def test_doctor_reports_a_broken_config(short_dir, tmp_path):
    bad = tmp_path / "config.toml"
    bad.write_text("dryrun = false\n")
    text = "\n".join(
        doctor_lines(bad, socket_path=short_dir / "s", ask=lambda: None, gpu_lines=list,
                     count_apps=lambda: 1, systemd_version=lambda: 258)
    )  # fmt: skip
    assert "config: BROKEN" in text


# --- packaging ------------------------------------------------------------------------------


def test_the_systemd_unit_runs_the_daemon_with_the_session():
    unit = (REPO / "packaging" / "warden.service").read_text()
    assert "ExecStart=%h/.local/bin/warden daemon" in unit
    assert "WantedBy=graphical-session.target" in unit
    assert "PartOf=graphical-session.target" in unit


def test_the_systemd_unit_thaws_after_the_daemon_stops():
    unit = (REPO / "packaging" / "warden.service").read_text()
    assert "ExecStopPost=%h/.local/bin/warden thaw-all" in unit


def test_thaw_all_with_nothing_frozen(capsys):
    assert main(["thaw-all"]) == 0
    assert "Nothing is frozen by Warden" in capsys.readouterr().out


def test_thaw_all_continues_what_warden_stopped(capsys):
    import signal
    import subprocess
    import time

    from warden import actuators

    child = subprocess.Popen(["sleep", "30"])  # our own child: the only thing touched
    try:
        child.send_signal(signal.SIGSTOP)
        stat = Path(f"/proc/{child.pid}/stat")
        for _ in range(100):
            if stat.read_text().rsplit(")", 1)[1].split()[0] == "T":
                break
            time.sleep(0.01)
        actuators._add(
            actuators.default_ledger_path(),
            {"app_id": "pid-test", "method": "signal", "pids": [child.pid]},
        )
        assert main(["thaw-all"]) == 0
        assert "thawed pid-test" in capsys.readouterr().out
        for _ in range(100):
            if stat.read_text().rsplit(")", 1)[1].split()[0] != "T":
                break
            time.sleep(0.01)
        assert stat.read_text().rsplit(")", 1)[1].split()[0] != "T"  # running or sleeping
        assert actuators._load(actuators.default_ledger_path()) == []
    finally:
        child.kill()
        child.wait()


def test_warden_is_a_console_script():
    project = tomllib.loads((REPO / "pyproject.toml").read_text())
    assert project["project"]["scripts"]["warden"] == "warden.cli:main"
