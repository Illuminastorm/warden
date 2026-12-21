"""The bar module and ``warden status`` text (Chunk 15): time left, red when off-task, and
"Warden off" when the daemon is down or its heartbeat has stopped."""

import asyncio
import json
import re
import shutil
import socket
import tempfile
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

import warden.status
from warden.actuators import Host
from warden.cli import main
from warden.config import Config
from warden.daemon import Daemon
from warden.models import ProcInfo, Verdict
from warden.sensors.procs import load_fixture
from warden.status import ask_status, clock_text, format_status, minutes_text, waybar
from warden.store import Store

REPO = Path(__file__).parent.parent
FIXTURES = Path(__file__).parent / "fixtures"
T0 = 1_796_212_200.0
NOW = T0 + 780  # 13 minutes into a 45-minute session: 32 minutes left
STEAM = r"app-Hyprland-gtk\x2dlaunch-a2d6895d.scope"
GAME = "app-steam-app322170-42266.scope"
CHROMIUM = "app-org.chromium.Chromium-46469.scope"
YOUTUBE = "www.youtube.com"


def a_status(*, dry_run: bool = True, **session_over) -> dict:
    """What ``Daemon.status()`` answers mid-session."""
    session = {
        "id": "abc",
        "task": "physics worksheet",
        "minutes": 45,
        "started_at": T0,
        "ends_at": T0 + 2700,
        "remaining_s": 1920.0,
        "focus_adapter": "hyprland",
        "apps": 9,
        "focused": {"app_id": CHROMIUM, "name": "chromium", "title": "Physics - Wikipedia"},
        "triggers": 14,
        "offtask": [],
        "frozen": [],
        "strikes": {},
        "overrides_used": 0,
        "overrides_max": 3,
        "sensed_at": NOW - 1,
        "watching_since": T0,
        "names": {},
    }
    session.update(session_over)
    return {
        "pid": 1,
        "now": NOW,
        "dry_run": dry_run,
        "tick_s": 2.0,
        "focus_adapter": "hyprland",
        "browser": {"listening": True, "connected": 1},
        "session": session,
    }


def idle_status() -> dict:
    status = a_status()
    status["session"] = None
    return status


DOWN_SINCE = T0 + 600  # the model stopped answering 10 minutes into the session
OUT_OF_USAGE = "Claude Code is out of usage"


def with_model(status: dict, state: str = "unavailable", **fields) -> dict:
    """``status`` with the daemon's ``model`` report (``Daemon.status()["model"]``)."""
    failure = {"at": NOW - 5, "backend": "claude-code", "cause": "usage", "reason": OUT_OF_USAGE}
    model = {
        "state": state,
        "since": DOWN_SINCE,
        "backend": "claude-code",
        "fallback": "ollama",
        "cause": "usage",
        "reason": OUT_OF_USAGE,
        "last_failure": failure,
    }
    status["model"] = model | fields
    return status


# --- time left --------------------------------------------------------------------------------


def test_the_bar_shows_time_left_and_the_task():
    bar = waybar(a_status())
    assert bar["text"] == "32 min · physics worksheet"
    assert bar["alt"] == "ontask"
    assert bar["class"] == ["ontask", "dryrun"]
    assert bar["percentage"] == 29  # of the session gone
    tooltip = bar["tooltip"].splitlines()
    assert (
        tooltip[0] == f'"physics worksheet": 32 min left of 45 min, until {clock_text(T0 + 2700)}'
    )
    assert "Dry run: Warden watches and logs, and acts on nothing." in tooltip


def test_a_live_session_has_no_dry_run_class():
    bar = waybar(a_status(dry_run=False))
    assert bar["class"] == ["ontask"]
    assert "Dry run" not in bar["tooltip"]


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (2700, "45 min"),
        (2699, "45 min"),  # a countdown: rounded up, so it reads 45 for the first minute
        (2640, "44 min"),
        (61, "2 min"),
        (60, "1 min"),
        (1, "1 min"),  # never "0 min" while time is left
        (0, "0 min"),
        (-5, "0 min"),
        (3600, "1h00"),
        (5400, "1h30"),
        (5401, "1h31"),
    ],
)
def test_time_left_counts_down_in_whole_minutes(seconds, text):
    assert minutes_text(seconds) == text


