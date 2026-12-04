"""X11 focus adapter (Chunk 17): any EWMH window manager, i3 included.

Which window is in front comes from EWMH: the window manager keeps the focused window's id
in ``_NET_ACTIVE_WINDOW`` on the root window. ``xprop -root -spy _NET_ACTIVE_WINDOW`` prints
it once at start and then one line per change; each switch is debounced like Hyprland's:
once no change has arrived for 1.5 s, ``xprop -id <window>`` reads the settled window's
``_NET_WM_PID``, ``_NET_WM_NAME`` (falling back to ``WM_NAME``) and ``WM_CLIENT_MACHINE``,
and one FocusEvent is yielded if that window differs from the last one reported. The first
event, for the window focused at start, comes at once. xprop runs as a subprocess, as
hyprctl does for the Hyprland adapter: no Python X library is needed, only ``xprop``
(``xorg-xprop`` on Arch, ``x11-utils`` on Debian and Ubuntu). It runs in the C locale, so
every non-ASCII byte of a title arrives as an octal escape and is decoded here by the
property's type (UTF8_STRING as UTF-8, STRING and COMPOUND_TEXT as Latin-1); bytes that
aren't valid UTF-8 become U+FFFD rather than an error.

What ``FocusEvent.pid`` is None for:

- *no window* (``_NET_ACTIVE_WINDOW`` is ``0x0``, or not set): focus is on the desktop or an
  empty workspace; the title is None too.
- *a window without _NET_WM_PID*: EWMH makes the pid optional, and some old or minimal X
  clients don't set it. The title is still reported, but Warden can't tell which app owns
  the window, so it marks no app focused (as for no window) and judges no app by that title.
- *a window from another machine* (``ssh -X``, a container with its own hostname): its
  ``WM_CLIENT_MACHINE`` isn't this host, so its ``_NET_WM_PID`` is a pid over there, not a
  local one, and is dropped. A window that sets a pid but no ``WM_CLIENT_MACHINE`` (EWMH
  says it must) is taken at its word; the pid only marks an app focused if it is one of the
  user's own processes.

i3 sets ``_NET_ACTIVE_WINDOW`` (None on an empty workspace) and its own IPC carries no pids,
so this is also the i3 adapter. ``detect()`` answers only on a real X11 session, never on a
Wayland one whose ``DISPLAY`` points at XWayland.

Fail open: a window that can't be read (closed meanwhile, xprop failing or hanging) is
logged and skipped. If ``xprop -spy`` exits (the X server went away), or starts before any
window manager has made ``_NET_ACTIVE_WINDOW`` (which it would never see appear), it is
restarted with backoff, and after ``MAX_RETRIES`` failed starts in a row the iteration ends
quietly; ``events()`` never raises. Ending the iteration, or cancelling it, kills xprop.

Run ``python -m warden.adapters.x11`` to print focus events live.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import re
import shutil
import signal
import socket
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass

from warden.adapters.base import FocusAdapter, FocusEvent
from warden.adapters.hyprland import Debouncer, _print_events, clean_title

log = logging.getLogger(__name__)

DEBOUNCE_S = 1.5
QUERY_TIMEOUT_S = 2.0
RECONNECT_MIN_S = 0.5
RECONNECT_MAX_S = 30.0
MAX_RETRIES = 8  # consecutive failed xprop starts (~2.5 min of backoff) before giving up
LINE_LIMIT = 4096  # a spy line longer than this is dropped (a real one is ~50 bytes)
STDERR_LIMIT = 4096  # bytes of xprop's stderr read for the log
STOP_TIMEOUT_S = 2.0
PID_MAX = 1 << 22  # the kernel's PID_MAX_LIMIT

WINDOW_PROPS = ("_NET_WM_PID", "_NET_WM_NAME", "WM_NAME", "WM_CLIENT_MACHINE")
# Desktops whose DISPLAY is XWayland's even when WAYLAND_DISPLAY didn't reach this process.
_WAYLAND_MARKERS = ("HYPRLAND_INSTANCE_SIGNATURE", "SWAYSOCK")

# parse_active_line() for "no such atom on any window.": no EWMH window manager has run on
# this X server yet. xprop resolved the name to no atom, so it never reports the property
# appearing (seen live on Xvfb), and has to be started again once one has.
NO_ATOM = -1

_ACTIVE = re.compile(r"_NET_ACTIVE_WINDOW\(WINDOW\): window id # (0x[0-9a-fA-F]+)(?:,.*)?")
_NOT_SET = re.compile(r"_NET_ACTIVE_WINDOW:\s+not found\.")
_NO_ATOM = re.compile(r"_NET_ACTIVE_WINDOW:\s+no such atom on any window\.")
_PROP = re.compile(r"(?P<name>\w+)\((?P<type>[^()]*)\)\s=\s?(?P<value>.*)")
_NOT_FOUND = re.compile(r"(?P<name>\w+):\s+not found\.")
_NOTE = re.compile(r"<[^>]*>\s*")  # "<Invalid UTF-8 string: Forbidden value> " before a value
_OCTAL = frozenset("01234567")
_ESCAPES = {"n": b"\n", "t": b"\t"}


class X11Error(Exception):
    """xprop failed or printed something we can't read."""


