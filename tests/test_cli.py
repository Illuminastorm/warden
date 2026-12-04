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
from warden.cli import doctor_lines, main, parse_duration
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
    bar = json.loads(capsys.readouterr().out)
    assert (bar["text"], bar["class"]) == ("Warden off", ["off"])
    assert "systemctl --user start warden" in bar["tooltip"]


@pytest.mark.parametrize("argv", [["start", "essay", "25m"], ["stop"], ["end"]])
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
    assert bar["class"] == ["ontask", "dryrun"]
    assert bar["text"] == "45 min · physics worksheet"

    assert await cli_in_thread("stop", socket=sock) == 0  # the old name of `warden end`
    assert 'Ended "physics worksheet"' in capsys.readouterr().out
    assert await cli_in_thread("stop", socket=sock) == 0
    assert "No session is running" in capsys.readouterr().out


# --- formatting (the rest is in test_status.py) --------------------------------------------------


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
    assert "model: claude-code haiku (effort low) via /usr/bin/claude" in text
    assert "model fallback: ollama qwen3:8b at http://127.0.0.1:11434" in text


def test_doctor_with_a_daemon_that_sees_no_focus(short_dir):
    status = a_status()
    status["focus_adapter"] = None
    status["browser"] = {"listening": True, "connected": 0}
    text = doctor(short_dir, ask=lambda: status)
    assert "daemon: running (pid 1)" in text
    assert 'session: "physics worksheet", 32 min left' in text
    assert "the daemon sees none" in text
    assert "extension not connected" in text
    # a hint that works where Warden is a uv tool: the token's file, never the token itself
    assert "browser-token" in text and "--show-token" not in text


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
    assert "model: claude-code: 'claude' not found" in text


def a_model(state: str, **fields) -> dict:
    """``Daemon.status()["model"]``."""
    model = {
        "state": state,
        "since": T0 + 600,
        "backend": "claude-code",
        "fallback": "ollama",
        "cause": "usage",
        "reason": "Claude Code is out of usage",
        "last_failure": {
            "at": T0 + 900,
            "backend": "ollama",
            "cause": "unreachable",
            "reason": "Ollama can't be reached",
        },
    }
    return model | fields


def test_doctor_shows_the_model_not_answering_and_its_last_failure(short_dir):
    from warden.status import clock_text

    status = a_status()
    status["model"] = a_model("unavailable")
    lines = doctor(short_dir, ask=lambda: status).splitlines()
    assert (
        f"  model now: NOT ANSWERING since {clock_text(T0 + 600)} (Claude Code is out of usage): "
        "Warden takes no action on apps it can't judge"
    ) in lines
    assert f"  model last failure: {clock_text(T0 + 900)}, Ollama can't be reached" in lines
    assert (
        "  model: claude-code haiku (effort low) via /usr/bin/claude, on your Claude Code login (not contacted)"
        in lines
    )


def test_doctor_shows_the_fallback_answering(short_dir):
    from warden.status import clock_text

    status = a_status()
    status["model"] = a_model("fallback")
    lines = doctor(short_dir, ask=lambda: status).splitlines()
    assert (
        f"  model now: the fallback (ollama) is answering since {clock_text(T0 + 600)} "
        "(Claude Code is out of usage)"
    ) in lines
    assert not any("last failure" in line for line in lines)


def test_doctor_says_nothing_more_of_a_model_that_answers(short_dir):
    for model in (a_model("ok", reason=None), a_model("unknown", since=None), "broken", None):
        status = a_status()
        if model is not None:
            status["model"] = model
        text = doctor(short_dir, ask=lambda status=status: status)
        assert "model now" not in text and "last failure" not in text
    status = a_status()
    status["model"] = a_model("unavailable", last_failure=None, since=None, reason=None)
    lines = doctor(short_dir, ask=lambda: status).splitlines()
    assert "  model now: NOT ANSWERING: Warden takes no action on apps it can't judge" in lines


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


# --- end and override (Chunk 14) -----------------------------------------------------------------

STEAM = r"app-Hyprland-gtk\x2dlaunch-a2d6895d.scope"  # "steam" in the idle fixture


async def test_end_logs_the_reason_and_asks_no_model(daemon, capsys):
    sock = daemon.socket_path
    state = await daemon.start_session("physics worksheet", 45)
    assert await cli_in_thread("end", "--reason", "finished early", socket=sock) == 0
    assert 'Ended "physics worksheet" (45 min early).' in capsys.readouterr().out
    [override] = daemon.store.overrides(state.session_id)
    assert (override.action, override.reason) == ("end_session", "finished early")
    assert await cli_in_thread("end", socket=sock) == 0
    assert "No session is running" in capsys.readouterr().out