def test_a_long_task_is_cut_short_on_the_bar():
    bar = waybar(a_status(task="a very long task name that goes on and on"))
    assert bar["text"] == "32 min · a very long task name t…"
    assert '"a very long task name that goes on and on"' in bar["tooltip"]


# --- red when off-task --------------------------------------------------------------------------


def test_the_bar_turns_red_when_an_app_is_off_task():
    bar = waybar(a_status(offtask=[STEAM], names={STEAM: "steam"}, strikes={STEAM: 1}))
    assert bar["text"] == "32 min · off-task: steam"
    assert bar["alt"] == "offtask"
    # "active" is the class omarchy-shell's command module draws in the theme's red
    assert bar["class"] == ["offtask", "active", "dryrun"]
    assert bar["tooltip"].splitlines()[0] == "Off-task: steam"


def test_an_off_task_site_turns_it_red_too():
    bar = waybar(a_status(offtask=[YOUTUBE], names={YOUTUBE: YOUTUBE}))
    assert bar["text"] == "32 min · off-task: www.youtube.com"
    assert "active" in bar["class"]


def test_the_focused_off_task_app_is_named_first():
    focused = {"app_id": GAME, "name": "Geometry Dash", "title": "Geometry Dash"}
    status = a_status(
        offtask=sorted([STEAM, GAME]),
        names={STEAM: "steam", GAME: "Geometry Dash"},
        focused=focused,
    )
    bar = waybar(status)
    assert bar["text"] == "32 min · off-task: Geometry Dash +1"
    assert bar["tooltip"].splitlines()[0] == "Off-task: Geometry Dash, steam"


def test_a_frozen_app_does_not_keep_the_bar_red():
    """A frozen app is still off-task to the policy, but Warden is holding it: you are back on
    task, so the bar is too."""
    status = a_status(dry_run=False, offtask=[STEAM], frozen=[STEAM], names={STEAM: "steam"})
    bar = waybar(status)
    assert bar["text"] == "32 min · physics worksheet"
    assert bar["alt"] == "ontask"
    assert bar["class"] == ["ontask", "frozen"]
    assert "Frozen: steam" in bar["tooltip"].splitlines()


def test_in_a_dry_run_nothing_was_really_frozen():
    bar = waybar(a_status(offtask=[STEAM], frozen=[STEAM], names={STEAM: "steam"}))
    assert bar["class"] == ["ontask", "frozen", "dryrun"]
    assert "Would be frozen: steam" in bar["tooltip"].splitlines()


def test_an_app_name_is_one_short_line():
    bar = waybar(a_status(offtask=[STEAM], names={STEAM: "evil\nname\twith a very long tail"}))
    assert bar["text"] == "32 min · off-task: evil name with a ve…"
    assert "\n" not in bar["text"]


# --- Warden off ---------------------------------------------------------------------------------


def test_warden_off_when_the_daemon_is_not_running():
    bar = waybar(None)
    assert bar["text"] == "Warden off"
    assert bar["alt"] == "off"
    assert bar["class"] == ["off"]
    assert bar["percentage"] == 0
    assert "systemctl --user start warden" in bar["tooltip"]


def test_warden_off_says_why():
    bar = waybar(None, down="The warden daemon is not answering (timed out).")
    assert bar["text"] == "Warden off"
    assert bar["tooltip"] == "The warden daemon is not answering (timed out)."


