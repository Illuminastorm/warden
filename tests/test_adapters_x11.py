"""The X11 focus adapter: parsing what the real `xprop` prints (recorded on Xvfb + openbox/i3
into tests/fixtures/x11/, hostname replaced by "host"), the whole subprocess path against a
stand-in `xprop` on PATH (events, the 1.5 s debounce, same-window suppression, xprop dying,
reconnects and giving up), and detect(). No X server, window manager or model needed."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from warden.adapters import base, hyprland, x11
from warden.adapters.base import FocusAdapter, FocusEvent
from warden.adapters.x11 import (
    X11Adapter,
    X11Error,
    XWindow,
    decode_string,
    is_local_machine,
    parse_active_line,
    parse_window,
)

FIXTURES = Path(__file__).parent / "fixtures" / "x11"
REC_PID = 11293  # the pid of the xterm the window-*.txt fixtures were recorded from
ALPHA, BETA, GAMMA = 0x400012, 0x600012, 0x800012  # window ids as openbox handed them out
HOST = "host"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="ascii")


def window_text(name: str = "window-xterm.txt", *, pid: int = REC_PID, title: str = "") -> str:
    """A recorded `xprop -id` printout, with the pid (and the WM_NAME "Delta") swapped."""
    text = fixture(name).replace(str(REC_PID), str(pid))
    return text.replace('"Delta"', f'"{title}"') if title else text


# --- pure parts: the spy lines --------------------------------------------------------------


def test_parse_active_line_reads_recorded_openbox_output():
    lines = fixture("spy-openbox.txt").splitlines()
    assert [parse_active_line(line) for line in lines] == [
        GAMMA,
        0,  # openbox clears the active window between two switches
        BETA,
        0,
        GAMMA,
        0,
        0xC00012,
        GAMMA,  # the focused window closed: openbox moved focus straight on
    ]


def test_parse_active_line_reads_recorded_i3_output():
    # i3 switches without an empty moment, sets None (0x0) on an empty workspace, and may
    # announce the same window twice (after the focused window was closed).
    alpha, beta, gamma = 0x600012, 0x800012, 0xA00012
    assert [parse_active_line(line) for line in fixture("spy-i3.txt").splitlines()] == [
        gamma,
        alpha,
        beta,
        gamma,
        alpha,
        beta,
        0,
        beta,
        alpha,
        beta,
        beta,
    ]


def test_no_active_window_reads_as_zero():
    # "not found.": a window manager made the atom but nothing is focused.
    (line,) = fixture("spy-openbox-no-windows.txt").splitlines()
    assert parse_active_line(line) == 0


@pytest.mark.parametrize("name", ["spy-no-window-manager.txt", "spy-server-gone.stdout"])
def test_no_such_atom_means_no_window_manager_yet(name):
    # "no such atom on any window.": no EWMH window manager has run on this X server yet.
    (line,) = fixture(name).splitlines()
    assert parse_active_line(line) == x11.NO_ATOM


@pytest.mark.parametrize(
    "line",
    [
        "",
        "garbage",
        "_NET_ACTIVE_WINDOW(WINDOW): window id # ",
        "_NET_ACTIVE_WINDOW(WINDOW): window id # zz",
        "_NET_CLIENT_LIST(WINDOW): window id # 0x400012",
        'WM_NAME(STRING) = "_NET_ACTIVE_WINDOW(WINDOW): window id # 0x1"',
        "x_NET_ACTIVE_WINDOW(WINDOW): window id # 0x1",
        "xprop:  unable to open display ':71'",
    ],
)
def test_parse_active_line_ignores_anything_else(line):
    assert parse_active_line(line) is None


def test_parse_active_line_takes_the_first_of_several_ids():
    line = "_NET_ACTIVE_WINDOW(WINDOW): window id # 0x400012, 0x0\n"
    assert parse_active_line(line) == ALPHA


# --- pure parts: a window's properties -------------------------------------------------------


def test_parse_window_xterm_falls_back_to_wm_name():
    # xterm -T sets WM_NAME only; _NET_WM_NAME is "not found."
    assert parse_window(fixture("window-xterm.txt")) == XWindow(REC_PID, "Delta", HOST)


def test_parse_window_decodes_utf8_and_xprops_escapes():
    window = parse_window(fixture("window-utf8.txt"))
    # Quotes and backslashes unescaped; newline, tab and ESC are control characters, so
    # clean_title turns them into U+FFFD: a title can't break a log line or a terminal.
    assert window.title == 'Café — "quoted" back\\slash�new line�tab �[31mred ◑'
    assert window.pid == REC_PID


def test_parse_window_replaces_undecodable_bytes():
    window = parse_window(fixture("window-bad-utf8.txt"))
    assert window.title == "bad �� utf8 �"
    assert window.pid == REC_PID


def test_a_title_that_looks_like_xprop_output_is_just_a_title():
    window = parse_window(fixture("window-injected-title.txt"))
    assert window.title == 'x", WM_CLIENT_MACHINE(STRING) = "elsewhere"�_NET_WM_PID(CARDINAL) = 1'
    assert (window.pid, window.machine) == (REC_PID, HOST)


def test_parse_window_title_fallbacks():
    assert parse_window(fixture("window-empty-net-name.txt")).title == "Delta"
    assert parse_window(fixture("window-two-strings.txt")).title == "One"
    assert parse_window(fixture("window-latin1.txt")).title == "Latin été"
    assert parse_window(fixture("window-compound-text.txt")).title == "Comp été"
    assert parse_window(fixture("window-no-title.txt")).title is None


def test_parse_window_without_a_pid():
    assert parse_window(fixture("window-no-pid.txt")) == XWindow(None, "Delta", HOST)


def test_parse_window_remote_client_keeps_its_machine():
    assert parse_window(fixture("window-remote.txt")).machine == "elsewhere"


@pytest.mark.parametrize("value", ["0", "-5", "abc", "", "99999999999999999999999"])
def test_parse_window_unusable_pid_is_none(value):
    text = fixture("window-xterm.txt").replace(str(REC_PID), value)
    assert parse_window(text).pid is None


def test_parse_window_with_nothing_readable_raises():
    with pytest.raises(X11Error):
        parse_window(fixture("window-gone.stdout"))
    with pytest.raises(X11Error):
        parse_window("")


def test_decode_string_handles_every_escape():
    assert decode_string(r'"a\"b\\c\nd\te\033f\101"', "UTF8_STRING") == 'a"b\\c\nd\te\x1bfA'
    assert decode_string(r'"\303\251"', "UTF8_STRING") == "é"
    assert decode_string(r'"\351"', "STRING") == "é"  # STRING is Latin-1
    assert decode_string('"déjà"', "STRING") == "déjà"  # already text: a non-C locale
    assert decode_string('"One", "Two"', "UTF8_STRING") == "One"
    assert decode_string('<Invalid UTF-8 string: Forbidden value> "a\\377"', "UTF8_STRING") == (
        "a�"
    )
    assert decode_string("", "UTF8_STRING") is None
    assert decode_string("not quoted", "STRING") is None
    assert decode_string('"unterminated', "STRING") == "unterminated"


@pytest.mark.parametrize(
    ("machine", "host", "local"),
    [
        (None, "box", True),  # not set: the client's pid is taken at its word
        ("", "box", True),
        ("box", "box", True),
        ("BOX", "box", True),
        ("box.example.com", "box", True),
        ("box", "box.example.com", True),
        ("box.example.com.", "box.example.com", True),
        ("elsewhere", "box", False),
        ("box.a.com", "box.b.com", False),
        ("boxer", "box", False),
        ("localhost", "box", False),
    ],
)
def test_is_local_machine(machine, host, local):
    assert is_local_machine(machine, host) is local


# --- detect() ---------------------------------------------------------------------------------


def _which_found(name: str) -> str | None:
    return f"/usr/bin/{name}"


@pytest.mark.parametrize(
    "env",
    [
        {"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0"},
        {"DISPLAY": ":0"},  # a systemd user service: DISPLAY imported, no session type
        {"XDG_SESSION_TYPE": "tty", "DISPLAY": ":1"},  # startx from a tty
        {"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0", "I3SOCK": "/run/user/1000/i3/ipc"},
    ],
)
def test_detect_on_an_x11_session(env):
    adapter = x11.detect(env, which=_which_found)
    assert isinstance(adapter, X11Adapter)
    assert isinstance(adapter, FocusAdapter)
    assert adapter.name == "x11"
    assert adapter.display == env["DISPLAY"]


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"XDG_SESSION_TYPE": "x11"},  # no DISPLAY: nothing to talk to
        {"XDG_SESSION_TYPE": "x11", "DISPLAY": ""},
        # Wayland sessions set DISPLAY for XWayland: never the X11 adapter there.
        {"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-1", "DISPLAY": ":0"},
        {"WAYLAND_DISPLAY": "wayland-1", "DISPLAY": ":0"},
        {"XDG_SESSION_TYPE": "wayland", "DISPLAY": ":0"},
        {"HYPRLAND_INSTANCE_SIGNATURE": "sig", "WAYLAND_DISPLAY": "wayland-1", "DISPLAY": ":0"},
        # A service that got DISPLAY but not WAYLAND_DISPLAY from Hyprland or Sway.
        {"HYPRLAND_INSTANCE_SIGNATURE": "sig", "DISPLAY": ":0"},
        {"SWAYSOCK": "/run/user/1000/sway-ipc.1000.1.sock", "DISPLAY": ":0"},
        {"XDG_SESSION_TYPE": "tty"},
    ],
)
def test_detect_not_on_anything_else(env):
    assert x11.detect(env, which=_which_found) is None


def test_detect_needs_xprop(caplog):
    caplog.set_level(logging.INFO, logger="warden.adapters.x11")
    env = {"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0"}
    assert x11.detect(env, which=lambda name: None) is None
    assert "xprop" in caplog.text


DESKTOP_VARS = (
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XDG_SESSION_TYPE",
    "XDG_CURRENT_DESKTOP",
    "HYPRLAND_INSTANCE_SIGNATURE",
    "SWAYSOCK",
    "I3SOCK",
)


@pytest.fixture
def desktop(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Set the session's environment as a desktop would, with stand-in xprop, swaymsg,
    i3-msg and hyprctl on PATH, so only the environment decides who answers."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for tool in ("xprop", "swaymsg", "i3-msg", "hyprctl"):
        path = bindir / tool
        path.write_text("#!/bin/sh\nexit 1\n")
        path.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ.get('PATH', '')}")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))

    def set_env(**env: str) -> None:
        for var in DESKTOP_VARS:
            monkeypatch.delenv(var, raising=False)
        for var, value in env.items():
            monkeypatch.setenv(var, value)

    return set_env


def test_base_detect_never_picks_x11_on_wayland_with_xwayland(desktop):
    desktop(XDG_SESSION_TYPE="wayland", WAYLAND_DISPLAY="wayland-1", DISPLAY=":0")
    assert base.detect() is None
    desktop(WAYLAND_DISPLAY="wayland-1", DISPLAY=":0")  # a service without the session type
    assert base.detect() is None
    # GNOME / KDE on Wayland: no adapter of ours answers.
    desktop(XDG_CURRENT_DESKTOP="GNOME", WAYLAND_DISPLAY="wayland-0", DISPLAY=":0")
    assert base.detect() is None


def test_base_detect_picks_x11_on_x11(desktop):
    desktop(XDG_SESSION_TYPE="x11", DISPLAY=":0", XDG_CURRENT_DESKTOP="GNOME")
    adapter = base.detect()
    assert isinstance(adapter, X11Adapter) and adapter.display == ":0"


def test_base_detect_picks_x11_under_i3(desktop):
    # i3 has an IPC socket like Sway's, but its events carry no pids: the X11 adapter, which
    # reads _NET_WM_PID, is i3's adapter. Sway's detect() answers only for SWAYSOCK.
    desktop(XDG_SESSION_TYPE="x11", DISPLAY=":0", I3SOCK="/run/user/1000/i3/ipc-socket.1")
    adapter = base.detect()
    assert isinstance(adapter, X11Adapter)


# --- the stand-in xprop --------------------------------------------------------------------

# Plays `xprop -root -spy _NET_ACTIVE_WINDOW` (prints the "current" file, then whatever the
# test appends to "spy"; exits as real xprop does when the X server goes away) and
# `xprop -id WID ...` (prints the window's recorded text, or BadWindow for an unknown one).
FAKE = r"""
import json, os, sys, time
d = os.environ["FAKE_XPROP"]
argv = sys.argv[1:]
def path(name):
    return os.path.join(d, name)
