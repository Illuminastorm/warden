"""Sway focus adapter (Chunk 17).

Speaks Sway's IPC protocol (sway-ipc(7), i3's protocol) directly over ``$SWAYSOCK``: each
message is the magic ``i3-ipc``, then the payload length and the message type as native-endian
32-bit integers, then a JSON payload. One connection SUBSCRIBEs to ``["window", "workspace"]``
and treats each event that may move focus as a poke: a window ``focus``, ``close`` or ``move``,
or a workspace ``focus`` (moving to an empty workspace sends no window event at all). Switches
are debounced as on Hyprland: once no poke has arrived for 1.5 s, a GET_TREE on a second,
short-lived connection gives the focused window, and one FocusEvent is yielded if that window
(by container id) differs from the last one reported. The window focused when the adapter
connects comes first.

A focused container's ``pid`` and ``name`` give the event, for native Wayland windows and
XWayland ones alike (Sway reports the X client's own pid). Focus on an empty workspace gives
``pid=None``; focus on a split container (``focus parent``) means its last focused window. A
title change of the same window is not a new event.

Everything Sway sends is untrusted: a message over ``MAX_PAYLOAD`` is skipped unread, JSON
that doesn't parse or doesn't have the expected shape is dropped, unknown fields are ignored,
titles are cleaned like Hyprland's (``clean_title``), and anything that isn't the magic
means a reconnect. If the socket closes or Sway restarts, the adapter reconnects with backoff,
re-reading ``SWAYSOCK`` each time, gives up after ``MAX_RETRIES`` failed tries in a row, and
never raises out of ``events()``.

Only Sway: i3 speaks the same protocol, but its tree carries no pids, so i3 is the X11
adapter's (``_NET_ACTIVE_WINDOW``). ``detect()`` needs ``SWAYSOCK`` (never ``I3SOCK``) to name
a socket that answers GET_VERSION as Sway.

Run ``python -m warden.adapters.sway`` to print focus events live.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import socket
import stat
import struct
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from warden.adapters.base import FocusAdapter, FocusEvent
from warden.adapters.hyprland import (
    DEBOUNCE_S,
    MAX_RETRIES,
    RECONNECT_MAX_S,
    RECONNECT_MIN_S,
    Debouncer,
    _print_events,
    clean_title,
)

log = logging.getLogger(__name__)

MAGIC = b"i3-ipc"
HEADER = struct.Struct("=6sII")  # magic, payload length, message type: native byte order
SUBSCRIBE = 2
GET_TREE = 4
GET_VERSION = 7
EVENT_WORKSPACE = 0x80000000
EVENT_WINDOW = 0x80000003
SUBSCRIPTIONS = ["window", "workspace"]
_WINDOW_MOVES = frozenset({"focus", "close", "move"})  # window changes that may move focus

MAX_PAYLOAD = 4 * 1024 * 1024  # a bigger message is skipped unread (a tree is ~1.5 kB a window)
MAX_NODES = 50_000  # a tree with more containers than this is not walked
READ_SIZE = 64 * 1024
REQUEST_TIMEOUT_S = 2.0
DETECT_TIMEOUT_S = 0.5


class SwayError(Exception):
    """Sway's IPC failed, or sent something we can't read."""


@dataclass(frozen=True, slots=True)
class Message:
    """One IPC message. ``payload`` is None when it was over the size cap and skipped."""

    type: int
    payload: bytes | None


@dataclass(frozen=True, slots=True)
class Window:
    """The focused window: its container id, its process (None if Sway has no usable pid for
    it) and its cleaned title."""

    id: int
    pid: int | None
    title: str | None


# --- pure helpers -------------------------------------------------------------------------------


def pack(kind: int, payload: bytes = b"") -> bytes:
    """One IPC message: magic, length and type (native byte order), payload."""
    return HEADER.pack(MAGIC, len(payload), kind) + payload


class Decoder:
    """Splits a byte stream into Messages, however it was cut into reads. Pure: feed it bytes.

    A message whose payload is over ``max_payload`` comes out with ``payload=None`` and its
    bytes are skipped as they arrive, never buffered. Bytes that aren't the magic raise
    SwayError: the stream can't be resynchronised, so the caller reconnects.
    """

    def __init__(self, max_payload: int = MAX_PAYLOAD) -> None:
        self.max_payload = max_payload
        self._buf = bytearray()
        self._skip = 0  # bytes of an oversized payload still to throw away

    def feed(self, data: bytes) -> list[Message]:
        self._buf += data
        messages: list[Message] = []
        while True:
            if self._skip:
                dropped = min(self._skip, len(self._buf))
                del self._buf[:dropped]
                self._skip -= dropped
                if self._skip:
                    return messages
            if not MAGIC.startswith(bytes(self._buf[: len(MAGIC)])):
                self._buf.clear()
                raise SwayError("not a Sway IPC message (bad magic)")
            if len(self._buf) < HEADER.size:
                return messages
            _magic, length, kind = HEADER.unpack_from(self._buf)
            if length > self.max_payload:
                del self._buf[: HEADER.size]
                self._skip = length
                messages.append(Message(kind, None))
                continue
            end = HEADER.size + length
            if len(self._buf) < end:
                return messages
            messages.append(Message(kind, bytes(self._buf[HEADER.size : end])))
            del self._buf[:end]


def parse_json(payload: bytes | None) -> object | None:
    """The payload's JSON, or None if there is none or it doesn't parse (bad UTF-8, too deep)."""
    if payload is None:
        return None
    try:
        return json.loads(payload)
    except (ValueError, RecursionError):
        return None


def moves_focus(message: Message) -> bool:
    """Whether this event may have moved focus: a window focus, close or move, or a workspace
    focus. Replies, other events and anything malformed don't."""
    if message.type not in (EVENT_WINDOW, EVENT_WORKSPACE):
        return False
    data = parse_json(message.payload)
    if not isinstance(data, dict):
        return False
    change = data.get("change")
    if not isinstance(change, str):
        return False
    if message.type == EVENT_WINDOW:
        return change in _WINDOW_MOVES
    return change == "focus"


