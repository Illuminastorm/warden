"""JSON-lines control socket at ``$XDG_RUNTIME_DIR/warden.sock`` (Chunk 6).

The daemon serves it; the ``warden`` command line talks to it. Each request is one JSON
object on one line with a ``"cmd"`` key (``{"cmd": "start", "task": "…", "minutes": 45}``)
and gets one JSON object back on one line, with ``"ok"`` true, or false and an ``"error"``.
A connection may carry any number of requests, one after another.

Only the user can talk to it: the socket is mode 0600 inside the user's runtime directory
(itself 0700), and the server also checks each connection's peer UID (``SO_PEERCRED``).
A bad request gets an error reply and the connection stays open; a line over ``MAX_LINE``
bytes gets an error and the connection is closed; a handler that raises gets
``"internal error"`` (logged with its traceback), never a dead daemon.

Starting a server where a socket file already exists: if a daemon answers there, that's
an error ("already running"); a dead socket file is replaced; anything that isn't a socket
is left alone and is an error.
"""

import asyncio
import contextlib
import json
import logging
import os
import socket
import stat
import struct
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

MAX_LINE = 64 * 1024  # bytes in one request
MAX_REPLY = 1024 * 1024  # bytes in one reply
TIMEOUT_S = 5.0
_PEERCRED = struct.Struct("3i")  # pid, uid, gid

type Handler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


class ControlError(Exception):
    """The control socket can't be served or the daemon gave no usable answer."""


class NotRunning(ControlError):
    """No daemon is listening on the socket."""


def default_socket_path() -> Path:
    """``$XDG_RUNTIME_DIR/warden.sock``, or ``/run/user/<uid>/warden.sock`` when the
    variable is unset or relative."""
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", ""))
    if not runtime.is_absolute():
        runtime = Path(f"/run/user/{os.getuid()}")
    return runtime / "warden.sock"


class ControlServer:
    """Serves ``handler`` on a Unix socket at ``path``; see the module docstring."""

    def __init__(self, path: Path, handler: Handler, *, uid: int | None = None) -> None:
        self.path = Path(path)
        self._handler = handler
        self._uid = os.getuid() if uid is None else uid
        self._server: asyncio.Server | None = None
        self._inode: int | None = None
        self._clients: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        with contextlib.suppress(FileNotFoundError):
            mode = self.path.lstat().st_mode
            if not stat.S_ISSOCK(mode):
                raise ControlError(f"{self.path} exists and is not a socket; not touching it")
            if await _alive(self.path):
                raise ControlError(f"{self.path}: another warden daemon is already running")
            self.path.unlink()
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._server = await asyncio.start_unix_server(
                self._client, path=str(self.path), limit=MAX_LINE
            )
        except OSError as e:
            raise ControlError(f"can't listen on {self.path}: {e}") from e
        os.chmod(self.path, 0o600)
        self._inode = self.path.stat().st_ino

    async def close(self) -> None:
        if self._server is None:
            return
        self._server.close()
        for task in list(self._clients):
            task.cancel()
        await asyncio.gather(*self._clients, return_exceptions=True)
        await self._server.wait_closed()
        self._server = None
        with contextlib.suppress(FileNotFoundError):
            if self.path.stat().st_ino == self._inode:  # never remove a newer daemon's socket
                self.path.unlink()

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._clients.add(task)
        try:
            if not self._peer_allowed(writer):
                log.warning("refused a control connection from another user")
                return
            while True:
                try:
                    line = await reader.readline()
                except ValueError:  # over MAX_LINE: asyncio has already discarded it
                    await _reply(writer, {"ok": False, "error": "request too long"})
                    return
                if not line:
                    return
                await _reply(writer, await self._answer(line))
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self._clients.discard(task)
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _answer(self, line: bytes) -> dict[str, Any]:
        try:
            req = json.loads(line)
        except ValueError:
            return {"ok": False, "error": "not JSON"}
        if not isinstance(req, dict) or not isinstance(req.get("cmd"), str):
            return {"ok": False, "error": 'a request is a JSON object with a "cmd" string'}
        try:
            return await self._handler(req)
        except Exception:
            log.exception("control command %r failed", req["cmd"][:40])
            return {"ok": False, "error": "internal error"}

    def _peer_allowed(self, writer: asyncio.StreamWriter) -> bool:
        sock = writer.get_extra_info("socket")
        try:
            raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _PEERCRED.size)
        except (OSError, AttributeError):
            return False
        _pid, uid, _gid = _PEERCRED.unpack(raw)
        return uid == self._uid


async def _reply(writer: asyncio.StreamWriter, reply: dict[str, Any]) -> None:
    writer.write(json.dumps(reply).encode() + b"\n")
    await writer.drain()


async def _alive(path: Path) -> bool:
    try:
        _reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(str(path)), 1.0)
    except (OSError, TimeoutError):
        return False
    writer.close()
    return True


def request(
    cmd: str, *, path: Path | None = None, timeout: float = TIMEOUT_S, **args: Any
) -> dict[str, Any]:
    """Send one command to the daemon and return its reply (blocking; for the CLI).

    Raises ``NotRunning`` when no daemon listens at ``path`` (default:
    ``default_socket_path()``), and ``ControlError`` when it doesn't answer in time or
    answers with something that isn't a JSON object.
    """
    path = default_socket_path() if path is None else Path(path)
    message = json.dumps({"cmd": cmd, **args}).encode() + b"\n"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        try:
            sock.connect(str(path))
        except (FileNotFoundError, ConnectionRefusedError) as e:
            raise NotRunning(f"no warden daemon at {path}") from e
        except OSError as e:
            raise ControlError(f"can't reach the warden daemon at {path}: {e}") from e
        buf = b""
        try:
            sock.sendall(message)
            while not buf.endswith(b"\n"):
                chunk = sock.recv(65536)
                if not chunk:
                    raise ControlError("the warden daemon hung up without answering")
                buf += chunk
                if len(buf) > MAX_REPLY:
                    raise ControlError("the warden daemon's reply is too long")
        except TimeoutError as e:
            raise ControlError(f"the warden daemon did not answer within {timeout:g} s") from e
        except OSError as e:
            raise ControlError(f"lost the warden daemon: {e}") from e
    try:
        reply = json.loads(buf)
    except ValueError as e:
        raise ControlError("the warden daemon's reply is not JSON") from e
    if not isinstance(reply, dict):
        raise ControlError("the warden daemon's reply is not a JSON object")
    return reply
