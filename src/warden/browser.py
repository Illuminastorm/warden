"""WebSocket server for the browser extension (BUILD_PLAN Chunk 10).

The Chromium extension in ``extension/`` reports the active tab (domain, path and title
only; never the query string, fragment or page content) and Warden can send a tab to the
extension's ``blocked.html``, which shows the task name.

Security:

- The server binds to ``127.0.0.1`` only (the host is not configurable).
- A connection whose ``Origin`` header is present and isn't ``chrome-extension://...`` is
  refused at the handshake (403), so a web page can't talk to Warden. Clients that send no
  Origin (not a browser) are allowed but still need the token.
- The first message must be ``{"type": "hello", "token": ...}`` within a few seconds; a
  wrong token (compared in constant time) closes the connection with 1008.
- Everything the extension sends is untrusted: domains are checked, paths lose any query
  string or fragment again here, titles lose control characters, and all are capped in
  length. A malformed message is logged (without its content) and dropped.

How the token reaches the extension: ``[browser] token`` in the config, or, when that is
empty (the default), a random token generated once into ``browser-token`` next to the
config file (mode 0600). ``python -m warden.browser --show-token`` prints it; the user pastes
it into the extension's options page, which keeps it in ``chrome.storage.local``.

Protocol (JSON text frames):

- extension -> server: ``hello {token}``, ``tab {tab_id, domain, path, title, focused, audible}``,
  ``ping`` (every 20 s, which also keeps the MV3 service worker awake).
  ``domain == ""`` means a browser-internal page (new tab, settings, blocked.html).
- server -> extension: ``hello_ok``, ``pong``, ``redirect {tab_id, task}``.

The daemon (Chunk 6) runs a ``BrowserServer`` and reads ``events()``; ``redirect_tab`` is
the transport only: inside Warden it is called by ``warden.actuators``, which owns the
``dry_run`` gate.

Checkpoint B (by hand)::

    uv run python -m warden.browser --show-token     # copy the token
    # chrome://extensions -> Developer mode -> Load unpacked -> <repo>/extension
    # extension "Details" -> "Extension options": paste the token, Save
    uv run python -m warden.browser                  # switch tabs; lines appear live
    # type "r" + Enter: dry-run only says what it would do. To really redirect, run with
    # a config that has dry_run = false:  --config /path/to/live.toml
"""

import argparse
import asyncio
import contextlib
import hmac
import json
import logging
import os
import re
import secrets
import sys
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import TracebackType
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

from warden.config import BrowserConfig, Config, default_config_path, load_config
from warden.models import Action, BrowserTab

logger = logging.getLogger(__name__)

HOST = "127.0.0.1"
MAX_MESSAGE_BYTES = 16 * 1024
MAX_DOMAIN = 253
MAX_PATH = 512
MAX_TITLE = 300
MAX_TASK = 200
MAX_CLIENTS = 8
MAX_QUEUED = 256
HELLO_TIMEOUT_S = 5.0
EXTENSION_ORIGIN_PREFIX = "chrome-extension://"

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
# A hostname (letters, digits, dots, hyphens; punycode for IDNs) or a bracketed IPv6 address.
_DOMAIN = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?|\[[0-9a-f:.]+\]")


# --- stripping untrusted fields -------------------------------------------------------------
# warden.redact (Chunk 4) is still a stub on this branch, so the stripping lives here.


def clean_path(raw: str) -> str | None:
    """The URL path without query string, fragment or control characters, capped in length.
    ``None`` when it isn't a path (a full URL, a relative path)."""
    path = _CONTROL.sub("", re.split(r"[?#]", raw, maxsplit=1)[0])
    if path and not path.startswith("/"):
        return None
    return path[:MAX_PATH]


def clean_domain(raw: str) -> str | None:
    """The lower-cased hostname without a trailing dot; ``""`` stays ``""`` (a browser page).
    ``None`` when it isn't a plain hostname."""
    domain = raw.lower().removesuffix(".")
    if domain == "":
        return ""
    if len(domain) > MAX_DOMAIN or not _DOMAIN.fullmatch(domain):
        return None
    return domain


def clean_title(raw: str) -> str:
    """The tab title without control characters, trimmed and capped in length."""
    return _CONTROL.sub("", raw).strip()[:MAX_TITLE]


# --- messages from the extension ------------------------------------------------------------