@dataclass(frozen=True, slots=True)
class XWindow:
    """What ``xprop -id`` told about a window. ``title`` is already cleaned (``clean_title``);
    ``machine`` is the client's ``WM_CLIENT_MACHINE``, untrusted, None when unset."""

    pid: int | None
    title: str | None
    machine: str | None


# --- pure helpers -------------------------------------------------------------------------------


def parse_active_line(line: str) -> int | None:
    """The window id in an ``xprop -spy _NET_ACTIVE_WINDOW`` line: 0 for no window ("not
    found."), ``NO_ATOM`` when no window manager has made the atom yet, None for any other
    line."""
    line = line.strip()
    if match := _ACTIVE.fullmatch(line):
        return int(match[1], 16)
    if _NOT_SET.fullmatch(line):
        return 0
    if _NO_ATOM.fullmatch(line):
        return NO_ATOM
    return None


def decode_string(value: str, kind: str) -> str | None:
    """The first string in an xprop string value (``"a\\"b", "c"`` gives ``a"b``), with
    xprop's escapes undone: ``\\"``, ``\\\\``, ``\\n``, ``\\t`` and octal ``\\ooo`` bytes.
    UTF8_STRING is decoded as UTF-8, other types (STRING, COMPOUND_TEXT in the C locale) as
    Latin-1, and undecodable bytes become U+FFFD. None if there is no quoted string."""
    value = _NOTE.sub("", value.strip(), count=1)
    if not value.startswith('"'):
        return None
    raw = bytearray()
    i = 1
    while i < len(value):
        char = value[i]
        if char == '"':
            break
        if char == "\\" and i + 1 < len(value):
            following = value[i + 1]
            if following in _OCTAL:
                end = i + 1
                while end < len(value) and end < i + 4 and value[end] in _OCTAL:
                    end += 1
                raw.append(int(value[i + 1 : end], 8) & 0xFF)
                i = end
                continue
            raw += _ESCAPES.get(following, following.encode())
            i += 2
            continue
        raw += char.encode()
        i += 1
    # Text that is already non-ASCII came from a non-C locale, which xprop converted to.
    encoding = "utf-8" if kind == "UTF8_STRING" or not value.isascii() else "latin-1"
    return raw.decode(encoding, errors="replace")


def _parse_pid(value: str) -> int | None:
    first = value.split(",", 1)[0].strip()
    if not (first.isascii() and first.isdigit()):
        return None
    pid = int(first)
    return pid if 0 < pid <= PID_MAX else None


def parse_window(text: str) -> XWindow:
    """Read ``xprop -id W _NET_WM_PID _NET_WM_NAME WM_NAME WM_CLIENT_MACHINE``. A missing or
    unusable pid is None; the title is ``_NET_WM_NAME`` unless that is unset or blank, then
    ``WM_NAME``. Raises X11Error when none of the properties is in the output at all."""
    values: dict[str, tuple[str, str]] = {}
    seen: set[str] = set()
    for line in text.splitlines():
        if match := _PROP.fullmatch(line):
            name = match["name"]
            if name in WINDOW_PROPS and name not in seen:
                values[name] = (match["type"], match["value"])
                seen.add(name)
        elif (match := _NOT_FOUND.fullmatch(line)) and match["name"] in WINDOW_PROPS:
            seen.add(match["name"])
    if not seen:
        raise X11Error("xprop printed none of the window's properties")
    pid = _parse_pid(values["_NET_WM_PID"][1]) if "_NET_WM_PID" in values else None
    title = None
    for name in ("_NET_WM_NAME", "WM_NAME"):
        if name in values:
            kind, value = values[name]
            title = clean_title(decode_string(value, kind))
            if title is not None:
                break
    machine = None
    if "WM_CLIENT_MACHINE" in values:
        kind, value = values["WM_CLIENT_MACHINE"]
        machine = decode_string(value, kind)
    return XWindow(pid=pid, title=title, machine=machine)


def _host_name(name: str) -> str:
    return name.strip().rstrip(".").casefold()


def is_local_machine(machine: str | None, host: str) -> bool:
    """Whether a window's ``WM_CLIENT_MACHINE`` names this host (``host``). Unset or blank
    counts as local. Names compare case-insensitively, and a short name matches its own
    fully qualified form ("box" and "box.example.com"), but not another domain's."""
    if machine is None or not machine.strip():
        return True
    theirs, ours = _host_name(machine), _host_name(host)
    if theirs == ours:
        return True
    if "." in theirs and "." not in ours:
        return theirs.split(".", 1)[0] == ours
    if "." in ours and "." not in theirs:
        return ours.split(".", 1)[0] == theirs
    return False


