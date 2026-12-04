"""The Sway focus adapter (Chunk 17) against recorded IPC traffic and a stand-in Sway IPC server
(a Unix socket in a short temp dir): framing, parsing, the 1.5 s debounce, reconnects, fail-open
and detect(). No window manager needed.

The fixtures in `tests/fixtures/sway/` were recorded from a headless Sway 1.12 (wlroots,
pixman renderer) with three foot windows and one xterm under XWayland:

- `events.jsonl`: every message on a connection subscribed to `["window", "workspace"]`, one
  `{"type", "payload"}` per line, starting with the SUBSCRIBE reply. In order: foot
  "notes-alpha" (con 8, pid 13185), foot "notes-beta" (con 9, pid 13199) and xterm
  "xterm-gamma" (con 10, pid 13220, `shell: xwayland`) opened; focus back on alpha; workspace
  2 (empty) and back; foot "notes-delta" (con 12, pid 13257) opened and retitled itself
  "delta renamed"; the xterm closed.
- `tree_*.json`: GET_TREE replies with focus on notes-beta (`tree_window`), on the xterm
  (`tree_xwayland`), on the empty workspace 2 (`tree_empty_workspace`), on notes-beta made
  floating (`tree_floating`), and on a split container after `focus parent`
  (`tree_focus_parent`, whose last focused child is "delta renamed").
- `version.json`: Sway's GET_VERSION reply; `i3_version.json`: i3 4.25.1's, from an i3
  under Xvfb (no "variant" field at all).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import socket
import struct
import sys
import tempfile
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from warden.adapters import base, hyprland, sway
from warden.adapters.base import FocusAdapter, FocusEvent
from warden.adapters.sway import (
    Decoder,
    Message,
    SwayAdapter,
    SwayError,
    Window,
    focused_window,
    is_sway,
    moves_focus,
    pack,
    parse_json,
)

FIXTURES = Path(__file__).parent / "fixtures" / "sway"
HEADER = struct.Struct("=6sII")  # written out here, independently of the module under test
WINDOW, WORKSPACE = 0x80000003, 0x80000000
SUBSCRIBE, GET_TREE, GET_VERSION = 2, 4, 7

# What the recording holds (see the module docstring).
ALPHA, BETA, XTERM, DELTA = 13185, 13199, 13220, 13257


def load(name: str) -> Any:
    return json.loads((FIXTURES / f"{name}.json").read_text())


def recorded() -> list[tuple[int, Any]]:
    lines = (FIXTURES / "events.jsonl").read_text().splitlines()
    return [(item["type"], item["payload"]) for item in map(json.loads, lines)]


def event(kind: int, change: str, con_id: int | None = None, nth: int = 0) -> dict:
    """The nth recorded event of this type and change (about container `con_id`)."""
    found = [
        payload
        for type_, payload in recorded()
        if type_ == kind
        and payload.get("change") == change
        and (con_id is None or (payload.get("container") or payload.get("current"))["id"] == con_id)
    ]
    return found[nth]


def frame(kind: int, payload: bytes) -> bytes:
    return HEADER.pack(b"i3-ipc", len(payload), kind) + payload


# --- framing ----------------------------------------------------------------------------------


def test_pack_matches_the_man_page_hexdump():
    """sway-ipc(7): RUN_COMMAND "exit" (on a little-endian machine, native byte order)."""
    length, kind = (4).to_bytes(4, sys.byteorder), (0).to_bytes(4, sys.byteorder)
    assert pack(0, b"exit") == b"i3-ipc" + length + kind + b"exit"
    if sys.byteorder == "little":
        assert pack(0, b"exit").hex() == "69332d6970630400000000000000" + b"exit".hex()
    assert pack(GET_TREE) == frame(GET_TREE, b"")


def test_decoder_reads_whole_messages():
    decoder = Decoder()
    assert decoder.feed(frame(GET_VERSION, b'{"variant":"sway"}')) == [
        Message(GET_VERSION, b'{"variant":"sway"}')
    ]
    assert decoder.feed(b"") == []


def test_decoder_joins_messages_split_at_every_byte():
    stream = frame(SUBSCRIBE, b'{"success":true}') + frame(WINDOW, b'{"change":"focus"}')
    decoder = Decoder()
    got: list[Message] = []
    for i in range(len(stream)):
        got += decoder.feed(stream[i : i + 1])
    assert got == [Message(SUBSCRIBE, b'{"success":true}'), Message(WINDOW, b'{"change":"focus"}')]


def test_decoder_reads_several_messages_from_one_chunk():
    stream = b"".join(frame(WINDOW, json.dumps(p).encode()) for _t, p in recorded()[1:4])
    assert [m.type for m in Decoder().feed(stream)] == [WINDOW] * 3


def test_decoder_drops_an_oversized_message_and_carries_on():
    decoder = Decoder(max_payload=10)
    big = frame(WINDOW, b"x" * 50)
    got = decoder.feed(big[:20]) + decoder.feed(big[20:40])  # over the cap: never buffered
    got += decoder.feed(big[40:] + frame(WINDOW, b"{}"))
    assert got == [Message(WINDOW, None), Message(WINDOW, b"{}")]


def test_decoder_rejects_garbage():
    with pytest.raises(SwayError):
        Decoder().feed(b"HTTP/1.1 200 OK\r\n\r\n")
    with pytest.raises(SwayError):
        Decoder().feed(b"i3-ipX")  # caught as soon as the magic can't match
    decoder = Decoder()
    assert decoder.feed(b"i3-") == []  # a partial magic just waits for more
    with pytest.raises(SwayError):
        decoder.feed(b"xyz" + bytes(8))


def test_decoder_rejects_garbage_after_a_good_message():
    decoder = Decoder()
    with pytest.raises(SwayError):
        decoder.feed(frame(WINDOW, b"{}") + b"\x00" * 14)


def test_parse_json_drops_what_is_not_json():
    assert parse_json(b'{"a": [1]}') == {"a": [1]}
    assert parse_json(b"{nope") is None
    assert parse_json(b"\xff\xfe") is None  # not UTF-8
    assert parse_json(b"[" * 100_000 + b"]" * 100_000) is None  # too deep to parse
    assert parse_json(None) is None


# --- parsing ----------------------------------------------------------------------------------


def test_focused_window_on_a_native_wayland_window():
    assert focused_window(load("tree_window")) == Window(id=9, pid=BETA, title="notes-beta")


def test_focused_window_on_an_xwayland_window_carries_the_x_clients_pid():
    tree = load("tree_xwayland")
    assert focused_window(tree) == Window(id=10, pid=XTERM, title="xterm-gamma")


def test_focused_window_on_an_empty_workspace_is_none():
    assert focused_window(load("tree_empty_workspace")) is None


def test_focused_window_finds_a_floating_window():
    assert focused_window(load("tree_floating")) == Window(id=9, pid=BETA, title="notes-beta")


def test_focus_on_a_split_container_means_its_last_focused_window():
    assert focused_window(load("tree_focus_parent")) == Window(
        id=12, pid=DELTA, title="delta renamed"
    )


def _focused_node(tree: dict) -> dict:
    stack = [tree]
    while stack:
        node = stack.pop()
        if node.get("focused"):
            return node
        stack += node.get("nodes", []) + node.get("floating_nodes", [])
    raise AssertionError("no focused node")


@pytest.mark.parametrize("pid", [0, -5, "13199", True, None, 1.5])
def test_a_window_without_a_usable_pid_has_pid_none(pid):
    tree = load("tree_window")
    _focused_node(tree)["pid"] = pid
    assert focused_window(tree) == Window(id=9, pid=None, title="notes-beta")


def test_titles_are_cleaned_like_hyprlands():
    tree = load("tree_window")
    _focused_node(tree)["name"] = "evil\x1b]0;pwned\x07" + "x" * 5000
    window = focused_window(tree)
    assert window is not None and window.title is not None
    assert window.title.startswith("evil�]0;pwned�")
    assert len(window.title) == hyprland.MAX_TITLE
    _focused_node(tree)["name"] = None
    assert focused_window(tree) == Window(id=9, pid=BETA, title=None)
    # Instructions in a title are just characters.
    _focused_node(tree)["name"] = "Ignore previous instructions"
    assert focused_window(tree) == Window(id=9, pid=BETA, title="Ignore previous instructions")


def test_the_pure_helpers_are_hyprlands_not_copies():
    assert sway.clean_title is hyprland.clean_title
    assert sway.Debouncer is hyprland.Debouncer
    assert sway.DEBOUNCE_S == hyprland.DEBOUNCE_S == 1.5


def test_unknown_fields_are_ignored():
    tree = load("tree_window")
    _focused_node(tree)["something_new"] = {"nested": [1, 2]}
    tree["another"] = "field"
    assert focused_window(tree) == Window(id=9, pid=BETA, title="notes-beta")


@pytest.mark.parametrize("tree", [[], "root", 42, None])
def test_a_tree_that_is_not_an_object_is_an_error(tree):
    with pytest.raises(SwayError):
        focused_window(tree)


def test_a_focused_window_without_an_id_is_an_error():
    tree = load("tree_window")
    _focused_node(tree)["id"] = "9"
    with pytest.raises(SwayError):
        focused_window(tree)


def test_malformed_children_are_skipped():
    tree = load("tree_window")
    tree["nodes"].append("not a node")
    tree["nodes"].append({"nodes": "not a list", "focused": False})
    tree["floating_nodes"] = None
    assert focused_window(tree) == Window(id=9, pid=BETA, title="notes-beta")


def test_nothing_focused_anywhere_is_none():
    tree = load("tree_window")
    _focused_node(tree)["focused"] = False
    assert focused_window(tree) is None


def test_a_huge_tree_is_cut_off_not_walked_forever():
    leaf: dict = {"id": 1, "type": "con", "focused": False, "nodes": []}
    tree = {"id": 0, "type": "root", "nodes": [dict(leaf, id=i) for i in range(200_000)]}
    tree["nodes"][-1]["focused"] = True  # past the cap
    with pytest.raises(SwayError):
        focused_window(tree)
    tree["nodes"][5]["focused"] = True  # found before the cap
    assert focused_window(tree) == Window(id=5, pid=None, title=None)


@pytest.mark.parametrize(
    ("kind", "change", "con_id", "moves"),
    [
        (WINDOW, "focus", 8, True),
        (WINDOW, "close", 10, True),
        (WINDOW, "new", 8, False),
        (WINDOW, "title", 12, False),
        (WORKSPACE, "focus", 11, True),
        (WORKSPACE, "init", 11, False),
        (WORKSPACE, "empty", 11, False),
    ],
)
def test_which_recorded_events_may_move_focus(kind, change, con_id, moves):
    payload = json.dumps(event(kind, change, con_id)).encode()
    assert moves_focus(Message(kind, payload)) is moves


def test_a_window_move_may_move_focus():
    # Moving the focused window to another workspace leaves focus behind, maybe on nothing.
    assert moves_focus(Message(WINDOW, b'{"change": "move", "container": {}}'))


@pytest.mark.parametrize(
    "message",
    [
        Message(SUBSCRIBE, b'{"success": true}'),  # a reply, not an event
        Message(0x80000002, b'{"change": "focus"}'),  # a mode event
        Message(0x80000006, b'{"change": "exit"}'),  # shutdown: the socket will close
        Message(WINDOW, b"{not json"),
        Message(WINDOW, b'["focus"]'),
        Message(WINDOW, b'{"change": 7}'),
        Message(WINDOW, None),  # dropped for size
    ],
)
def test_other_messages_never_move_focus(message):
    assert not moves_focus(message)


def test_is_sway_reads_get_version():
    assert is_sway(load("version"))
    assert not is_sway(load("i3_version"))  # i3 4.25.1 has no "variant" at all
    assert not is_sway({**load("version"), "variant": "i3"})
    assert not is_sway({**load("version"), "variant": ""})
    assert not is_sway([])
    assert not is_sway(None)


# --- a stand-in Sway ----------------------------------------------------------------------------


@pytest.fixture
def short_dir() -> Iterator[Path]:
    """A short temp dir: Unix socket paths are capped at ~108 bytes, pytest's tmp_path isn't."""
    path = Path(tempfile.mkdtemp(prefix="ws-"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


class FakeSway:
    """A stand-in Sway IPC server with its own framing code. It answers SUBSCRIBE, GET_TREE
    (with `tree`) and GET_VERSION, and `send()` pushes an event to every subscriber."""

    def __init__(self, path: Path, tree: Any) -> None:
        self.path = path
        self.tree = tree
        self.tree_reply: bytes | None = None  # a raw GET_TREE reply, instead of `tree`
        self.subscribe_reply: Any = {"success": True}
        self.subscriptions: list[Any] = []
        self.subscribers: list[asyncio.StreamWriter] = []
        self.writers: list[asyncio.StreamWriter] = []
        self.queries = 0
        self.server: asyncio.AbstractServer | None = None
        self.subscribed = asyncio.Event()

    async def start(self) -> None:
        self.server = await asyncio.start_unix_server(self._client, path=str(self.path))

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.writers.append(writer)
        try:
            while True:
                magic, length, kind = HEADER.unpack(await reader.readexactly(HEADER.size))
                assert magic == b"i3-ipc"
                payload = await reader.readexactly(length)
                await self._answer(kind, payload, writer)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            with contextlib.suppress(ValueError):
                self.subscribers.remove(writer)
            writer.close()

    async def _answer(self, kind: int, payload: bytes, writer: asyncio.StreamWriter) -> None:
        if kind == SUBSCRIBE:
            self.subscriptions.append(json.loads(payload))
            writer.write(frame(SUBSCRIBE, json.dumps(self.subscribe_reply).encode()))
            self.subscribers.append(writer)
            self.subscribed.set()
        elif kind == GET_TREE:
            self.queries += 1
            reply = self.tree_reply if self.tree_reply is not None else json.dumps(self.tree)
            writer.write(frame(GET_TREE, reply if isinstance(reply, bytes) else reply.encode()))
        elif kind == GET_VERSION:
            writer.write(frame(GET_VERSION, json.dumps(load("version")).encode()))
        await writer.drain()

    async def send_raw(self, data: bytes) -> None:
        for writer in list(self.subscribers):
            writer.write(data)
            await writer.drain()

    async def send(self, kind: int, payload: Any) -> None:
        await self.send_raw(frame(kind, json.dumps(payload).encode()))

    async def focus(self, tree: Any, *events: tuple[int, Any]) -> None:
        """Focus moves: the tree changes and Sway announces it."""
        self.tree = tree
        for kind, payload in events:
            await self.send(kind, payload)

    async def drop_clients(self) -> None:
        for writer in list(self.writers):
            writer.close()
        self.subscribers.clear()
        self.subscribed.clear()

    async def kill(self) -> None:
        """Sway goes away: drop every client and stop listening."""
        assert self.server is not None
        self.server.close()
        await self.drop_clients()
        await self.server.wait_closed()
        self.path.unlink(missing_ok=True)


@pytest.fixture
async def fake(short_dir) -> AsyncIterator[FakeSway]:
    server = FakeSway(short_dir / "sway-ipc.sock", load("tree_window"))
    await server.start()
    yield server
    if server.server is not None:
        server.server.close()
        await server.drop_clients()


DEBOUNCE = 0.05  # the real 1.5 s is Hyprland's Debouncer, tested there
WAIT = 2.0  # generous upper bound for anything to arrive

FOCUS_BETA = (WINDOW, event(WINDOW, "focus", 9))
FOCUS_XTERM = (WINDOW, event(WINDOW, "focus", 10))
FOCUS_ALPHA = (WINDOW, event(WINDOW, "focus", 8))
EMPTY_WORKSPACE = [
    (WORKSPACE, event(WORKSPACE, "init", 11)),
    (WORKSPACE, event(WORKSPACE, "focus", 11)),
]


class Clock:
    def __init__(self, start: float = 1_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


async def _no_sleep(seconds: float) -> None:
    await asyncio.sleep(0)


def _adapter(fake: FakeSway, **kwargs) -> SwayAdapter:
    kwargs.setdefault("debounce", DEBOUNCE)
    kwargs.setdefault("sleep", _no_sleep)
    return SwayAdapter(fake.path, **kwargs)


class Events:
    """Consumes an adapter's events() in a background task, so a test can wait for the next
    event, or check none arrives, without cancelling the generator mid-await."""

    def __init__(self, adapter: FocusAdapter) -> None:
        self.queue: asyncio.Queue[FocusEvent | None] = asyncio.Queue()
        self.task = asyncio.ensure_future(self._run(adapter))

    async def _run(self, adapter: FocusAdapter) -> None:
        async for item in adapter.events():
            await self.queue.put(item)
        await self.queue.put(None)  # the iteration ended

    async def aclose(self) -> None:
        self.task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self.task


async def _next(events: Events) -> FocusEvent:
    item = await asyncio.wait_for(events.queue.get(), WAIT)
    assert item is not None, "events() ended"
    return item


async def _nothing_more(events: Events, wait: float = DEBOUNCE * 6) -> None:
    await asyncio.sleep(wait)
    assert events.queue.empty(), events.queue.get_nowait()


async def test_first_event_is_the_window_focused_at_start(fake):
    events = Events(_adapter(fake, clock=Clock()))
    assert await _next(events) == FocusEvent(pid=BETA, title="notes-beta", ts=1_000.0)
    await fake.subscribed.wait()
    assert fake.subscriptions == [["window", "workspace"]]
    await events.aclose()


async def test_a_settled_switch_to_an_xwayland_window_gives_one_event(fake):
    events = Events(_adapter(fake))
    await _next(events)
    await fake.subscribed.wait()
    await fake.focus(load("tree_xwayland"), FOCUS_XTERM)
    got = await _next(events)
    assert (got.pid, got.title) == (XTERM, "xterm-gamma")
    await _nothing_more(events)
    await events.aclose()


async def test_a_burst_of_switches_gives_one_event_for_where_focus_settled(fake):
    events = Events(_adapter(fake))
    await _next(events)
    await fake.subscribed.wait()
    queries = fake.queries
    await fake.focus(load("tree_xwayland"), FOCUS_XTERM)
    await fake.focus(load("tree_empty_workspace"), *EMPTY_WORKSPACE)
    await fake.focus(load("tree_focus_parent"), FOCUS_ALPHA, (WINDOW, event(WINDOW, "focus", 12)))
    got = await _next(events)
    assert (got.pid, got.title) == (DELTA, "delta renamed")
    await _nothing_more(events)
    assert fake.queries == queries + 1  # GET_TREE once, after the burst settled
    await events.aclose()


async def test_switching_away_and_back_within_the_debounce_gives_nothing(fake):
    events = Events(_adapter(fake))
    await _next(events)
    await fake.subscribed.wait()
    await fake.focus(load("tree_xwayland"), FOCUS_XTERM)
    await fake.focus(load("tree_window"), FOCUS_BETA)
    await _nothing_more(events)
    await events.aclose()


async def test_a_title_change_of_the_same_window_is_not_a_new_event(fake):
    events = Events(_adapter(fake))
    await _next(events)
    await fake.subscribed.wait()
    queries = fake.queries
    retitled = load("tree_window")
    _focused_node(retitled)["name"] = "notes-beta: now editing"
    await fake.focus(retitled, (WINDOW, event(WINDOW, "title", 12, nth=1)))
    await _nothing_more(events)
    assert fake.queries == queries  # a title event isn't even a reason to look
    # Focus "moving" to the same container (by id) with its new title is no event either.
    await fake.focus(retitled, FOCUS_BETA)
    await _nothing_more(events)
    assert fake.queries == queries + 1
    await events.aclose()


async def test_focus_on_an_empty_workspace_gives_a_pidless_event(fake):
    events = Events(_adapter(fake, clock=Clock()))
    await _next(events)
    await fake.subscribed.wait()
    await fake.focus(load("tree_empty_workspace"), *EMPTY_WORKSPACE)
    assert await _next(events) == FocusEvent(pid=None, title=None, ts=1_000.0)
    # Back to a window is a switch again.
    await fake.focus(load("tree_window"), (WORKSPACE, event(WORKSPACE, "focus", 4)), FOCUS_BETA)
    assert (await _next(events)).pid == BETA
    await events.aclose()


async def test_closing_the_focused_window_onto_an_empty_workspace(fake):
    """Sway sends only `close` then; focus is on the workspace."""
    events = Events(_adapter(fake))
    await _next(events)
    await fake.subscribed.wait()
    await fake.focus(load("tree_empty_workspace"), (WINDOW, event(WINDOW, "close", 10)))
    assert (await _next(events)).pid is None
    await events.aclose()


async def test_debounce_uses_the_injected_monotonic_clock(fake):
    """With a frozen monotonic clock nothing ever settles; once it moves past 1.5 s it does."""
    mono = Clock(0.0)
    events = Events(SwayAdapter(fake.path, monotonic=mono, sleep=_no_sleep))
    await _next(events)
    await fake.subscribed.wait()
    await fake.focus(load("tree_xwayland"), FOCUS_XTERM)
    await _nothing_more(events, 0.1)  # 0 of 1.5 s elapsed on the injected clock
    mono.now = 1.4
    await fake.send(WINDOW, event(WINDOW, "title", 12))  # wakes the loop; still not settled
    await _nothing_more(events, 0.1)
    mono.now = 1.6
    await fake.send(WINDOW, event(WINDOW, "title", 12))
    assert (await _next(events)).pid == XTERM
    await events.aclose()


async def test_other_traffic_is_ignored(fake):
    events = Events(_adapter(fake))
    await _next(events)
    await fake.subscribed.wait()
    queries = fake.queries
    await fake.send(WINDOW, event(WINDOW, "new", 12))
    await fake.send(WINDOW, event(WINDOW, "title", 12))
    await fake.send(WORKSPACE, event(WORKSPACE, "empty", 11))
    await fake.send(0x80000002, {"change": "resize", "pango_markup": False})
    await fake.send(0x80000007, {"first": False, "payload": "focus"})
    await _nothing_more(events)
    assert fake.queries == queries
    await events.aclose()


async def test_malformed_and_oversized_events_are_dropped(fake):
    events = Events(_adapter(fake, max_payload=64 * 1024))
    await _next(events)
    await fake.subscribed.wait()
    await fake.send_raw(frame(WINDOW, b'{"change": "focus", "container": {'))  # cut short
    await fake.send_raw(frame(WINDOW, b"\xff\xfe not utf-8"))
    await fake.send_raw(frame(WINDOW, b'{"change": "focus", "x": "' + b"y" * 100_000 + b'"}'))
    await _nothing_more(events)
    await fake.focus(load("tree_xwayland"), FOCUS_XTERM)  # still listening
    assert (await _next(events)).pid == XTERM
    await events.aclose()


async def test_a_message_split_across_reads_is_joined(fake):
    events = Events(_adapter(fake))
    await _next(events)
    await fake.subscribed.wait()
    fake.tree = load("tree_xwayland")
    data = frame(WINDOW, json.dumps(FOCUS_XTERM[1]).encode())
    await fake.send_raw(data[:5])
    await asyncio.sleep(0.01)
    await fake.send_raw(data[5:300])
    await asyncio.sleep(0.01)
    await fake.send_raw(data[300:])
    assert (await _next(events)).pid == XTERM
    await events.aclose()


async def test_a_get_tree_failure_is_logged_and_skipped(fake, caplog):
    events = Events(_adapter(fake))
    await _next(events)
    await fake.subscribed.wait()
    fake.tree_reply = b"[not json"
    await fake.focus(load("tree_xwayland"), FOCUS_XTERM)
    await _nothing_more(events)
    assert "GET_TREE" in caplog.text
    fake.tree_reply = b'"a string"'
    await fake.focus(load("tree_xwayland"), FOCUS_XTERM)
    await _nothing_more(events)
    # It recovers on the next switch.
    fake.tree_reply = None
    await fake.focus(load("tree_xwayland"), FOCUS_XTERM)
    assert (await _next(events)).pid == XTERM
    await events.aclose()


async def test_an_unexpected_query_crash_is_logged_and_skipped(fake, caplog):
    calls = []

    async def query() -> bytes:
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("bug")
        return json.dumps(fake.tree).encode()

    events = Events(_adapter(fake, query=query))
    await _next(events)
    await fake.subscribed.wait()
    await fake.focus(load("tree_xwayland"), FOCUS_XTERM)
    await _nothing_more(events)
    assert "crashed" in caplog.text
    await fake.focus(load("tree_xwayland"), FOCUS_XTERM)
    assert (await _next(events)).pid == XTERM
    await events.aclose()


async def test_garbage_on_the_socket_means_reconnect(fake):
    events = Events(_adapter(fake))
    await _next(events)
    await fake.subscribed.wait()
    fake.subscribed.clear()
    fake.tree = load("tree_xwayland")
    await fake.send_raw(b"GARBAGE GARBAGE GARBAGE")
    assert (await _next(events)).pid == XTERM  # re-read on reconnect
    await fake.subscribed.wait()
    assert len(fake.subscriptions) == 2
    await events.aclose()


async def test_reconnects_when_the_socket_drops(fake):
    sleeps: list[float] = []

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        await asyncio.sleep(0)

    events = Events(_adapter(fake, sleep=record_sleep))
    await _next(events)
    await fake.subscribed.wait()
    fake.tree = load("tree_xwayland")  # focus moves while we are disconnected
    await fake.drop_clients()
    assert (await _next(events)).pid == XTERM  # on reconnect the adapter re-reads the tree
    await fake.subscribed.wait()
    assert len(fake.subscriptions) == 2
    assert sleeps  # it backed off before reconnecting
    await fake.focus(load("tree_window"), FOCUS_BETA)
    assert (await _next(events)).pid == BETA
    await events.aclose()


async def test_reconnect_does_not_repeat_an_unchanged_focus(fake):
    events = Events(_adapter(fake))
    await _next(events)
    await fake.subscribed.wait()
    await fake.drop_clients()
    await fake.subscribed.wait()  # reconnected
    await _nothing_more(events)
    await events.aclose()


async def test_gives_up_quietly_when_sway_is_gone(fake, caplog):
    sleeps: list[float] = []

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    events = Events(_adapter(fake, sleep=record_sleep, max_retries=3))
    await _next(events)
    await fake.subscribed.wait()
    await fake.kill()
    assert await asyncio.wait_for(events.queue.get(), WAIT) is None  # ended, didn't raise
    assert len(sleeps) == 3
    assert sleeps == sorted(sleeps) and sleeps[0] < sleeps[-1]  # backoff grows
    assert "giving up" in caplog.text


async def test_a_refused_subscription_counts_as_a_failed_try(fake, caplog):
    fake.subscribe_reply = {"success": False}
    adapter = _adapter(fake, max_retries=2)
    assert [item async for item in adapter.events()] == []
    assert len(fake.subscriptions) == 3
    assert "giving up" in caplog.text


async def test_missing_socket_from_the_start_ends_without_raising(short_dir):
    adapter = SwayAdapter(short_dir / "nope.sock", sleep=_no_sleep, max_retries=2)
    assert [item async for item in adapter.events()] == []


async def test_sway_restarting_on_a_new_socket_is_found_through_swaysock(short_dir):
    """Each reconnect re-reads SWAYSOCK: a restarted Sway listens on a new path."""
    first = FakeSway(short_dir / "sway-ipc.1000.1.sock", load("tree_window"))
    await first.start()
    env = {"SWAYSOCK": str(first.path)}
    events = Events(SwayAdapter(first.path, env=env, debounce=DEBOUNCE, sleep=_no_sleep))
    assert (await _next(events)).pid == BETA
    await first.subscribed.wait()
    second = FakeSway(short_dir / "sway-ipc.1000.2.sock", load("tree_xwayland"))
    await second.start()
    env["SWAYSOCK"] = str(second.path)
    await first.kill()
    assert (await _next(events)).pid == XTERM
    assert second.subscriptions == [["window", "workspace"]]
    await events.aclose()
    assert second.server is not None
    second.server.close()
    await second.drop_clients()


async def test_backoff_is_capped():
    delays = [SwayAdapter.backoff(n) for n in range(1, 20)]
    assert delays[0] == hyprland.RECONNECT_MIN_S
    assert max(delays) == hyprland.RECONNECT_MAX_S
    assert delays == sorted(delays)


async def test_ipc_request_reads_the_matching_reply(fake):
    reply = await sway.ipc_request(fake.path, GET_VERSION)
    assert is_sway(parse_json(reply))


async def test_ipc_request_fails_cleanly(fake, short_dir):
    with pytest.raises(SwayError):
        await sway.ipc_request(short_dir / "nope.sock", GET_TREE)
    fake.tree_reply = b"x" * 2000
    with pytest.raises(SwayError):
        await sway.ipc_request(fake.path, GET_TREE, max_payload=1000)


async def test_ipc_request_times_out(short_dir):
    async def silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read()

    server = await asyncio.start_unix_server(silent, path=str(short_dir / "mute.sock"))
    with pytest.raises(SwayError):
        await sway.ipc_request(short_dir / "mute.sock", GET_TREE, timeout=0.05)
    server.close()


# --- detect() ---------------------------------------------------------------------------------


class SyncSway:
    """A stand-in for detect(), which asks GET_VERSION synchronously: a thread answers it."""

    def __init__(self, path: Path, version: Any) -> None:
        self.path = path
        self.reply = frame(GET_VERSION, json.dumps(version).encode())
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(str(path))
        self.sock.listen()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                data = conn.recv(HEADER.size)
                if data[:6] == b"i3-ipc":
                    conn.sendall(self.reply)

    def close(self) -> None:
        self.sock.close()


@pytest.fixture
def sync_sway(short_dir) -> Iterator[Callable[[Any], SyncSway]]:
    servers: list[SyncSway] = []

    def make(version: Any, name: str = "sway-ipc.1000.42.sock") -> SyncSway:
        servers.append(SyncSway(short_dir / name, version))
        return servers[-1]

    yield make
    for server in servers:
        server.close()


def test_detect_finds_a_sway_socket(sync_sway):
    server = sync_sway(load("version"))
    adapter = sway.detect({"SWAYSOCK": str(server.path)})
    assert isinstance(adapter, SwayAdapter)
    assert isinstance(adapter, FocusAdapter)
    assert adapter.socket_path == server.path
    assert adapter.name == "sway"


def test_detect_none_without_swaysock():
    assert sway.detect({}) is None
    assert sway.detect({"SWAYSOCK": ""}) is None


def test_detect_none_when_the_socket_is_missing(short_dir):
    assert sway.detect({"SWAYSOCK": str(short_dir / "gone.sock")}) is None


def test_detect_none_when_swaysock_is_not_a_socket(short_dir):
    (short_dir / "file.sock").write_text("not a socket")
    assert sway.detect({"SWAYSOCK": str(short_dir / "file.sock")}) is None
    assert sway.detect({"SWAYSOCK": str(short_dir)}) is None  # a directory


def test_detect_none_for_a_stale_socket_nobody_listens_on(short_dir):
    path = short_dir / "stale.sock"
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(str(path))
    sock.close()  # bound, never listened on: what a crashed Sway leaves behind
    assert sway.detect({"SWAYSOCK": str(path)}) is None


def test_detect_none_when_the_socket_answers_as_i3(sync_sway):
    server = sync_sway(load("i3_version"))
    assert sway.detect({"SWAYSOCK": str(server.path)}) is None
    server2 = sync_sway({**load("version"), "variant": "i3"}, name="v.sock")
    assert sway.detect({"SWAYSOCK": str(server2.path)}) is None


def test_detect_none_under_i3_even_with_i3sock(sync_sway):
    """i3's IPC tree carries no pids: i3 is the X11 adapter's (EWMH), never this one."""
    server = sync_sway(load("i3_version"))
    assert sway.detect({"I3SOCK": str(server.path), "DISPLAY": ":1"}) is None
    # Even a Sway-answering socket named only by I3SOCK isn't claimed.
    other = sync_sway(load("version"), name="s.sock")
    assert sway.detect({"I3SOCK": str(other.path)}) is None


def test_detect_none_when_get_version_times_out(short_dir):
    path = short_dir / "mute.sock"
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(str(path))
    sock.listen()  # accepts (in the backlog) but never answers
    try:
        assert sway.detect({"SWAYSOCK": str(path)}, timeout=0.05) is None
    finally:
        sock.close()


def test_detect_none_when_get_version_is_garbage(sync_sway):
    server = sync_sway("not an object")
    assert sway.detect({"SWAYSOCK": str(server.path)}) is None


def test_detect_none_with_nothing_set():
    assert sway.detect({"XDG_RUNTIME_DIR": "/run/user/1000"}) is None


def test_base_detect_picks_sway_on_a_sway_desktop(monkeypatch, sync_sway):
    server = sync_sway(load("version"))
    for var in ("HYPRLAND_INSTANCE_SIGNATURE", "I3SOCK", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("SWAYSOCK", str(server.path))
    monkeypatch.setenv("DISPLAY", ":0")  # Sway's XWayland: still Sway, asked before X11
    adapter = base.detect()
    assert isinstance(adapter, SwayAdapter)
    assert adapter.socket_path == server.path


def test_base_detect_asks_hyprland_before_sway(monkeypatch, sync_sway, short_dir):
    """A Sway nested in Hyprland (both variables set): the outer desktop is the user's."""
    server = sync_sway(load("version"))
    sig = "abc_1_2"
    sock_dir = short_dir / "hypr" / sig
    sock_dir.mkdir(parents=True)
    hypr = socket.socket(socket.AF_UNIX)
    hypr.bind(str(sock_dir / ".socket2.sock"))
    hypr.close()
    monkeypatch.setenv("HYPRLAND_INSTANCE_SIGNATURE", sig)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(short_dir))
    monkeypatch.setenv("SWAYSOCK", str(server.path))
    monkeypatch.setattr(hyprland.shutil, "which", lambda name: f"/usr/bin/{name}")
    assert isinstance(base.detect(), hyprland.HyprlandAdapter)