def read(name, default=b""):
    try:
        with open(path(name), "rb") as f:
            return f.read()
    except FileNotFoundError:
        return default
with open(path("calls.jsonl"), "a") as f:
    f.write(json.dumps({"argv": argv, "pid": os.getpid(), "lc_all": os.environ.get("LC_ALL")}) + "\n")
display = argv[argv.index("-display") + 1] if "-display" in argv else os.environ.get("DISPLAY", "")
if "-spy" in argv:
    if os.path.exists(path("server-down")):
        sys.stderr.write(f"xprop:  unable to open display '{display}'\n")
        sys.exit(1)
    generation = read("generation")
    pos = os.path.getsize(path("spy")) if os.path.exists(path("spy")) else 0
    sys.stdout.buffer.write(read("current"))
    sys.stdout.flush()
    while True:
        time.sleep(0.005)
        if read("generation") != generation:
            sys.stderr.write(f"X connection to {display} broken (explicit kill or server shutdown).\r\n")
            sys.exit(1)
        chunk = b""
        if os.path.exists(path("spy")):
            with open(path("spy"), "rb") as f:
                f.seek(pos)
                chunk = f.read()
        if chunk:
            pos += len(chunk)
            sys.stdout.buffer.write(chunk)
            sys.stdout.flush()