def _children(node: dict) -> list[dict]:
    kids: list[dict] = []
    for key in ("nodes", "floating_nodes"):
        value = node.get(key)
        if isinstance(value, list):
            kids += [kid for kid in value if isinstance(kid, dict)]
    return kids


def focused_window(tree: object) -> Window | None:
    """The focused window in a GET_TREE reply, or None when focus is on no window (an empty
    workspace, or nothing at all). A focused split container (``focus parent``) stands for
    its last focused window. Raises SwayError for a tree that isn't one, a focused window
    with no container id, or more than MAX_NODES containers before the focused one."""
    if not isinstance(tree, dict):
        raise SwayError("GET_TREE reply is not a JSON object")
    focused: dict | None = None
    stack, seen = [tree], 0
    while stack:
        node = stack.pop()
        seen += 1
        if seen > MAX_NODES:
            raise SwayError(f"GET_TREE has more than {MAX_NODES} containers")
        if node.get("focused") is True:
            focused = node
            break
        stack += reversed(_children(node))  # walked in tree order
    if focused is None:
        return None
    for _ in range(MAX_NODES):  # down the focus stack to a window
        order = focused.get("focus")
        first = order[0] if isinstance(order, list) and order else None
        if type(first) is not int:
            break
        nxt = next((kid for kid in _children(focused) if kid.get("id") == first), None)
        if nxt is None:
            break
        focused = nxt
    if focused.get("type") not in ("con", "floating_con"):
        return None  # a workspace (empty) or an output
    con_id, pid = focused.get("id"), focused.get("pid")
    if type(con_id) is not int:
        raise SwayError("the focused window has no container id")
    usable = type(pid) is int and pid > 0
    return Window(id=con_id, pid=pid if usable else None, title=clean_title(focused.get("name")))


def is_sway(version: object) -> bool:
    """Whether a GET_VERSION reply is Sway's (``"variant": "sway"``, or a fork's own name).
    i3 answers with no variant at all."""
    if not isinstance(version, dict):
        return False
    variant = version.get("variant")
    return isinstance(variant, str) and variant.strip() not in ("", "i3")


# --- I/O ------------------------------------------------------------------------------------------