class _Msg(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class _Hello(_Msg):
    type: Literal["hello"]
    token: str


class _Ping(_Msg):
    type: Literal["ping"]


class _Tab(_Msg):
    type: Literal["tab"]
    tab_id: int = Field(ge=0)
    domain: str
    path: str
    title: str
    focused: bool
    audible: bool = False  # an older extension doesn't say


_Inbound = TypeAdapter(Annotated[_Hello | _Ping | _Tab, Field(discriminator="type")])


def _parse(raw: str | bytes) -> _Hello | _Ping | _Tab | None:
    """The message, or ``None`` (logged without its untrusted content) when malformed."""
    if isinstance(raw, bytes):
        logger.warning("dropped binary message")
        return None
    try:
        return _Inbound.validate_python(json.loads(raw))
    except json.JSONDecodeError:
        logger.warning("dropped malformed message: not JSON")
    except ValidationError as e:
        fields = sorted({".".join(str(p) for p in err["loc"]) or "message" for err in e.errors()})
        logger.warning("dropped malformed message: bad %s", ", ".join(fields))
    return None


# --- the server -----------------------------------------------------------------------------


class BrowserServer:
    """The extension's WebSocket server. Use as ``async with BrowserServer(token) as srv``
    and read ``srv.events()``. ``port=0`` picks a free port (see ``.port``)."""

    def __init__(
        self,
        token: str,
        *,
        port: int = 8765,
        hello_timeout_s: float = HELLO_TIMEOUT_S,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not token:
            raise ValueError("BrowserServer needs a non-empty token")
        self._token = token.encode()
        self._port = port
        self._hello_timeout_s = hello_timeout_s
        self._clock = clock
        self._server: Server | None = None
        self._clients: set[ServerConnection] = set()
        self._tab_owner: dict[int, ServerConnection] = {}
        self._queue: asyncio.Queue[BrowserTab] = asyncio.Queue(maxsize=MAX_QUEUED)
        self.latest: BrowserTab | None = None

    async def start(self) -> None:
        self._server = await serve(
            self._handle,
            HOST,
            self._port,
            process_request=self._check_origin,
            max_size=MAX_MESSAGE_BYTES,
            compression=None,
        )

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    @property
    def sockets(self) -> list:  # list[socket.socket]
        return list(self._server.sockets) if self._server else []

    @property
    def port(self) -> int:
        return self.sockets[0].getsockname()[1]

    @property
    def connected(self) -> int:
        """How many extensions are connected and authenticated."""
        return len(self._clients)

    async def events(self) -> AsyncIterator[BrowserTab]:
        """Tab reports as they arrive. If nobody reads, the oldest are dropped."""
        while True:
            yield await self._queue.get()

    async def redirect_tab(self, tab_id: int, task: str) -> bool:
        """Ask the extension that reported ``tab_id`` to show ``blocked.html`` with ``task``.

        Transport only: no ``dry_run`` check here (``warden.actuators`` owns that). Returns
        whether the message went out; a tab no connected extension reported is never sent.
        """
        ws = self._tab_owner.get(tab_id)
        if ws is None or ws not in self._clients:
            return False
        msg = {"type": "redirect", "tab_id": tab_id, "task": task[:MAX_TASK]}
        try:
            await ws.send(json.dumps(msg))
        except ConnectionClosed:
            return False
        return True

    async def send_action(self, action: Action, task: str) -> bool:
        """``redirect_tab`` for an ``Action(kind="redirect_tab", tab_id=...)``."""
        if action.kind != "redirect_tab" or action.tab_id is None:
            raise ValueError(f"not a redirect_tab action with a tab_id: {action.kind}")
        return await self.redirect_tab(action.tab_id, task)

    # -- internals --

    def _check_origin(self, connection: ServerConnection, request: Request) -> Response | None:
        origin = request.headers.get("Origin")
        if origin is not None and not origin.startswith(EXTENSION_ORIGIN_PREFIX):
            logger.warning("refused a connection from a non-extension origin")
            return connection.respond(403, "Forbidden\n")
        return None

    async def _handle(self, ws: ServerConnection) -> None:
        try:
            if not await self._authenticate(ws):
                return
            self._clients.add(ws)
            await ws.send(json.dumps({"type": "hello_ok"}))
            async for raw in ws:
                await self._on_message(ws, raw)
        except ConnectionClosed:
            pass
        except Exception:  # never let one connection take the server down
            logger.exception("browser connection failed")
        finally:
            self._clients.discard(ws)
            for tab_id in [t for t, owner in self._tab_owner.items() if owner is ws]:
                del self._tab_owner[tab_id]

    async def _authenticate(self, ws: ServerConnection) -> bool:
        try:
            raw = await asyncio.wait_for(ws.recv(), self._hello_timeout_s)
        except TimeoutError:
            logger.warning("closed a connection that sent no hello")
            await ws.close(1008, "hello expected")
            return False
        msg = _parse(raw)
        if not isinstance(msg, _Hello) or not hmac.compare_digest(msg.token.encode(), self._token):
            logger.warning("rejected a connection: missing or wrong token")
            await ws.close(1008, "unauthorized")
            return False
        if len(self._clients) >= MAX_CLIENTS:
            logger.warning("refused a connection: %d extensions already connected", MAX_CLIENTS)
            await ws.close(1013, "too many connections")
            return False
        return True

    async def _on_message(self, ws: ServerConnection, raw: str | bytes) -> None:
        msg = _parse(raw)
        if isinstance(msg, _Ping):
            await ws.send(json.dumps({"type": "pong"}))
        elif isinstance(msg, _Tab):
            domain, path = clean_domain(msg.domain), clean_path(msg.path)
            if domain is None or path is None:
                logger.warning("dropped malformed message: bad domain or path")
                return
            tab = BrowserTab(
                ts=self._clock(),
                domain=domain,
                path=path,
                title=clean_title(msg.title),
                tab_id=msg.tab_id,
                focused=msg.focused,
                audible=msg.audible,
            )
            self._tab_owner[tab.tab_id] = ws
            self.latest = tab
            if self._queue.full():
                self._queue.get_nowait()
            self._queue.put_nowait(tab)
        elif isinstance(msg, _Hello):
            logger.warning("dropped a second hello")


# --- the token ------------------------------------------------------------------------------


def default_token_path() -> Path:
    """``browser-token`` next to the config file."""
    return default_config_path().parent / "browser-token"


def resolve_token(cfg: BrowserConfig, path: Path | None = None) -> str:
    """``cfg.token`` if set; otherwise the token in ``path`` (``default_token_path()``),
    generated there with mode 0600 the first time."""
    if cfg.token:
        return cfg.token
    path = default_token_path() if path is None else path
    try:
        token = path.read_text().strip()
    except FileNotFoundError:
        path.parent.mkdir(parents=True, exist_ok=True)
        token = secrets.token_urlsafe(32)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(token + "\n")
        return token
    if len(token) < 16:
        raise ValueError(f"{path}: token too short; delete the file to generate a new one")
    return token


# --- python -m warden.browser ---------------------------------------------------------------


def format_tab(tab: BrowserTab) -> str:
    when = time.strftime("%H:%M:%S", time.localtime(tab.ts))
    where = f"{tab.domain}{tab.path}" if tab.domain else "(browser page)"
    state = "focused" if tab.focused else "       "
    return f"{when}  tab {tab.tab_id:<6} {state}  {where}  {tab.title!r}"


async def handle_command(line: str, server: BrowserServer, cfg: Config, task: str) -> str:
    """One stdin command: ``r`` / ``redirect [TAB_ID]`` (default: the latest tab)."""
    words = line.split()
    if not words:
        return ""
    if words[0] not in ("r", "redirect") or len(words) > 2:
        return "commands: r | redirect [TAB_ID]"
    if len(words) == 2:
        if not words[1].isdigit():
            return f"not a tab id: {words[1]!r}"
        tab_id = int(words[1])
    elif server.latest is None:
        return "no tab reported yet"
    else:
        tab_id = server.latest.tab_id
    if cfg.dry_run:
        return f"dry-run: would send tab {tab_id} to blocked.html (set dry_run = false to do it)"
    if await server.redirect_tab(tab_id, task):
        return f"sent tab {tab_id} to blocked.html"
    return f"tab {tab_id} is not known to a connected extension"


async def _run(cfg: Config, task: str) -> None:
    token = resolve_token(cfg.browser)
    async with BrowserServer(token, port=cfg.browser.port) as server:
        print(f"listening on ws://{HOST}:{server.port}/ (dry_run={cfg.dry_run})", flush=True)
        print("switch tabs to see events; type 'r' + Enter to redirect the latest tab", flush=True)

        # A reader callback, not a thread: a thread blocked in readline() would hang Ctrl-C.
        loop = asyncio.get_running_loop()
        lines: asyncio.Queue[str] = asyncio.Queue()
        stdin = sys.stdin.fileno()

        def on_stdin() -> None:
            line = sys.stdin.readline()
            if not line:  # EOF: stop listening for commands, keep printing events
                loop.remove_reader(stdin)
            lines.put_nowait(line)

        async def commands() -> None:
            while line := await lines.get():
                if out := await handle_command(line, server, cfg, task):
                    print(out, flush=True)

        try:
            loop.add_reader(stdin, on_stdin)
        except OSError:  # stdin is a regular file or /dev/null: no commands, events only
            stdin = -1
        cmd_task = asyncio.create_task(commands())
        try:
            async for tab in server.events():
                print(format_tab(tab), flush=True)
        finally:
            if stdin >= 0:
                loop.remove_reader(stdin)
            cmd_task.cancel()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="python -m warden.browser",
        description="Run the browser-extension server and print tab events live.",
    )
    parser.add_argument("--config", type=Path, help="config file (default: the usual one)")
    parser.add_argument("--task", default="Warden test", help="task name for blocked.html")
    parser.add_argument("--show-token", action="store_true", help="print the token and exit")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    cfg = load_config(args.config)
    if args.show_token:
        print(resolve_token(cfg.browser))
        return
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_run(cfg, args.task))


if __name__ == "__main__":
    main()