wid = argv[argv.index("-id") + 1]
window = json.loads(read("windows.json", b"{}")).get(wid)
if window is None:
    sys.stdout.write("_NET_WM_PID")
    sys.stderr.write("X Error of failed request:  BadWindow (invalid Window parameter)\n")
    sys.exit(1)
time.sleep(window.get("sleep", 0))
sys.stdout.write(window["text"])
"""


def test_the_stand_in_says_what_real_xprop_says():
    # Recorded from real xprop on display :72; the stand-in prints the same for its display.
    recorded = {
        "spy-server-gone.stderr": b"X connection to :72 broken (explicit kill or server shutdown).\r\n",
        "spy-no-display.stderr": b"xprop:  unable to open display ':72'\n",
        "spy-no-display.stdout": b"",
        "window-gone.stdout": b"_NET_WM_PID",
    }
    for name, data in recorded.items():
        assert (FIXTURES / name).read_bytes() == data
    assert (
        (FIXTURES / "window-gone.stderr")
        .read_bytes()
        .startswith(b"X Error of failed request:  BadWindow (invalid Window parameter)\n")
    )
    for said in (
        r"X connection to {display} broken (explicit kill or server shutdown).\r\n",
        "xprop:  unable to open display '{display}'",
        'sys.stdout.write("_NET_WM_PID")',
        "X Error of failed request:  BadWindow (invalid Window parameter)",
    ):
        assert said in FAKE


def spy_line(wid: int) -> str:
    return f"_NET_ACTIVE_WINDOW(WINDOW): window id # 0x{wid:x}\n"


@dataclass
class FakeX:
    dir: Path

    def __post_init__(self) -> None:
        self._windows: dict[str, dict] = {}
        self.generation = 0

    def window(self, wid: int, text: str, *, sleep: float = 0.0) -> None:
        self._windows[f"0x{wid:x}"] = {"text": text, "sleep": sleep}
        self._write("windows.json", json.dumps(self._windows))

    def close(self, wid: int) -> None:
        """The window is destroyed: querying it now gives BadWindow."""
        self._windows.pop(f"0x{wid:x}", None)
        self._write("windows.json", json.dumps(self._windows))

    def focus(self, *wids: int) -> None:
        """The window manager sets _NET_ACTIVE_WINDOW to each of `wids` in turn, at once."""
        self._write("current", spy_line(wids[-1]))
        self.say("".join(spy_line(wid) for wid in wids))

    def say(self, raw: str) -> None:
        with (self.dir / "spy").open("a") as f:
            f.write(raw)

    def set_current(self, raw: str) -> None:
        """What a freshly started spy prints first, without telling running ones."""
        self._write("current", raw)

    def kill_spies(self) -> None:
        """Every running `xprop -spy` loses its X connection and exits 1."""
        self.generation += 1
        self._write("generation", str(self.generation))

    def server_down(self, down: bool = True) -> None:
        if down:
            (self.dir / "server-down").touch()
        else:
            (self.dir / "server-down").unlink(missing_ok=True)

    def calls(self) -> list[dict]:
        path = self.dir / "calls.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def spies(self) -> list[dict]:
        return [call for call in self.calls() if "-spy" in call["argv"]]

    def queries(self) -> list[str]:
        return [c["argv"][c["argv"].index("-id") + 1] for c in self.calls() if "-id" in c["argv"]]

    def _write(self, name: str, text: str) -> None:
        tmp = self.dir / f".{name}.tmp"
        tmp.write_text(text)
        tmp.replace(self.dir / name)


@pytest.fixture
def fake_x(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeX]:
    directory = Path(tempfile.mkdtemp(prefix="wx-"))
    bindir = directory / "bin"
    bindir.mkdir()
    script = bindir / "xprop"
    script.write_text(f"#!{sys.executable} -I\n{FAKE}")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ.get('PATH', '')}")
    monkeypatch.setenv("FAKE_XPROP", str(directory))
    monkeypatch.setenv("LC_ALL", "en_US.UTF-8")  # the adapter must override it
    fake = FakeX(directory)
    fake.window(ALPHA, window_text(pid=1001, title="Alpha"))
    fake.window(BETA, window_text(pid=1002, title="Beta"))
    fake.window(GAMMA, window_text(pid=1003, title="Gamma"))
    fake.set_current(spy_line(ALPHA))
    yield fake
    fake.kill_spies()  # nothing of ours outlives the test, whatever the adapter did
    deadline = time.monotonic() + 3
    while any(alive(c["pid"]) for c in fake.spies()) and time.monotonic() < deadline:
        time.sleep(0.02)
    shutil.rmtree(directory, ignore_errors=True)


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # a zombie is gone for our purposes
    with contextlib.suppress(OSError):
        if Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z":
            return False
    return True


DEBOUNCE = 0.1  # the real 1.5 s is covered by test_default_debounce and the clock test
WAIT = 5.0  # generous upper bound for anything to arrive (each xprop call is a new process)


class Clock:
    def __init__(self, start: float = 1_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


async def _no_sleep(seconds: float) -> None:
    await asyncio.sleep(0)


def _adapter(**kwargs) -> X11Adapter:
    kwargs.setdefault("debounce", DEBOUNCE)
    kwargs.setdefault("sleep", _no_sleep)
    kwargs.setdefault("hostname", HOST)
    return X11Adapter(":71", **kwargs)


class Events:
    """Consumes an adapter's events() in a background task, so a test can wait for the next
    event, or check none arrives, without cancelling the generator mid-await."""

    def __init__(self, adapter: FocusAdapter) -> None:
        self.queue: asyncio.Queue[FocusEvent | None] = asyncio.Queue()
        self.task = asyncio.ensure_future(self._run(adapter))

    async def _run(self, adapter: FocusAdapter) -> None:
        async for event in adapter.events():
            await self.queue.put(event)
        await self.queue.put(None)  # the iteration ended

    async def next(self) -> FocusEvent:
        event = await asyncio.wait_for(self.queue.get(), WAIT)
        assert event is not None, "events() ended"
        return event

    async def nothing_more(self, wait: float = DEBOUNCE * 6) -> None:
        await asyncio.sleep(wait)
        assert self.queue.empty(), self.queue.get_nowait()

    async def aclose(self) -> None:
        self.task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self.task


async def _until(condition, wait: float = WAIT) -> None:
    deadline = time.monotonic() + wait
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.01)


async def test_first_event_is_the_window_focused_at_start(fake_x):
    events = Events(_adapter(clock=Clock()))
    assert await events.next() == FocusEvent(pid=1001, title="Alpha", ts=1_000.0)
    await events.aclose()


async def test_xprop_is_asked_on_the_detected_display_in_the_c_locale(fake_x):
    events = Events(_adapter())
    await events.next()
    await events.aclose()
    spy, query = fake_x.calls()[:2]
    assert spy["argv"] == ["-display", ":71", "-root", "-spy", "_NET_ACTIVE_WINDOW"]
    assert query["argv"] == [
        "-display",
        ":71",
        "-id",
        "0x400012",
        "_NET_WM_PID",
        "_NET_WM_NAME",
        "WM_NAME",
        "WM_CLIENT_MACHINE",
    ]
    assert {call["lc_all"] for call in (spy, query)} == {"C"}  # escapes we can decode


async def test_a_settled_switch_gives_one_event(fake_x):
    events = Events(_adapter())
    await events.next()
    fake_x.focus(BETA)
    assert await events.next() == FocusEvent(
        pid=1002, title="Beta", ts=pytest.approx(time.time(), abs=60)
    )
    await events.nothing_more()
    await events.aclose()


async def test_a_burst_of_switches_gives_one_event_for_where_focus_settled(fake_x):
    events = Events(_adapter())
    await events.next()
    fake_x.focus(BETA, 0, GAMMA, 0, BETA, 0, GAMMA)
    event = await events.next()
    assert (event.pid, event.title) == (1003, "Gamma")
    await events.nothing_more()
    assert fake_x.queries() == ["0x400012", "0x800012"]  # xprop -id ran once for the burst
    await events.aclose()


async def test_openboxs_empty_moment_between_two_windows_is_not_an_event(fake_x):
    # openbox sets _NET_ACTIVE_WINDOW to 0x0 then to the new window (spy-openbox.txt).
    events = Events(_adapter())
    await events.next()
    fake_x.focus(0, BETA)
    assert (await events.next()).pid == 1002
    await events.nothing_more()
    await events.aclose()


async def test_switching_away_and_back_within_the_debounce_gives_nothing(fake_x):
    events = Events(_adapter())
    await events.next()
    fake_x.focus(BETA, 0, ALPHA)
    await events.nothing_more()
    assert fake_x.queries() == ["0x400012"]  # the settled window is the one reported: no query
    await events.aclose()


async def test_the_same_window_announced_again_gives_nothing(fake_x):
    events = Events(_adapter())
    await events.next()
    fake_x.focus(ALPHA)  # some window managers re-set the property with the same value
    await events.nothing_more()
    await events.aclose()


async def test_refocusing_a_window_after_another_is_a_new_event(fake_x):
    events = Events(_adapter())
    await events.next()
    fake_x.focus(BETA)
    assert (await events.next()).pid == 1002
    fake_x.focus(ALPHA)
    assert (await events.next()).pid == 1001
    await events.aclose()


async def test_debounce_uses_the_injected_monotonic_clock(fake_x):
    """With a frozen monotonic clock nothing ever settles; once it moves past 1.5 s it does."""
    mono = Clock(0.0)
    adapter = X11Adapter(":71", monotonic=mono, sleep=_no_sleep, hostname=HOST)
    assert adapter.debounce == x11.DEBOUNCE_S == 1.5
    events = Events(adapter)
    await events.next()
    fake_x.focus(BETA)
    await events.nothing_more(0.3)  # 0 of 1.5 s elapsed on the injected clock
    mono.now = 1.4
    fake_x.say("junk that wakes the loop\n")
    await events.nothing_more(0.3)
    mono.now = 1.6
    fake_x.say("more junk\n")
    assert (await events.next()).pid == 1002
    await events.aclose()


async def test_focus_on_no_window_gives_a_pidless_event(fake_x):
    events = Events(_adapter())
    await events.next()
    fake_x.focus(0)
    assert (await events.next()) == FocusEvent(
        pid=None, title=None, ts=pytest.approx(time.time(), abs=60)
    )
    await events.aclose()


async def test_no_active_window_at_start(fake_x):
    fake_x.set_current(fixture("spy-openbox-no-windows.txt"))
    events = Events(_adapter())
    event = await events.next()
    assert (event.pid, event.title) == (None, None)
    assert fake_x.queries() == []
    await events.aclose()


async def test_no_window_manager_yet_is_looked_for_again(fake_x, caplog):
    """Real xprop started before any window manager made _NET_ACTIVE_WINDOW never reports
    it appearing (seen live on Xvfb), so the adapter restarts xprop until one has."""
    sleeps: list[float] = []

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 2:
            fake_x.set_current(spy_line(BETA))  # a window manager started meanwhile
        await asyncio.sleep(0)

    fake_x.set_current(fixture("spy-no-window-manager.txt"))
    events = Events(_adapter(sleep=record_sleep))
    assert (await events.next()).pid == 1002
    assert len(fake_x.spies()) == 3
    assert sleeps == [0.5, 1.0]
    assert "no window manager" in caplog.text
    await events.aclose()


async def test_no_window_manager_ever_gives_up(fake_x):
    fake_x.set_current(fixture("spy-no-window-manager.txt"))
    adapter = _adapter(max_retries=2)
    assert [event async for event in adapter.events()] == []
    assert len(fake_x.spies()) == 3


async def test_a_window_without_a_pid_gives_its_title_and_no_pid(fake_x):
    fake_x.window(BETA, fixture("window-no-pid.txt"))
    events = Events(_adapter())
    await events.next()
    fake_x.focus(BETA)
    event = await events.next()
    assert (event.pid, event.title) == (None, "Delta")
    await events.aclose()


async def test_a_remote_clients_pid_is_dropped(fake_x, caplog):
    caplog.set_level(logging.INFO, logger="warden.adapters.x11")
    fake_x.window(BETA, window_text("window-remote.txt", pid=1002))
    events = Events(_adapter())
    await events.next()
    fake_x.focus(BETA)
    event = await events.next()
    assert (event.pid, event.title) == (None, "Delta")  # pid 1002 is on another machine
    assert "another machine" in caplog.text
    assert "elsewhere" not in caplog.text  # the client's own words stay out of the log
    await events.aclose()


async def test_the_real_hostname_is_the_default(fake_x):
    import socket

    fake_x.window(BETA, window_text(pid=1002).replace(f'"{HOST}"', f'"{socket.gethostname()}"'))
    events = Events(X11Adapter(":71", debounce=DEBOUNCE, sleep=_no_sleep))
    await events.next()
    fake_x.focus(BETA)
    assert (await events.next()).pid == 1002
    await events.aclose()


async def test_an_undecodable_title_is_replaced_not_raised(fake_x):
    fake_x.window(BETA, window_text("window-bad-utf8.txt", pid=1002))
    events = Events(_adapter())
    await events.next()
    fake_x.focus(BETA)
    event = await events.next()
    assert (event.pid, event.title) == (1002, "bad �� utf8 �")
    await events.aclose()


async def test_a_window_gone_before_it_could_be_read_is_skipped(fake_x, caplog):
    events = Events(_adapter())
    await events.next()
    fake_x.close(BETA)
    fake_x.focus(BETA)
    await events.nothing_more()
    assert "BadWindow" in caplog.text
    fake_x.focus(GAMMA)  # it recovers on the next switch
    assert (await events.next()).pid == 1003
    await events.aclose()


async def test_a_hung_query_is_killed_and_skipped(fake_x, caplog):
    fake_x.window(BETA, window_text(pid=1002), sleep=30)
    events = Events(_adapter(query_timeout=0.3))
    await events.next()
    fake_x.focus(BETA)
    await events.nothing_more(1.0)
    assert "timed out" in caplog.text
    fake_x.focus(GAMMA)
    assert (await events.next()).pid == 1003
    await events.aclose()


async def test_xprop_dying_is_restarted_and_reports_where_focus_moved(fake_x, caplog):
    sleeps: list[float] = []

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        await asyncio.sleep(0)

    events = Events(_adapter(sleep=record_sleep))
    await events.next()
    fake_x.set_current(spy_line(GAMMA))  # focus moved while nobody was listening
    fake_x.kill_spies()
    assert (await events.next()).pid == 1003  # re-read on restart
    assert len(fake_x.spies()) == 2
    assert sleeps == [x11.RECONNECT_MIN_S]  # it backed off before restarting
    assert "X connection to :71 broken" in caplog.text  # xprop's own reason, in the log
    fake_x.focus(BETA)
    assert (await events.next()).pid == 1002
    await events.aclose()


async def test_a_restart_does_not_repeat_an_unchanged_focus(fake_x):
    events = Events(_adapter())
    await events.next()
    fake_x.kill_spies()
    await _until(lambda: len(fake_x.spies()) == 2)
    await events.nothing_more()
    await events.aclose()


async def test_gives_up_quietly_when_the_x_server_is_gone(fake_x, caplog):
    sleeps: list[float] = []

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    events = Events(_adapter(sleep=record_sleep, max_retries=3))
    await events.next()
    fake_x.server_down()
    fake_x.kill_spies()
    assert await asyncio.wait_for(events.queue.get(), WAIT) is None  # ended, didn't raise
    assert len(fake_x.spies()) == 1 + 3  # the first, then 3 failed restarts
    assert len(sleeps) == 3  # one before each restart
    assert sleeps == sorted(sleeps)  # backoff grows
    assert "unable to open display" in caplog.text
    assert "giving up" in caplog.text


async def test_each_outage_gets_the_full_retries(fake_x):
    """max_retries=2 and two outages of two failed restarts each: still running, since a
    restart that works resets the count."""
    sleeps: list[float] = []

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) in (2, 4):  # the X server is back after two failed restarts
            fake_x.server_down(False)
        await asyncio.sleep(0)

    events = Events(_adapter(sleep=record_sleep, max_retries=2))
    await events.next()
    for wid, pid in ((BETA, 1002), (GAMMA, 1003)):
        fake_x.server_down()
        fake_x.set_current(spy_line(wid))
        fake_x.kill_spies()
        assert (await events.next()).pid == pid
    assert len(fake_x.spies()) == 1 + 2 + 2
    assert sleeps == [0.5, 1.0, 0.5, 1.0]
    await events.aclose()


async def test_no_x_server_from_the_start_ends_without_raising(fake_x):
    fake_x.server_down()
    adapter = _adapter(max_retries=2)
    assert [event async for event in adapter.events()] == []
    assert len(fake_x.spies()) == 3


async def test_xprop_missing_ends_without_raising(fake_x, monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))  # no xprop anywhere
    adapter = _adapter(max_retries=2)
    assert [event async for event in adapter.events()] == []


async def test_lines_split_across_writes_are_joined(fake_x):
    events = Events(_adapter())
    await events.next()
    line = spy_line(BETA)
    fake_x.say(line[:20])
    await asyncio.sleep(0.05)
    fake_x.say(line[20:])
    assert (await events.next()).pid == 1002
    await events.aclose()


async def test_an_overlong_line_is_skipped(fake_x):
    events = Events(_adapter())
    await events.next()
    fake_x.say("x" * (x11.LINE_LIMIT + 10) + "\n")
    fake_x.focus(BETA)
    assert (await events.next()).pid == 1002
    await events.aclose()


async def test_stopping_the_consumer_kills_xprop(fake_x):
    events = Events(_adapter())
    await events.next()
    (spy,) = fake_x.spies()
    assert alive(spy["pid"])
    await events.aclose()
    await _until(lambda: not alive(spy["pid"]))


async def test_closing_the_generator_kills_xprop(fake_x):
    agen = _adapter().events()
    assert (await anext(agen)).pid == 1001
    (spy,) = fake_x.spies()
    await agen.aclose()
    await _until(lambda: not alive(spy["pid"]))


async def test_backoff_is_capped():
    adapter = _adapter()
    delays = [adapter.backoff(n) for n in range(1, 20)]
    assert delays[0] == x11.RECONNECT_MIN_S
    assert max(delays) == x11.RECONNECT_MAX_S
    assert delays == sorted(delays)


async def test_xprop_window_reports_failures(fake_x):
    with pytest.raises(X11Error, match="BadWindow"):
        await x11.xprop_window(":71", 0x7FFFFF0)
    assert "_NET_WM_PID(CARDINAL) = 1001" in await x11.xprop_window(":71", ALPHA)


# --- python -m warden.adapters.x11 ---------------------------------------------------------


def test_main_exits_nonzero_off_x11(monkeypatch, capsys):
    monkeypatch.setattr(x11, "detect", lambda env=None, **kw: None)
    assert x11.main([]) == 1
    assert "X11" in capsys.readouterr().err


def test_main_prints_events(monkeypatch, capsys):
    class Stub(FocusAdapter):
        name = "x11"
        display = ":71"

        async def events(self):
            yield FocusEvent(pid=None, title=None, ts=0.0)
            yield FocusEvent(pid=1, title="one", ts=1.0)

    monkeypatch.setattr(x11, "detect", lambda env=None, **kw: Stub())
    handlers: dict = {}
    monkeypatch.setattr(x11.signal, "signal", lambda sig, handler: handlers.update({sig: handler}))
    assert x11.main([]) == 0
    assert handlers[x11.signal.SIGTERM] is x11.signal.default_int_handler
    captured = capsys.readouterr()
    out = captured.out.splitlines()
    assert len(out) == 2 and "'one'" in out[1]
    assert ":71" in captured.err


def test_the_pure_helpers_are_hyprlands():
    # One title cleaner and one debouncer for every adapter.
    assert x11.clean_title is hyprland.clean_title
    assert x11.Debouncer is hyprland.Debouncer