@pytest.mark.parametrize(
    ("tick_s", "quiet", "stalled"),
    [(2.0, 4, False), (2.0, 15, False), (2.0, 16, True), (2.0, 40, True), (10.0, 40, False)],
)
def test_warden_off_when_its_heartbeat_stops(tick_s, quiet, stalled):
    """The daemon answers, but hasn't sensed the desktop for a while (a stuck tick, sensing
    that keeps failing): it isn't watching, so the bar says it's off."""
    status = a_status(sensed_at=NOW - quiet)
    status["tick_s"] = tick_s
    bar = waybar(status)
    if not stalled:
        assert bar["alt"] == "ontask"
        return
    assert bar["text"] == "Warden off"
    assert bar["alt"] == "off"
    assert bar["class"] == ["off", "stalled", "dryrun"]
    assert bar["tooltip"].splitlines() == [
        f'Warden has sensed nothing for {quiet} s, so it is not watching "physics worksheet".',
        "See: journalctl --user -u warden",
    ]


def test_a_session_just_begun_has_time_for_its_first_tick():
    assert waybar(a_status(sensed_at=None, watching_since=NOW - 3))["alt"] == "ontask"
    assert waybar(a_status(sensed_at=None, watching_since=NOW - 80))["alt"] == "off"


def test_a_daemon_from_before_the_heartbeat_still_gets_a_bar():
    """The CLI is updated the moment the repo is; the service runs the old code until it is
    restarted. Without a heartbeat there is no stall to judge, and names fall back to keys."""
    status = a_status(offtask=[STEAM])
    del status["tick_s"]
    for key in ("sensed_at", "watching_since", "names"):
        del status["session"][key]
    bar = waybar(status)
    assert bar["alt"] == "offtask"
    assert bar["text"] == "32 min · off-task: app-Hyprland-gtk\\x2…"


# --- idle, errors, and what every bar can read ----------------------------------------------------


def test_idle_is_a_quiet_label():
    bar = waybar(idle_status())
    assert bar["text"] == "Warden idle"
    assert bar["alt"] == "idle"
    assert bar["class"] == ["idle", "dryrun"]
    assert 'warden start "what you are doing" 45m' in bar["tooltip"]


def test_a_status_the_bar_cannot_read_still_gives_a_line():
    bar = waybar({"session": "not a session"})
    assert bar["text"] == "Warden error"
    assert bar["class"] == ["error"]
    assert "warden status" in bar["tooltip"]


def test_waybar_gets_escaped_markup_and_plain_bars_get_plain_text():
    status = a_status(task="R&D <draft>")
    marked = waybar(status)
    assert marked["text"] == "32 min · R&amp;D &lt;draft&gt;"
    assert '"R&amp;D &lt;draft&gt;"' in marked["tooltip"]
    plain = waybar(status, markup=False)
    assert plain["text"] == "32 min · R&D <draft>"
    assert '"R&D <draft>"' in plain["tooltip"]


def every_state() -> list[dict | None]:
    stalled = a_status(sensed_at=NOW - 60)
    return [
        None,
        idle_status(),
        a_status(),
        a_status(offtask=[STEAM], names={STEAM: "steam"}),
        a_status(offtask=[STEAM], frozen=[STEAM], names={STEAM: "steam"}),
        a_status(dry_run=False, offtask=[YOUTUBE]),
        stalled,
        a_status(paused_until=NOW + 300, sensed_at=NOW - 600),
        {"session": "not a session"},
        with_model(a_status()),
        with_model(a_status(offtask=[STEAM]), "fallback"),
        with_model(idle_status()),
        with_model(a_status(), "unavailable", since="10:42", reason=None),
    ]


@pytest.mark.parametrize("markup", [True, False])
def test_every_state_suits_waybar_and_omarchy_shell(markup):
    for status in every_state():
        bar = waybar(status, markup=markup)
        assert set(bar) == {"text", "alt", "tooltip", "class", "percentage"}
        assert "\n" not in json.dumps(bar)  # one line
        assert bar["text"]  # omarchy-shell shows the raw output when the text is empty
        assert "\n" not in bar["text"]
        assert bar["tooltip"]
        assert isinstance(bar["class"], list) and bar["class"][0] == bar["alt"]
        assert ("active" in bar["class"]) == (bar["alt"] == "offtask")  # red only off-task
        assert 0 <= bar["percentage"] <= 100