def _says(text: str):
    """A plain answer: the judge's, which ends its turn with no verdicts."""
    from warden.llm import Message, Response

    return Response(message=Message(role="assistant", content=text), model="scripted")


def _asks(text: str):
    """The desk model asking, as its JSON answer."""
    return _answer(say=text, decision="none")


def _decides(*, action, minutes=None, reason="", app_id=None, say=""):
    """The desk model deciding, as its JSON answer (``app_id`` is the conversation's own)."""
    return _answer(say=say, decision=action, minutes=minutes, reason=reason)


def _answer(**body):
    import json

    from warden.llm import Message, Response

    body = {"say": "", "decision": "none", "minutes": None, "reason": ""} | body
    return Response(message=Message(role="assistant", content=json.dumps(body)), model="scripted")


class Terminal:
    """Stands in for the user at a terminal: answers prompts from a script, keeps output."""

    def __init__(self, *answers: str | BaseException) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []
        self.out: list[str] = []

    def ask(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self.answers:
            raise EOFError
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def say(self, text: str) -> None:
        self.out.append(text)

    @property
    def text(self) -> str:
        return "\n".join(self.out)


@pytest.fixture
async def blocked_steam(short_dir, tmp_path):
    """Start a daemon whose model plays a script, in a session with Steam judged off-task."""
    from warden.llm import ScriptedBackend
    from warden.models import Verdict

    started: list[tuple[Daemon, asyncio.Task[None], Store]] = []

    async def start(*answers):
        # The first answer is the judge's, at session start: it judges nothing.
        llm = ScriptedBackend([_says("Done."), *answers])
        store = Store(tmp_path / "w.db")
        d = Daemon(
            Config(),
            store,
            socket_path=short_dir / "warden.sock",
            sense=Sense(),
            focus_detect=lambda: None,
            browser=None,
            autotick=False,
            llm=llm,
        )
        ready = asyncio.Event()
        runner = asyncio.create_task(d.run(ready=ready))
        started.append((d, runner, store))
        await asyncio.wait_for(ready.wait(), 2)
        await d.start_session("physics worksheet", 45)
        await d.tick()
        await d.drain()
        verdict = Verdict(app_id=STEAM, ts=d._clock(), verdict="off", reason="t", source="agent")
        await d.add_verdict(verdict)
        await d.tick()
        return d, llm

    yield start
    for d, runner, store in started:
        d.stop()
        await asyncio.wait_for(runner, 2)
        store.close()


async def override_in_thread(d: Daemon, terminal: Terminal, app: str | None = None) -> int:
    return await asyncio.to_thread(
        cli.run_override,
        d.socket_path,
        app,
        ask=terminal.ask,
        say=terminal.say,
        label="scripted",
        width=200,
    )


async def test_override_grants_a_pass(blocked_steam):
    d, _ = await blocked_steam(
        _asks("Which question needs it, and for how long?"),
        _decides(action="grant", app_id=STEAM, minutes=10, reason="the sim for question 3"),
    )
    terminal = Terminal("the worksheet's simulation runs in it", "question 3, ten minutes")
    assert await override_in_thread(d, terminal) == 0
    session = d.status()["session"]
    [granted] = session["passes"]
    assert terminal.out == [
        "Blocked: steam (off-task)",
        "Why do you need steam?",
        "(3 of 3 overrides left · /end ends the session · Ctrl-C leaves)",
        "warden: Which question needs it, and for how long?",
        f"Pass: steam for 10 min, until {cli.clock_text(granted['until'])}. 2 overrides left.",
    ]
    assert terminal.prompts == ["> ", "> "]
    assert session["overrides_used"] == 1


async def test_override_denied(blocked_steam):
    d, _ = await blocked_steam(
        _decides(action="deny", reason="a game is not part of the worksheet"),
    )
    terminal = Terminal("I'm bored")
    assert await override_in_thread(d, terminal, "steam") == 1
    assert terminal.out[-2:] == [
        "Denied: a game is not part of the worksheet",
        "Nothing changed. To stop working, `warden end` ends the session.",
    ]
    assert d.status()["session"]["passes"] == []


async def test_override_ends_the_session_once_the_user_confirms(blocked_steam):
    d, _ = await blocked_steam(_decides(action="end_session", reason="done with the worksheet"))
    state = d.status()["session"]
    terminal = Terminal("I'm done, the worksheet is finished", "")
    assert await override_in_thread(d, terminal) == 0
    assert terminal.prompts[-1] == "End the session now? [Y/n] "
    assert terminal.out[-1].startswith('Ended "physics worksheet"')
    assert d.status()["session"] is None
    [record] = d.store.overrides(state["id"])
    assert (record.action, record.reason) == ("end_session", "done with the worksheet")


async def test_slash_end_ends_the_session_with_no_model(blocked_steam):
    d, llm = await blocked_steam()
    state = d.status()["session"]
    terminal = Terminal("/end", "finished early")
    assert await override_in_thread(d, terminal) == 0
    assert d.status()["session"] is None
    assert len(llm.requests) == 1  # the judge's, at session start: the override asked nothing
    [record] = d.store.overrides(state["id"])
    assert (record.action, record.reason) == ("end_session", "finished early")


async def test_an_unreachable_model_offers_a_fallback_pass(blocked_steam):
    from warden.llm import LLMUnavailable

    d, _ = await blocked_steam(LLMUnavailable("down"), LLMUnavailable("down"))
    terminal = Terminal("I need the level editor for question 4", "y")
    assert await override_in_thread(d, terminal) == 0
    assert terminal.out[-2].startswith("Can't reach the model (scripted): ")
    assert terminal.prompts[-1] == "Take a 5-minute pass for steam on what you said? [y/N] "
    assert terminal.out[-1].startswith("Pass: steam for 5 min")


async def test_declining_the_fallback_changes_nothing(blocked_steam):
    from warden.llm import LLMUnavailable

    d, _ = await blocked_steam(LLMUnavailable("down"), LLMUnavailable("down"))
    terminal = Terminal("I need it", "")
    assert await override_in_thread(d, terminal) == 1
    assert terminal.out[-1] == "Nothing changed. `warden end` ends the session if you want to stop."
    assert d.status()["session"]["passes"] == []


async def test_leaving_an_override_changes_nothing(blocked_steam):
    d, _ = await blocked_steam(_asks("Why?"))
    terminal = Terminal("let me in", KeyboardInterrupt())
    assert await override_in_thread(d, terminal) == 130
    assert terminal.out[-1] == "Nothing changed."
    assert d.status()["session"]["passes"] == []
    assert d._session is not None and d._session.override is None  # the daemon dropped it


async def test_override_with_nothing_blocked(daemon):
    await daemon.start_session("physics worksheet", 45)
    terminal = Terminal()
    assert await override_in_thread(daemon, terminal) == 0
    assert terminal.out[0] == "Nothing is blocked right now, so there's nothing to override."


async def test_override_without_a_session(daemon):
    terminal = Terminal()
    assert await override_in_thread(daemon, terminal) == 0
    assert terminal.out == ["No session is running."]


def test_override_needs_a_terminal(short_dir, capsys):
    assert run_cli("override", socket=short_dir / "warden.sock") == 2
    assert "run it in a terminal" in capsys.readouterr().err


BLOCKED = [
    {"key": "app-steam-1.scope", "name": "steam", "status": "off-task", "strikes": 1},
    {
        "key": "app-steam-app322170-2.scope",
        "name": "GeometryDash.exe",
        "status": "frozen",
        "strikes": 3,
    },
    {"key": "www.youtube.com", "name": "www.youtube.com", "status": "struck", "strikes": 2},
]


def test_pick_from_a_numbered_list():
    terminal = Terminal("9", "x", "2")
    assert cli._pick(BLOCKED, None, ask=terminal.ask, say=terminal.say) == BLOCKED[1]
    assert terminal.out[:4] == [
        "Blocked now:",
        "  1  steam             off-task, 1 strike",
        "  2  GeometryDash.exe  frozen, 3 strikes",
        "  3  www.youtube.com   struck, 2 strikes",
    ]
    assert terminal.out[-1] == "Type a number from 1 to 3."


@pytest.mark.parametrize(
    ("app", "picked"), [("youtube", 2), ("GEOMETRYDASH.EXE", 1), ("www.youtube.com", 2)]
)
def test_pick_by_name(app, picked):
    terminal = Terminal()
    assert cli._pick(BLOCKED, app, ask=terminal.ask, say=terminal.say) == BLOCKED[picked]
    assert terminal.prompts == []


def test_pick_an_app_that_is_not_blocked():
    terminal = Terminal()
    assert cli._pick(BLOCKED, "discord", ask=terminal.ask, say=terminal.say) is None
    assert terminal.out == [
        "discord isn't blocked. Blocked now: steam, GeometryDash.exe, www.youtube.com"
    ]


def test_names_from_the_desktop_are_safe_to_print():
    blocked = [{"key": "k", "name": "evil\x1b]0;pwned\x07name", "status": "frozen", "strikes": 0}]
    terminal = Terminal()
    cli._pick(blocked, None, ask=terminal.ask, say=terminal.say)
    assert "\x1b" not in terminal.text and "\x07" not in terminal.text