def _first_line(data: bytes) -> str:
    """xprop's first non-blank stderr line, made safe for a log line."""
    for line in data.decode("utf-8", errors="replace").splitlines():
        if line.strip():
            return clean_title(line.strip()) or ""
    return ""


# --- I/O ------------------------------------------------------------------------------------------


def _xprop_env() -> dict[str, str]:
    # The C locale makes xprop escape every non-ASCII byte, whatever the user's locale.
    return {**os.environ, "LC_ALL": "C"}


async def start_spy(display: str, *, command: str = "xprop") -> asyncio.subprocess.Process:
    """Start ``xprop -root -spy _NET_ACTIVE_WINDOW`` on ``display``. Raises X11Error."""
    try:
        return await asyncio.create_subprocess_exec(
            command,
            "-display",
            display,
            "-root",
            "-spy",
            "_NET_ACTIVE_WINDOW",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=_xprop_env(),
            limit=LINE_LIMIT,
        )
    except OSError as exc:
        raise X11Error(f"can't run xprop: {exc}") from None


async def xprop_window(
    display: str, wid: int, *, command: str = "xprop", timeout: float = QUERY_TIMEOUT_S
) -> str:
    """What ``xprop -id <wid> _NET_WM_PID _NET_WM_NAME WM_NAME WM_CLIENT_MACHINE`` prints.
    Raises X11Error when it can't run, fails (a closed window: BadWindow) or hangs."""
    try:
        proc = await asyncio.create_subprocess_exec(
            command,
            "-display",
            display,
            "-id",
            f"0x{wid:x}",
            *WINDOW_PROPS,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=_xprop_env(),
        )
    except OSError as exc:
        raise X11Error(f"can't run xprop: {exc}") from None
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise X11Error(f"xprop -id timed out after {timeout} s") from None
    except BaseException:  # cancelled: don't leave it behind
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        raise
    if proc.returncode != 0:
        raise X11Error(f"xprop -id exited {proc.returncode}: {_first_line(err)}")
    return out.decode("utf-8", errors="replace")


async def _stop(proc: asyncio.subprocess.Process) -> str:
    """Kill xprop if it still runs, reap it, and say how it ended ("exit 1: <stderr>")."""
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(proc.wait(), STOP_TIMEOUT_S)
    err = b""
    if proc.stderr is not None:
        with contextlib.suppress(Exception):
            err = await asyncio.wait_for(proc.stderr.read(STDERR_LIMIT), STOP_TIMEOUT_S)
    reason = _first_line(err)
    return f"exit {proc.returncode}: {reason}" if reason else f"exit {proc.returncode}"


_UNSET = object()