# --- is the model answering? ------------------------------------------------------------------------

NO_MODEL_LINE = (
    f"Model not answering since {clock_text(DOWN_SINCE)} ({OUT_OF_USAGE}). "
    "Warden takes no action on apps it can't judge."
)
FALLBACK_LINE = (
    f"The fallback model (ollama) is answering since {clock_text(DOWN_SINCE)} ({OUT_OF_USAGE})."
)


def test_the_bar_says_when_the_model_is_not_answering():
    bar = waybar(with_model(a_status()))
    assert bar["text"] == "32 min · physics worksheet"  # the text stays as it is
    assert bar["alt"] == "ontask"
    assert bar["class"] == ["ontask", "nomodel", "dryrun"]
    tooltip = bar["tooltip"].splitlines()
    assert NO_MODEL_LINE in tooltip
    assert tooltip[-1] == "Dry run: Warden watches and logs, and acts on nothing."


def test_off_task_and_no_model_at_once():
    status = with_model(a_status(dry_run=False, offtask=[STEAM], names={STEAM: "steam"}))
    bar = waybar(status)
    assert bar["text"] == "32 min · off-task: steam"
    assert bar["class"] == ["offtask", "active", "nomodel"]
    assert bar["tooltip"].splitlines()[0] == "Off-task: steam"
    assert bar["tooltip"].splitlines()[-1] == NO_MODEL_LINE


def test_the_bar_says_when_the_fallback_answers():
    bar = waybar(with_model(a_status(dry_run=False), "fallback"))
    assert bar["text"] == "32 min · physics worksheet"
    assert bar["class"] == ["ontask", "fallback"]
    assert FALLBACK_LINE in bar["tooltip"].splitlines()


@pytest.mark.parametrize("state", ["ok", "unknown"])
def test_a_model_that_answers_adds_nothing(state):
    plain = waybar(a_status())
    assert waybar(with_model(a_status(), state, reason=None, cause=None)) == plain


def test_no_model_line_outside_a_watched_session():
    """Between sessions nothing asks the model, and a stalled Warden isn't watching at all."""
    idle = waybar(with_model(idle_status()))
    assert idle["class"] == ["idle", "dryrun"]
    assert "Model" not in idle["tooltip"]
    stalled = waybar(with_model(a_status(sensed_at=NOW - 60)))
    assert stalled["class"] == ["off", "stalled", "dryrun"]
    assert "Model" not in stalled["tooltip"]


def test_a_model_report_the_bar_cannot_read_is_left_out():
    for model in ("broken", ["unavailable"], {"state": 3}, {"state": "unavailable", "since": []}):
        status = a_status()
        status["model"] = model
        bar = waybar(status)
        assert bar["alt"] == "ontask" and bar["text"] == "32 min · physics worksheet"
    bar = waybar(with_model(a_status(), since=None, reason=None))
    assert "nomodel" in bar["class"]
    assert "Model not answering. Warden takes no action on apps it can't judge." in bar["tooltip"]


def test_the_model_line_is_escaped_and_one_line():
    status = with_model(a_status(), reason="<b>odd</b>\nreason & more", fallback="q<w>")
    marked = waybar(status)
    assert "(&lt;b&gt;odd&lt;/b&gt; reason &amp; more)" in marked["tooltip"]
    assert len(marked["tooltip"].splitlines()) == 3  # task, model, dry run
    fallback = waybar(with_model(a_status(), "fallback", fallback="q<w>"), markup=False)
    assert "The fallback model (q<w>) is answering" in fallback["tooltip"]


# --- warden status as text --------------------------------------------------------------------------


def test_format_status_with_a_session():
    text = format_status(a_status())
    assert "Warden is running (dry run: nothing is acted on)." in text
    assert 'Session: "physics worksheet", 32 min left of 45 min' in text
    assert "focused: chromium — Physics - Wikipedia" in text
    assert "triggers so far: 14" in text
    assert "Browser extension: connected" in text
    assert "off-task" not in text