async def ipc_request(
    path: Path,
    kind: int,
    payload: bytes = b"",
    *,
    timeout: float = REQUEST_TIMEOUT_S,
    max_payload: int = MAX_PAYLOAD,
) -> bytes:
    """Send one message on a fresh connection and return the payload of the reply of the same
    type. Raises SwayError."""

    async def ask() -> bytes:
        reader, writer = await asyncio.open_unix_connection(str(path))
        try:
            writer.write(pack(kind, payload))
            await writer.drain()
            decoder = Decoder(max_payload)
            while True:
                data = await reader.read(READ_SIZE)
                if not data:
                    raise SwayError("Sway closed the connection before replying")
                for message in decoder.feed(data):
                    if message.type != kind:
                        continue
                    if message.payload is None:
                        raise SwayError(f"Sway's reply is over {max_payload} bytes")
                    return message.payload
        finally:
            writer.close()

    try:
        return await asyncio.wait_for(ask(), timeout)
    except TimeoutError:
        raise SwayError(f"Sway didn't reply within {timeout} s") from None
    except OSError as exc:
        raise SwayError(f"can't reach Sway at {path}: {exc}") from None


def query_version(path: Path, timeout: float = DETECT_TIMEOUT_S) -> object | None:
    """GET_VERSION, synchronously (detect() is called synchronously), parsed. Raises SwayError
    or OSError (a timeout is one)."""
    deadline = time.monotonic() + timeout
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(str(path))
        sock.sendall(pack(GET_VERSION))
        decoder = Decoder(64 * 1024)
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise SwayError("GET_VERSION timed out")
            sock.settimeout(left)
            data = sock.recv(READ_SIZE)
            if not data:
                raise SwayError("closed before answering GET_VERSION")
            for message in decoder.feed(data):
                if message.type == GET_VERSION:
                    return parse_json(message.payload)


_UNSET = object()


class SwayAdapter(FocusAdapter):
    """Focus events from Sway. Every collaborator is injectable for tests.

    ``env``, when given, is read for ``SWAYSOCK`` before each connection, so a Sway restarted
    on a new socket is found; without it the adapter keeps to ``socket_path``.
    """

    name = "sway"

    def __init__(
        self,
        socket_path: Path,
        *,
        env: Mapping[str, str] | None = None,
        query: Callable[[], Awaitable[bytes]] | None = None,
        debounce: float = DEBOUNCE_S,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        max_retries: int | None = MAX_RETRIES,
        max_payload: int = MAX_PAYLOAD,
    ) -> None:
        self.socket_path = Path(socket_path)
        self.debounce = debounce
        self.max_payload = max_payload
        self._env = env
        self._query = query if query is not None else self._get_tree
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep
        self._max_retries = max_retries
        self._last: object = _UNSET  # container id last reported (None = no window)

    @staticmethod
    def backoff(failures: int) -> float:
        """Seconds to wait after the n-th consecutive failure (n >= 1)."""
        return min(RECONNECT_MAX_S, RECONNECT_MIN_S * 2 ** (failures - 1))

    async def _get_tree(self) -> bytes:
        return await ipc_request(self.socket_path, GET_TREE, max_payload=self.max_payload)

    def _current_path(self) -> Path:
        raw = self._env.get("SWAYSOCK", "") if self._env is not None else ""
        return Path(raw) if raw else self.socket_path

    async def _settled(self) -> FocusEvent | None:
        """Ask which window is focused now; an event if it changed. Never raises."""
        try:
            window = focused_window(parse_json(await self._query()))
        except SwayError as exc:
            log.warning("Sway GET_TREE failed, skipping this switch: %s", exc)
            return None
        except Exception:
            log.exception("Sway GET_TREE crashed, skipping this switch")
            return None
        key = None if window is None else window.id
        if key == self._last:
            return None
        self._last = key
        if window is None:
            return FocusEvent(pid=None, title=None, ts=self._clock())
        return FocusEvent(pid=window.pid, title=window.title, ts=self._clock())

    async def events(self) -> AsyncIterator[FocusEvent]:
        failures = 0
        while True:
            if failures:
                if self._max_retries is not None and failures > self._max_retries:
                    log.error(
                        "Sway IPC socket %s unreachable after %d tries; giving up on focus events",
                        self.socket_path,
                        failures - 1,
                    )
                    return
                await self._sleep(self.backoff(failures))
            self.socket_path = self._current_path()
            try:
                reader, writer = await asyncio.open_unix_connection(str(self.socket_path))
            except OSError as exc:
                failures += 1
                log.warning("can't connect to Sway IPC socket %s: %s", self.socket_path, exc)
                continue
            try:
                decoder = Decoder(self.max_payload)
                try:
                    await asyncio.wait_for(
                        self._subscribe(reader, writer, decoder), REQUEST_TIMEOUT_S
                    )
                except (OSError, SwayError, TimeoutError) as exc:
                    failures += 1
                    log.warning("Sway IPC subscription failed on %s: %s", self.socket_path, exc)
                    continue
                failures = 0
                # Focus may have moved while we weren't listening: report where it is now.
                event = await self._settled()
                if event is not None:
                    yield event
                async for event in self._listen(reader, decoder):
                    yield event
                log.warning("Sway IPC socket closed; reconnecting")
            except (OSError, SwayError) as exc:
                log.warning("Sway IPC socket error, reconnecting: %s", exc)
            except Exception:
                log.exception("focus adapter error, reconnecting")
            finally:
                writer.close()
            failures = 1  # back off before reconnecting

    async def _subscribe(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, decoder: Decoder
    ) -> None:
        """SUBSCRIBE this connection to window and workspace events. Raises SwayError if
        Sway says no. Events in the same read as the reply are dropped: the GET_TREE that
        follows sees what they announced."""
        writer.write(pack(SUBSCRIBE, json.dumps(SUBSCRIPTIONS).encode()))
        await writer.drain()
        while True:
            data = await reader.read(READ_SIZE)
            if not data:
                raise SwayError("closed before answering SUBSCRIBE")
            for message in decoder.feed(data):
                if message.type != SUBSCRIBE:
                    continue
                reply = parse_json(message.payload)
                if not isinstance(reply, dict) or reply.get("success") is not True:
                    raise SwayError("Sway refused the subscription")
                return

    async def _listen(
        self, reader: asyncio.StreamReader, decoder: Decoder
    ) -> AsyncIterator[FocusEvent]:
        """Yield settled focus changes until the socket closes."""
        debounce = Debouncer(self.debounce)
        while True:
            if debounce.due(self._monotonic()):
                debounce.clear()
                event = await self._settled()
                if event is not None:
                    yield event
            try:
                data = await asyncio.wait_for(
                    reader.read(READ_SIZE), debounce.remaining(self._monotonic())
                )
            except TimeoutError:
                continue
            if not data:
                return
            for message in decoder.feed(data):  # SwayError on garbage: the caller reconnects
                if message.payload is None:
                    log.debug("dropped an oversized Sway IPC message (type %#x)", message.type)
                elif moves_focus(message):
                    debounce.poke(self._monotonic())


