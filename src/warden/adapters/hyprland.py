"""Hyprland focus adapter (Chunk 9).

Listens on Hyprland's event socket (`$XDG_RUNTIME_DIR/hypr/$HYPRLAND_INSTANCE_SIGNATURE/
.socket2.sock`) for `activewindowv2>>ADDRESS`. Switches are debounced: once no switch has
arrived for 1.5 s, `hyprctl -j activewindow` gives the settled window's pid and title, and
one FocusEvent is yielded if that window differs from the last one reported.

Run `python -m warden.adapters.hyprland` to print focus events live.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import shutil
import stat
import sys
import time
import unicodedata
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from warden.adapters.base import FocusAdapter, FocusEvent

log = logging.getLogger(__name__)

DEBOUNCE_S = 1.5
HYPRCTL_TIMEOUT_S = 2.0
RECONNECT_MIN_S = 0.5
RECONNECT_MAX_S = 30.0
MAX_RETRIES = 8  # consecutive failed connects (~2.5 min of backoff) before giving up
LINE_LIMIT = 64 * 1024  # a socket2 line longer than this is dropped
MAX_TITLE = 512

_EVENT = "activewindowv2>>"


class HyprlandError(Exception):
    """hyprctl failed or printed something we can't read."""


@dataclass(frozen=True, slots=True)
class Window:
    address: str
    pid: int
    title: str | None


# --- pure helpers -------------------------------------------------------------------------------


def parse_event_line(line: str) -> str | None:
    """The window address of an `activewindowv2>>` line ("0x…", or "" for no window);
    None for any other event."""
    line = line.rstrip("\n")
    if not line.startswith(_EVENT):
        return None
    address = line[len(_EVENT) :].strip()
    return f"0x{address}" if address else ""


def clean_title(title: object) -> str | None:
    """A window title as plain data: control characters become U+FFFD (no terminal escapes
    or fake log lines), capped at MAX_TITLE characters; blank or non-text titles are None."""
    if not isinstance(title, str) or not title.strip():
        return None
    cleaned = "".join("�" if unicodedata.category(c) == "Cc" else c for c in title)
    return cleaned[:MAX_TITLE]


def parse_activewindow(text: str) -> Window | None:
    """Read `hyprctl -j activewindow` output. `{}` (nothing focused) gives None."""
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise HyprlandError(f"activewindow is not JSON: {exc}") from None
    if not isinstance(data, dict):
        raise HyprlandError("activewindow is not a JSON object")
    if not data:
        return None
    pid, address = data.get("pid"), data.get("address")
    if type(pid) is not int or pid <= 0:
        raise HyprlandError("activewindow has no usable pid")
    if not isinstance(address, str):
        raise HyprlandError("activewindow has no address")
    return Window(address=address, pid=pid, title=clean_title(data.get("title")))


class Debouncer:
    """Settles a burst: due once `delay` seconds pass with no new poke. Pure: pass `now` in."""

    def __init__(self, delay: float) -> None:
        self.delay = delay
        self._deadline: float | None = None

    def poke(self, now: float) -> None:
        self._deadline = now + self.delay

    def clear(self) -> None:
        self._deadline = None

    def remaining(self, now: float) -> float | None:
        """Seconds until due, or None if nothing is pending."""
        return None if self._deadline is None else max(0.0, self._deadline - now)

    def due(self, now: float) -> bool:
        return self._deadline is not None and now >= self._deadline


# --- I/O ------------------------------------------------------------------------------------------