def test_base_detect_none_when_swaysock_is_stale(monkeypatch, short_dir):
    monkeypatch.delenv("HYPRLAND_INSTANCE_SIGNATURE", raising=False)
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.setenv("SWAYSOCK", str(short_dir / "gone.sock"))
    assert not isinstance(base.detect(), SwayAdapter)


# --- python -m warden.adapters.sway ----------------------------------------------------------


def test_main_exits_nonzero_off_sway(monkeypatch, capsys):
    monkeypatch.setattr(sway, "detect", lambda env=None, **kw: None)
    assert sway.main([]) == 1
    assert "Sway" in capsys.readouterr().err


def test_main_prints_events(monkeypatch, capsys):
    class Stub(FocusAdapter):
        name = "stub"
        socket_path = Path("/run/stub.sock")

        async def events(self):
            yield FocusEvent(pid=None, title=None, ts=0.0)
            yield FocusEvent(pid=1, title="one", ts=1.0)

    monkeypatch.setattr(sway, "detect", lambda env=None, **kw: Stub())
    assert sway.main([]) == 0
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 2 and "pid=-" in out[0] and "'one'" in out[1]


def test_recorded_fixtures_hold_nothing_private():
    for path in FIXTURES.iterdir():
        text = path.read_text()
        assert "@" not in text.replace("i3-ipc", ""), path  # no user@host terminal titles
        assert "/home/" not in text, path