class X11Adapter(FocusAdapter):
    """Focus events from an X11 window manager that sets ``_NET_ACTIVE_WINDOW``. Every
    collaborator is injectable for tests; ``command`` is the xprop to run."""

    name = "x11"

    def __init__(
        self,
        display: str,
        *,
        command: str = "xprop",
        debounce: float = DEBOUNCE_S,
        query_timeout: float = QUERY_TIMEOUT_S,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        max_retries: int | None = MAX_RETRIES,
        hostname: str | None = None,
    ) -> None:
        self.display = display
        self.command = command
        self.debounce = debounce
        self.query_timeout = query_timeout
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep
        self._max_retries = max_retries
        self._hostname = socket.gethostname() if hostname is None else hostname
        self._last: object = _UNSET  # window id last reported (0 = no window)

    @staticmethod
    def backoff(failures: int) -> float:
        """Seconds to wait after the n-th consecutive failure (n >= 1)."""
        return min(RECONNECT_MAX_S, RECONNECT_MIN_S * 2 ** (failures - 1))

    async def _settled(self, wid: int) -> FocusEvent | None:
        """An event for window ``wid`` if it isn't the one last reported. Never raises."""
        if wid == self._last:
            return None
        if wid == 0:
            self._last = 0
            return FocusEvent(pid=None, title=None, ts=self._clock())
        try:
            text = await xprop_window(
                self.display, wid, command=self.command, timeout=self.query_timeout
            )
            window = parse_window(text)
        except X11Error as exc:
            log.warning("can't read window 0x%x, skipping this switch: %s", wid, exc)
            return None
        except Exception:
            log.exception("reading window 0x%x crashed, skipping this switch", wid)
            return None
        self._last = wid
        pid = window.pid
        if pid is not None and not is_local_machine(window.machine, self._hostname):
            log.info("window 0x%x is a client on another machine; its pid isn't local", wid)
            pid = None
        return FocusEvent(pid=pid, title=window.title, ts=self._clock())

    async def events(self) -> AsyncIterator[FocusEvent]:
        failures = 0
        while True:
            if failures:
                if self._max_retries is not None and failures > self._max_retries:
                    log.error(
                        "xprop can't watch X display %s after %d retries; giving up on focus "
                        "events",
                        self.display,
                        failures - 1,
                    )
                    return
                await self._sleep(self.backoff(failures))
            try:
                proc = await start_spy(self.display, command=self.command)
            except X11Error as exc:
                failures += 1
                log.warning("%s", exc)
                continue
            watching = False
            problem = ""
            try:
                async with contextlib.aclosing(self._listen(proc)) as items:
                    async for item in items:
                        if item is None:  # xprop is up and printed where focus is
                            watching, failures = True, 0
                            continue
                        yield item
            except X11Error as exc:
                problem = str(exc)
            except Exception:
                log.exception("x11 focus adapter error; restarting xprop")
            finally:
                reason = await _stop(proc)
            if watching:
                log.warning(
                    "xprop stopped watching X display %s (%s); restarting it", self.display, reason
                )
                failures = 1  # back off before restarting
            else:
                failures += 1
                log.warning("xprop can't watch X display %s (%s)", self.display, problem or reason)

    async def _listen(self, proc: asyncio.subprocess.Process) -> AsyncIterator[FocusEvent | None]:
        """Yield None once xprop prints its first line, then settled focus changes, until
        xprop's output ends. Raises X11Error if no window manager has made the atom yet."""
        assert proc.stdout is not None
        debounce = Debouncer(self.debounce)
        pending: int | None = None
        while True:
            if pending is not None and debounce.due(self._monotonic()):
                debounce.clear()
                event = await self._settled(pending)
                if event is not None:
                    yield event
            try:
                raw = await asyncio.wait_for(
                    proc.stdout.readline(), debounce.remaining(self._monotonic())
                )
            except TimeoutError:
                continue
            except ValueError:  # a line over LINE_LIMIT; asyncio has already dropped it
                log.debug("dropped an overlong xprop line")
                continue
            if not raw:
                return
            wid = parse_active_line(raw.decode("utf-8", errors="replace"))
            if wid is None:
                log.debug("ignored a line from xprop -spy")
                continue
            if pending is None:  # the first line: where focus is now, reported at once
                if wid == NO_ATOM:
                    raise X11Error("no window manager sets _NET_ACTIVE_WINDOW on it yet")
                pending = wid
                yield None
                event = await self._settled(wid)
                if event is not None:
                    yield event
                continue
            pending = max(wid, 0)
            debounce.poke(self._monotonic())


# --- detection --------------------------------------------------------------------------------


def detect(
    env: Mapping[str, str] | None = None,
    *,
    which: Callable[[str], str | None] = shutil.which,
) -> X11Adapter | None:
    """An X11Adapter if this is a real X11 session with ``xprop`` on PATH, else None.

    X11 means ``DISPLAY`` is set and either ``XDG_SESSION_TYPE`` is ``x11``, or there's no
    ``WAYLAND_DISPLAY`` (a ``startx`` session's type is ``tty``; a systemd user service
    often has no session type at all). A Wayland session sets ``DISPLAY`` for XWayland, so
    ``XDG_SESSION_TYPE=wayland``, or a Hyprland or Sway socket, rules X11 out.
    """
    env = os.environ if env is None else env
    display = env.get("DISPLAY", "")
    if not display:
        return None
    if any(env.get(marker) for marker in _WAYLAND_MARKERS):
        return None
    session = env.get("XDG_SESSION_TYPE", "")
    if session == "wayland" or (session != "x11" and env.get("WAYLAND_DISPLAY")):
        return None
    if which("xprop") is None:
        log.info(
            "X11 session detected but xprop is not on PATH (package xorg-xprop or x11-utils); "
            "no focus adapter"
        )
        return None
    return X11Adapter(display)


# --- python -m warden.adapters.x11 --------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m warden.adapters.x11",
        description="Print X11 focus events live (_NET_ACTIVE_WINDOW through xprop), one per "
        "settled window switch.",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="log adapter details")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    adapter = detect()
    if adapter is None:
        print(
            "No X11 session found (DISPLAY unset, a Wayland session, or xprop not on PATH).",
            file=sys.stderr,
        )
        return 1
    print(
        f"Listening for focus changes ({adapter.name} on {adapter.display}); Ctrl-C to stop.",
        file=sys.stderr,
    )
    # `kill` stops it like Ctrl-C does, so the generator's cleanup runs and xprop goes too.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_print_events(adapter))
    return 0


if __name__ == "__main__":
    sys.exit(main())