def test_format_status_without_a_session():
    status = idle_status()
    status["browser"] = {"listening": True, "connected": 0}
    text = format_status(status)
    assert "No session" in text
    assert "Browser extension: not connected" in text


def test_format_status_names_what_is_off_task_and_frozen():
    status = a_status(
        dry_run=False,
        offtask=[YOUTUBE, STEAM],
        frozen=[STEAM],
        strikes={STEAM: 3, YOUTUBE: 1},
        names={STEAM: "steam", YOUTUBE: YOUTUBE},
    )
    text = format_status(status)
    assert "  off-task: www.youtube.com" in text
    assert "  frozen: steam" in text
    assert "  strikes: steam 3, www.youtube.com 1" in text
    status["dry_run"] = True
    assert "  would be frozen: steam" in format_status(status)


def test_format_status_says_when_warden_has_stopped_sensing():
    text = format_status(a_status(sensed_at=NOW - 40))
    assert "  not watching: nothing sensed for 40 s (see `journalctl --user -u warden`)" in text
    assert "not watching" not in format_status(a_status())


def test_format_status_says_when_the_model_is_not_answering():
    since = clock_text(DOWN_SINCE)
    text = format_status(with_model(a_status()))
    assert (
        f"Model: not answering since {since} ({OUT_OF_USAGE}). "
        "Warden takes no action on apps it can't judge."
    ) in text.splitlines()
    text = format_status(with_model(a_status(), "fallback"))
    assert (
        f"Model: the fallback (ollama) is answering since {since} ({OUT_OF_USAGE})."
        in text.splitlines()
    )
    idle = format_status(with_model(idle_status()))  # as the last session left it
    assert f"Model: not answering since {since}" in idle


@pytest.mark.parametrize("state", ["ok", "unknown"])
def test_format_status_leaves_out_a_model_that_answers(state):
    assert "Model" not in format_status(with_model(a_status(), state, reason=None))
    assert "Model" not in format_status(a_status())  # a daemon that doesn't say


# --- asking the daemon ------------------------------------------------------------------------------