async def hyprctl_activewindow(timeout: float = HYPRCTL_TIMEOUT_S) -> str:
    """Run `hyprctl -j activewindow` and return what it prints. Raises HyprlandError."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "hyprctl",
            "-j",
            "activewindow",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        raise HyprlandError(f"can't run hyprctl: {exc}") from None
    try:
        out, _err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise HyprlandError(f"hyprctl timed out after {timeout} s") from None
    if proc.returncode != 0:
        raise HyprlandError(f"hyprctl exited {proc.returncode}")
    return out.decode("utf-8", errors="replace")


_UNSET = object()


class HyprlandAdapter(FocusAdapter):
    """Focus events from Hyprland. Every collaborator is injectable for tests."""

    name = "hyprland"

    def __init__(
        self,
        socket_path: Path,
        *,
        query: Callable[[], Awaitable[str]] = hyprctl_activewindow,
        debounce: float = DEBOUNCE_S,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        max_retries: int | None = MAX_RETRIES,
    ) -> None:
        self.socket_path = Path(socket_path)
        self.debounce = debounce
        self._query = query
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep
        self._max_retries = max_retries
        self._last: object = _UNSET  # address last reported ("" = no window)

    @staticmethod
    def backoff(failures: int) -> float:
        """Seconds to wait after the n-th consecutive failure (n >= 1)."""
        return min(RECONNECT_MAX_S, RECONNECT_MIN_S * 2 ** (failures - 1))

    async def _settled(self) -> FocusEvent | None:
        """Ask which window is focused now; an event if it changed. Never raises."""
        try:
            window = parse_activewindow(await self._query())
        except HyprlandError as exc:
            log.warning("hyprctl activewindow failed, skipping this switch: %s", exc)
            return None
        except Exception:
            log.exception("hyprctl activewindow crashed, skipping this switch")
            return None
        address = window.address if window else ""
        if address == self._last:
            return None
        self._last = address
        if window is None:
            return FocusEvent(pid=None, title=None, ts=self._clock())
        return FocusEvent(pid=window.pid, title=window.title, ts=self._clock())

    async def events(self) -> AsyncIterator[FocusEvent]:
        failures = 0
        while True:
            if failures:
                if self._max_retries is not None and failures > self._max_retries:
                    log.error(
                        "Hyprland socket %s unreachable after %d tries; giving up on focus events",
                        self.socket_path,
                        failures - 1,
                    )
                    return
                await self._sleep(self.backoff(failures))
            try:
                reader, writer = await asyncio.open_unix_connection(
                    str(self.socket_path), limit=LINE_LIMIT
                )
            except OSError as exc:
                failures += 1
                log.warning("can't connect to Hyprland socket %s: %s", self.socket_path, exc)
                continue
            failures = 0
            try:
                # Focus may have moved while we weren't listening: report where it is now.
                event = await self._settled()
                if event is not None:
                    yield event
                async for event in self._listen(reader):
                    yield event
                log.warning("Hyprland socket closed; reconnecting")
            except (OSError, asyncio.IncompleteReadError) as exc:
                log.warning("Hyprland socket error, reconnecting: %s", exc)
            except Exception:
                log.exception("focus adapter error, reconnecting")
            finally:
                writer.close()
            failures = 1  # back off before reconnecting

    async def _listen(self, reader: asyncio.StreamReader) -> AsyncIterator[FocusEvent]:
        """Yield settled focus changes until the socket closes."""
        debounce = Debouncer(self.debounce)
        while True:
            if debounce.due(self._monotonic()):
                debounce.clear()
                event = await self._settled()
                if event is not None:
                    yield event
            try:
                raw = await asyncio.wait_for(
                    reader.readline(), debounce.remaining(self._monotonic())
                )
            except TimeoutError:
                continue
            except ValueError:  # a line over LINE_LIMIT; asyncio has already dropped it
                log.debug("dropped an overlong Hyprland event line")
                continue
            if not raw:
                return
            if parse_event_line(raw.decode("utf-8", errors="replace")) is not None:
                debounce.poke(self._monotonic())


# --- detection --------------------------------------------------------------------------------


def detect(
    env: Mapping[str, str] | None = None,
    *,
    which: Callable[[str], str | None] = shutil.which,
) -> HyprlandAdapter | None:
    """A HyprlandAdapter if this session runs Hyprland (signature set, socket2 present,
    hyprctl on PATH), else None."""
    env = os.environ if env is None else env
    sig = env.get("HYPRLAND_INSTANCE_SIGNATURE", "")
    if not sig or "/" in sig or sig in {".", ".."}:
        return None
    if which("hyprctl") is None:
        log.info("Hyprland detected but hyprctl is not on PATH; no focus adapter")
        return None
    roots = [Path(env["XDG_RUNTIME_DIR"])] if env.get("XDG_RUNTIME_DIR") else []
    roots.append(Path("/tmp"))  # Hyprland before 0.40 kept its sockets in /tmp/hypr
    for root in roots:
        path = root / "hypr" / sig / ".socket2.sock"
        try:
            if stat.S_ISSOCK(path.stat().st_mode):
                return HyprlandAdapter(path)
        except OSError:
            continue
    return None


# --- python -m warden.adapters.hyprland --------------------------------------------------------


def format_event(event: FocusEvent, name: str | None = None) -> str:
    """One printable line per event; the title is repr'd so it can't break the terminal."""
    stamp = datetime.fromtimestamp(event.ts).strftime("%H:%M:%S")
    pid = "-" if event.pid is None else str(event.pid)
    who = f" ({name})" if name else ""
    return f"{stamp}  pid={pid}{who}  title={event.title!r}"


def _proc_name(pid: int | None) -> str | None:
    if pid is None:
        return None
    try:
        import psutil

        return psutil.Process(pid).name()
    except Exception:
        return None


async def _print_events(adapter: FocusAdapter) -> None:
    async for event in adapter.events():
        print(format_event(event, _proc_name(event.pid)), flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m warden.adapters.hyprland",
        description="Print Hyprland focus events live, one per settled window switch.",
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
            "No Hyprland session found (HYPRLAND_INSTANCE_SIGNATURE unset, socket2 missing, "
            "or hyprctl not on PATH).",
            file=sys.stderr,
        )
        return 1
    print(f"Listening for focus changes ({adapter.name}); Ctrl-C to stop.", file=sys.stderr)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_print_events(adapter))
    return 0


if __name__ == "__main__":
    sys.exit(main())