# --- detection --------------------------------------------------------------------------------


def detect(
    env: Mapping[str, str] | None = None, *, timeout: float = DETECT_TIMEOUT_S
) -> SwayAdapter | None:
    """A SwayAdapter if this session runs Sway: ``SWAYSOCK`` names a Unix socket that answers
    GET_VERSION as Sway within ``timeout`` seconds (asked synchronously, as callers expect).
    Else None: no Sway, a stale socket, or i3 (``I3SOCK`` is never read)."""
    env = os.environ if env is None else env
    raw = env.get("SWAYSOCK", "")
    if not raw:
        return None
    path = Path(raw)
    try:
        if not stat.S_ISSOCK(path.stat().st_mode):
            return None
    except OSError:
        return None
    try:
        version = query_version(path, timeout)
    except (OSError, SwayError) as exc:
        log.info("SWAYSOCK %s doesn't answer (%s); no Sway focus adapter", path, exc)
        return None
    if not is_sway(version):
        log.info("SWAYSOCK %s doesn't answer as Sway; no Sway focus adapter", path)
        return None
    return SwayAdapter(path, env=env)


# --- python -m warden.adapters.sway ------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m warden.adapters.sway",
        description="Print Sway focus events live, one per settled window switch.",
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
            "No Sway session found (SWAYSOCK unset, not a socket, or not answering as Sway).",
            file=sys.stderr,
        )
        return 1
    print(
        f"Listening for focus changes ({adapter.name}, {adapter.socket_path}); Ctrl-C to stop.",
        file=sys.stderr,
    )
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_print_events(adapter))
    return 0


if __name__ == "__main__":
    sys.exit(main())
