"""The JSON-lines control socket (Chunk 6), on a real Unix socket in a short temp dir."""

import asyncio
import json
import os
import shutil
import socket
import stat
import tempfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

from warden import control
from warden.control import ControlError, ControlServer, NotRunning, request


@pytest.fixture
def short_dir() -> Iterator[Path]:
    """Unix socket paths are capped at ~108 bytes; pytest's tmp_path can be longer."""
    path = Path(tempfile.mkdtemp(prefix="wc-"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


async def echo(req: dict) -> dict:
    if req["cmd"] == "boom":
        raise RuntimeError("handler bug")
    return {"ok": True, "echo": req}


@pytest.fixture
async def server(short_dir) -> AsyncIterator[ControlServer]:
    srv = ControlServer(short_dir / "warden.sock", echo)
    await srv.start()
    yield srv
    await srv.close()


async def ask(path: Path, *lines: bytes) -> list[dict]:
    """Send raw lines on one connection; read one reply per line."""
    reader, writer = await asyncio.open_unix_connection(str(path))
    replies = []
    try:
        for line in lines:
            writer.write(line)
            await writer.drain()
            replies.append(json.loads(await asyncio.wait_for(reader.readline(), 2)))
    finally:
        writer.close()
    return replies


async def test_one_connection_carries_many_requests(server):
    replies = await ask(server.path, b'{"cmd": "ping"}\n', b'{"cmd": "status", "x": 1}\n')
    assert replies == [
        {"ok": True, "echo": {"cmd": "ping"}},
        {"ok": True, "echo": {"cmd": "status", "x": 1}},
    ]


@pytest.mark.parametrize(
    "line",
    [b"not json\n", b"[1, 2]\n", b'{"nocmd": 1}\n', b'{"cmd": 5}\n', b'"ping"\n'],
)
async def test_a_bad_request_gets_an_error_and_the_connection_stays(server, line):
    replies = await ask(server.path, line, b'{"cmd": "ping"}\n')
    assert replies[0]["ok"] is False
    assert "error" in replies[0]
    assert replies[1]["ok"] is True


async def test_a_handler_bug_is_an_error_reply_not_a_crash(server, caplog):
    replies = await ask(server.path, b'{"cmd": "boom"}\n', b'{"cmd": "ping"}\n')
    assert replies[0] == {"ok": False, "error": "internal error"}
    assert replies[1]["ok"] is True
    assert "handler bug" in caplog.text


async def test_an_overlong_line_is_refused(server):
    reader, writer = await asyncio.open_unix_connection(str(server.path))
    writer.write(b'{"cmd": "' + b"x" * (control.MAX_LINE + 10) + b'"}\n')
    await writer.drain()
    reply = json.loads(await asyncio.wait_for(reader.readline(), 2))
    assert reply["ok"] is False
    assert await asyncio.wait_for(reader.read(), 2) == b""  # then hung up
    writer.close()


async def test_the_socket_is_private(server):
    mode = stat.S_IMODE(server.path.stat().st_mode)
    assert mode == 0o600


async def test_close_removes_the_socket(short_dir):
    srv = ControlServer(short_dir / "warden.sock", echo)
    await srv.start()
    await srv.close()
    assert not srv.path.exists()


async def test_a_stale_socket_file_is_replaced(short_dir):
    path = short_dir / "warden.sock"
    dead = socket.socket(socket.AF_UNIX)
    dead.bind(str(path))
    dead.close()  # the file stays, nobody listens
    srv = ControlServer(path, echo)
    await srv.start()
    try:
        assert (await ask(path, b'{"cmd": "ping"}\n'))[0]["ok"] is True
    finally:
        await srv.close()


async def test_a_second_daemon_on_a_live_socket_is_refused(server):
    other = ControlServer(server.path, echo)
    with pytest.raises(ControlError, match="already running"):
        await other.start()
    assert (await ask(server.path, b'{"cmd": "ping"}\n'))[0]["ok"] is True


async def test_a_regular_file_in_the_way_is_not_deleted(short_dir):
    path = short_dir / "warden.sock"
    path.write_text("mine")
    with pytest.raises(ControlError, match="not a socket"):
        await ControlServer(path, echo).start()
    assert path.read_text() == "mine"


async def test_an_unusable_path_is_a_control_error(short_dir):
    long = short_dir / ("x" * 120) / "warden.sock"  # past the ~108-byte AF_UNIX limit
    with pytest.raises(ControlError, match="can't listen"):
        await ControlServer(long, echo).start()


async def test_another_users_connection_is_refused(short_dir):
    srv = ControlServer(short_dir / "warden.sock", echo, uid=os.getuid() + 1)
    await srv.start()
    try:
        reader, writer = await asyncio.open_unix_connection(str(srv.path))
        writer.write(b'{"cmd": "ping"}\n')
        await writer.drain()
        try:
            got = await asyncio.wait_for(reader.read(), 2)
        except ConnectionResetError:  # closed with our request unread: a reset, not an EOF
            got = b""
        assert got == b""  # no reply, just hung up
        writer.close()
    finally:
        await srv.close()


# --- the blocking client the CLI uses ---------------------------------------------------------


async def test_request_round_trips(server):
    reply = await asyncio.to_thread(request, "start", path=server.path, task="t", minutes=5)
    assert reply == {"ok": True, "echo": {"cmd": "start", "task": "t", "minutes": 5}}


def test_request_without_a_daemon_is_not_running(short_dir):
    with pytest.raises(NotRunning):
        request("ping", path=short_dir / "warden.sock")


def test_request_to_a_dead_socket_is_not_running(short_dir):
    path = short_dir / "warden.sock"
    dead = socket.socket(socket.AF_UNIX)
    dead.bind(str(path))
    dead.close()
    with pytest.raises(NotRunning):
        request("ping", path=path)


async def test_request_times_out_on_a_silent_daemon(short_dir):
    async def hang(req: dict) -> dict:
        await asyncio.sleep(10)
        return {"ok": True}

    srv = ControlServer(short_dir / "warden.sock", hang)
    await srv.start()
    try:
        with pytest.raises(ControlError, match="did not answer"):
            await asyncio.to_thread(request, "ping", path=srv.path, timeout=0.2)
    finally:
        await srv.close()


def test_default_socket_path_is_in_the_runtime_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert control.default_socket_path() == tmp_path / "warden.sock"
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    assert control.default_socket_path() == Path(f"/run/user/{os.getuid()}/warden.sock")