@pytest.fixture
def short_dir() -> Iterator[Path]:
    path = Path(tempfile.mkdtemp(prefix="wst-"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def hung_socket(short_dir) -> Iterator[Path]:
    """A socket that takes connections and never answers: a daemon whose loop is stuck."""
    path = short_dir / "warden.sock"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as hung:
        hung.bind(str(path))
        hung.listen()
        yield path


def test_ask_without_a_daemon(short_dir):
    status, down = ask_status(short_dir / "warden.sock")
    assert status is None
    assert down is not None
    assert "not running" in down
    assert "systemctl --user start warden" in down


def test_ask_a_daemon_that_does_not_answer(hung_socket):
    status, down = ask_status(hung_socket, timeout=0.2)
    assert status is None
    assert down == (
        "The warden daemon did not answer within 0.2 s.\n"
        "Restart it: systemctl --user restart warden"
    )


def run_cli(*argv: str, socket: Path) -> int:
    return main(["--socket", str(socket), *argv])


def test_the_bar_says_warden_off_without_a_daemon(short_dir, capsys):
    assert run_cli("status", "--waybar", socket=short_dir / "warden.sock") == 0
    out = capsys.readouterr().out
    assert out.count("\n") == 1
    bar = json.loads(out)
    assert (bar["text"], bar["class"]) == ("Warden off", ["off"])


def test_the_bar_says_warden_off_quickly_when_the_daemon_hangs(hung_socket, capsys, monkeypatch):
    monkeypatch.setattr(warden.status, "BAR_TIMEOUT_S", 0.2)
    started = time.monotonic()
    assert run_cli("status", "--waybar", socket=hung_socket) == 0
    assert time.monotonic() - started < 2
    bar = json.loads(capsys.readouterr().out)
    assert bar["text"] == "Warden off"
    assert bar["tooltip"].startswith("The warden daemon did not answer within 0.2 s.")


def test_plain_goes_with_waybar(short_dir, capsys):
    assert run_cli("status", "--plain", socket=short_dir / "warden.sock") == 2
    assert "--plain goes with --waybar" in capsys.readouterr().err


# --- the daemon's side: the heartbeat and names -------------------------------------------------------


class Clock:
    def __init__(self, now: float = T0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class Sense:
    def __init__(self) -> None:
        self.error: Exception | None = None

    def __call__(self) -> tuple[list[ProcInfo], dict[int, float | None]]:
        if self.error is not None:
            raise self.error
        return load_fixture(FIXTURES / "idle.json"), {}


class FakeHost(Host):
    """Fixture pids are alive and unprotected; no command or signal reaches the machine."""

    async def run(self, argv: list[str], timeout: float) -> tuple[int, str]:
        return 0, ""

    def signal(self, pid: int, sig: int) -> bool:
        return True

    def alive(self, pid: int) -> bool:
        return True

    def protected(self, target) -> bool:
        return False


class Rig:
    def __init__(self, daemon: Daemon, clock: Clock, sense: Sense) -> None:
        self.daemon, self.clock, self.sense = daemon, clock, sense

    async def tick(self, seconds: float = 2.0) -> None:
        self.clock.now += seconds
        await self.daemon.tick()


@pytest.fixture
async def rig(tmp_path, short_dir) -> AsyncIterator[Rig]:
    clock, sense = Clock(), Sense()
    with Store(tmp_path / "w.db") as store:
        daemon = Daemon(
            Config(),
            store,
            socket_path=short_dir / "warden.sock",
            sense=sense,
            focus_detect=lambda: None,
            browser=None,
            clock=clock,
            host=FakeHost(ledger=short_dir / "frozen.json"),
            autotick=False,
        )
        yield Rig(daemon, clock, sense)
        await daemon.shutdown()


async def test_the_daemon_reports_a_heartbeat(rig):
    await rig.daemon.start_session("physics worksheet", 45)
    status = rig.daemon.status()
    assert status["tick_s"] == 2.0
    assert status["session"]["sensed_at"] is None
    assert status["session"]["watching_since"] == T0
    assert waybar(status)["alt"] == "ontask"

    await rig.tick()
    status = rig.daemon.status()
    assert status["session"]["sensed_at"] == T0 + 2
    assert waybar(status)["text"] == "45 min · physics worksheet"

    rig.clock.now += 40  # no tick for 40 s: the session loop is stuck
    bar = waybar(rig.daemon.status())
    assert (bar["text"], bar["class"][:2]) == ("Warden off", ["off", "stalled"])


async def test_a_tick_that_cannot_sense_is_no_heartbeat(rig):
    await rig.daemon.start_session("physics worksheet", 45)
    await rig.tick()
    rig.sense.error = OSError("no /proc")
    for _ in range(10):
        await rig.tick()
    status = rig.daemon.status()
    assert status["session"]["sensed_at"] == T0 + 2
    assert waybar(status)["class"][:2] == ["off", "stalled"]


async def test_a_resumed_session_is_watched_from_the_resume(rig):
    state = await rig.daemon.start_session("physics worksheet", 45)
    await rig.tick()
    await rig.daemon.shutdown()  # the service stops; the session stays open
    rig.clock.now += 600
    assert await rig.daemon.resume() == state
    status = rig.daemon.status()
    assert status["session"]["sensed_at"] is None
    assert status["session"]["watching_since"] == T0 + 602
    assert waybar(status)["alt"] == "ontask"


async def test_the_bar_is_red_while_an_app_is_off_task_and_calms_once_it_is_frozen(rig):
    await rig.daemon.start_session("physics worksheet", 45)
    await rig.tick()
    off = Verdict(app_id=STEAM, ts=rig.clock.now, verdict="off", reason="t", source="agent")
    assert await rig.daemon.add_verdict(off)
    await rig.tick()  # the policy opens Steam's off-task episode

    status = rig.daemon.status()
    assert status["session"]["offtask"] == [STEAM]
    assert status["session"]["names"] == {STEAM: "steam"}
    bar = waybar(status)
    assert bar["text"] == "45 min · off-task: steam"
    assert "active" in bar["class"]

    for _ in range(65):  # past the freeze rung (2 min)
        await rig.tick()
    await rig.daemon.drain()
    status = rig.daemon.status()
    assert status["session"]["frozen"] == [STEAM]
    bar = waybar(status)
    assert bar["alt"] == "ontask"
    assert "frozen" in bar["class"]
    assert "Would be frozen: steam" in bar["tooltip"].splitlines()  # a dry run
    assert "  strikes: steam 1" in format_status(status)


@pytest.fixture
async def running(short_dir, tmp_path) -> AsyncIterator[Daemon]:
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


async def test_the_bar_from_a_running_daemon(running, capsys):
    sock = running.socket_path
    assert await asyncio.to_thread(run_cli, "status", "--waybar", socket=sock) == 0
    assert json.loads(capsys.readouterr().out)["alt"] == "idle"

    await running.start_session("R&D notes", 25)
    await running.tick()
    assert await asyncio.to_thread(run_cli, "status", "--waybar", socket=sock) == 0
    bar = json.loads(capsys.readouterr().out)
    assert (bar["text"], bar["alt"]) == ("25 min · R&amp;D notes", "ontask")
    assert await asyncio.to_thread(run_cli, "status", "--waybar", "--plain", socket=sock) == 0
    assert json.loads(capsys.readouterr().out)["text"] == "25 min · R&D notes"


# --- the docs ----------------------------------------------------------------------------------------


def doc_blocks() -> list[tuple[str, str]]:
    text = (REPO / "docs" / "waybar.md").read_text()
    return re.findall(r"```(\w+)\n(.*?)```", text, re.S)


def test_the_waybar_snippet_runs_warden_status():
    configs = [json.loads(body) for lang, body in doc_blocks() if lang == "json"]
    module = next(c["custom/warden"] for c in configs if "custom/warden" in c)
    assert module["return-type"] == "json"
    assert module["exec"] == "warden status --waybar"
    assert module["interval"] <= 10


def test_the_omarchy_shell_snippet_runs_warden_status_plain():
    configs = [json.loads(body) for lang, body in doc_blocks() if lang == "json"]
    shell = next(c for c in configs if "bar" in c)
    [entry] = [e for section in shell["bar"]["layout"].values() for e in section]
    assert entry["type"] == "command"
    assert entry["exec"] == "warden status --waybar --plain"


def test_the_css_styles_only_classes_the_bar_sets():
    emitted = {c for status in every_state() for c in waybar(status)["class"]}
    css = "\n".join(body for lang, body in doc_blocks() if lang == "css")
    styled = set(re.findall(r"#custom-warden\.([\w-]+)", css))
    assert {"offtask", "off", "idle"} <= styled <= emitted


def test_a_break_shows_as_paused_not_as_warden_off():
    status = a_status(paused_until=NOW + 300, sensed_at=NOW - 600)  # nothing sensed: on purpose
    bar = waybar(status)
    assert bar["alt"] == "paused"
    assert bar["text"] == f"paused till {clock_text(NOW + 300)} · physics worksheet"
    assert "warden resume" in bar["tooltip"]
    text = format_status(status)
    assert f"paused until {clock_text(NOW + 300)}" in text
    assert "not watching" not in text


@pytest.mark.parametrize(
    ("used", "most", "line"),
    [
        (0, 1, "1 of 1 break left (5 min each)."),
        (1, 3, "2 of 3 breaks left (5 min each)."),
        (0, 0, "No breaks in this session (one per 30 min of a session)."),
    ],
)
def test_status_says_how_many_breaks_are_left(used, most, line):
    status = a_status(pauses_used=used, pauses_max=most, pause_minutes=5)
    assert f"  {line}" in format_status(status).splitlines()
