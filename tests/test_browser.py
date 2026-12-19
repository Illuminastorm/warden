"""The browser extension's WebSocket server, driven by a real websockets client on loopback."""

import asyncio
import json
import logging
import stat
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from warden import browser
from warden.browser import BrowserServer, clean_domain, clean_path, clean_title
from warden.config import BrowserConfig, Config
from warden.models import Action, BrowserTab

TOKEN = "test-token-0123456789abcdef"
EXT_ORIGIN = "chrome-extension://abcdefghijklmnopabcdefghijklmnop"
TIMEOUT = 2.0


@pytest.fixture
async def server() -> AsyncIterator[BrowserServer]:
    srv = BrowserServer(TOKEN, port=0, hello_timeout_s=0.3, clock=lambda: 1234.5)
    async with srv:
        yield srv


def url(srv: BrowserServer) -> str:
    return f"ws://127.0.0.1:{srv.port}/"


async def hello(ws: ClientConnection, token: str = TOKEN) -> dict:
    await ws.send(json.dumps({"type": "hello", "token": token}))
    return json.loads(await asyncio.wait_for(ws.recv(), TIMEOUT))


def tab_msg(**over: object) -> str:
    msg = {
        "type": "tab",
        "tab_id": 7,
        "domain": "en.wikipedia.org",
        "path": "/wiki/Physics",
        "title": "Physics - Wikipedia",
        "focused": True,
    }
    msg.update(over)
    return json.dumps(msg)


async def next_tab(srv: BrowserServer) -> BrowserTab:
    return await asyncio.wait_for(anext(srv.events()), TIMEOUT)


async def no_tab(srv: BrowserServer) -> None:
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(anext(srv.events()), 0.2)


async def closed_code(ws: ClientConnection) -> int | None:
    with pytest.raises(ConnectionClosed) as excinfo:
        while True:
            await asyncio.wait_for(ws.recv(), TIMEOUT)
    rcvd = excinfo.value.rcvd
    return rcvd.code if rcvd else None


# --- stripping untrusted fields -------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("/wiki/Physics", "/wiki/Physics"),
        ("/search?q=secret&token=abc", "/search"),
        ("/page#section", "/page"),
        ("/a?b#c", "/a"),
        ("/a#b?c", "/a"),
        ("", ""),
        ("/x\x00y\nz", "/xyz"),
    ],
)
def test_clean_path_strips_query_and_fragment(raw: str, clean: str) -> None:
    assert clean_path(raw) == clean


@pytest.mark.parametrize("raw", ["https://evil.example/x", "relative", "/" + "a" * 5000])
def test_clean_path_rejects_non_paths_and_huge_paths(raw: str) -> None:
    if len(raw) > 4096:
        assert clean_path(raw) is not None
        assert len(clean_path(raw) or "") <= browser.MAX_PATH
    else:
        assert clean_path(raw) is None


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("en.wikipedia.org", "en.wikipedia.org"),
        ("EXAMPLE.com.", "example.com"),
        ("xn--bcher-kva.example", "xn--bcher-kva.example"),
        ("127.0.0.1", "127.0.0.1"),
        ("[::1]", "[::1]"),
        ("", ""),
    ],
)
def test_clean_domain_accepts_hostnames(raw: str, clean: str) -> None:
    assert clean_domain(raw) == clean


@pytest.mark.parametrize(
    "raw",
    ["evil.com/path", "a b.com", "user@host.com", "host.com?q=1", "x" * 300, "ignore<script>"],
)
def test_clean_domain_rejects_anything_else(raw: str) -> None:
    assert clean_domain(raw) is None


def test_clean_title_drops_control_chars_and_truncates() -> None:
    assert clean_title("  Inbox\x00 (3)\n - Mail \x1b[31m ") == "Inbox (3) - Mail [31m"
    assert len(clean_title("t" * 5000)) == browser.MAX_TITLE


# --- the server -----------------------------------------------------------------------------


async def test_binds_loopback_only(server: BrowserServer) -> None:
    hosts = {sock.getsockname()[0] for sock in server.sockets}
    assert hosts == {"127.0.0.1"}


def test_empty_token_is_refused() -> None:
    with pytest.raises(ValueError, match="token"):
        BrowserServer("", port=0)


async def test_tab_event_becomes_browser_tab_without_query(server: BrowserServer) -> None:
    async with connect(url(server), origin=EXT_ORIGIN) as ws:
        assert await hello(ws) == {"type": "hello_ok"}
        await ws.send(tab_msg(path="/wiki/Physics?utm_source=x#History", domain="EN.Wikipedia.org"))
        tab = await next_tab(server)
    assert tab == BrowserTab(
        ts=1234.5,
        domain="en.wikipedia.org",
        path="/wiki/Physics",
        title="Physics - Wikipedia",
        tab_id=7,
        focused=True,
    )
    assert server.latest == tab


async def test_client_without_origin_is_allowed(server: BrowserServer) -> None:
    async with connect(url(server)) as ws:
        assert await hello(ws) == {"type": "hello_ok"}


@pytest.mark.parametrize("origin", ["https://evil.example", "null", "http://127.0.0.1:8765"])
async def test_web_page_origins_are_refused_at_handshake(
    server: BrowserServer, origin: str
) -> None:
    with pytest.raises(InvalidStatus) as excinfo:
        async with connect(url(server), origin=origin):  # type: ignore[arg-type]
            pass
    assert excinfo.value.response.status_code == 403


async def test_wrong_token_is_closed_with_policy_violation(server: BrowserServer) -> None:
    async with connect(url(server), origin=EXT_ORIGIN) as ws:
        await ws.send(json.dumps({"type": "hello", "token": "wrong-token-0123456789"}))
        assert await closed_code(ws) == 1008
    assert server.connected == 0


async def test_tab_before_hello_is_closed(server: BrowserServer) -> None:
    async with connect(url(server), origin=EXT_ORIGIN) as ws:
        await ws.send(tab_msg())
        assert await closed_code(ws) == 1008
    await no_tab(server)


async def test_silent_client_is_closed_after_hello_timeout(server: BrowserServer) -> None:
    async with connect(url(server), origin=EXT_ORIGIN) as ws:
        assert await closed_code(ws) == 1008


@pytest.mark.parametrize(
    "bad",
    [
        "not json",
        "[1, 2]",
        json.dumps({"type": "launch_missiles"}),
        tab_msg(tab_id="7"),
        tab_msg(tab_id=-1),
        tab_msg(focused="yes"),
        tab_msg(domain="evil.com/../x"),
        tab_msg(path="https://evil.example/?q=1"),
        tab_msg(extra="field"),
        json.dumps({"type": "tab"}),
    ],
)
async def test_malformed_messages_are_dropped_and_logged(
    server: BrowserServer, bad: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="warden.browser")
    async with connect(url(server), origin=EXT_ORIGIN) as ws:
        await hello(ws)
        await ws.send(bad)
        await ws.send(tab_msg(tab_id=8))
        tab = await next_tab(server)
    assert tab.tab_id == 8  # the bad message was dropped; the connection lived on
    assert "dropped" in caplog.text
    assert "evil.example" not in caplog.text  # untrusted content isn't echoed into the log


async def test_binary_message_is_dropped(server: BrowserServer) -> None:
    async with connect(url(server), origin=EXT_ORIGIN) as ws:
        await hello(ws)
        await ws.send(b"\x00\x01")
        await ws.send(tab_msg(tab_id=9))
        assert (await next_tab(server)).tab_id == 9


async def test_oversized_message_closes_only_that_connection(server: BrowserServer) -> None:
    async with connect(url(server), origin=EXT_ORIGIN, max_size=None) as ws:
        await hello(ws)
        await ws.send(tab_msg(title="x" * (browser.MAX_MESSAGE_BYTES + 1)))
        assert await closed_code(ws) == 1009
    async with connect(url(server), origin=EXT_ORIGIN) as ws:
        assert await hello(ws) == {"type": "hello_ok"}


async def test_ping_gets_pong(server: BrowserServer) -> None:
    async with connect(url(server), origin=EXT_ORIGIN) as ws:
        await hello(ws)
        await ws.send(json.dumps({"type": "ping"}))
        assert json.loads(await asyncio.wait_for(ws.recv(), TIMEOUT)) == {"type": "pong"}


async def test_redirect_goes_to_the_connection_that_reported_the_tab(
    server: BrowserServer,
) -> None:
    async with (
        connect(url(server), origin=EXT_ORIGIN) as a,
        connect(url(server), origin=EXT_ORIGIN) as b,
    ):
        await hello(a)
        await hello(b)
        await a.send(tab_msg(tab_id=7))
        await next_tab(server)
        assert server.connected == 2
        assert await server.redirect_tab(7, "Physics worksheet") is True
        got = json.loads(await asyncio.wait_for(a.recv(), TIMEOUT))
        assert got == {"type": "redirect", "tab_id": 7, "task": "Physics worksheet"}
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(b.recv(), 0.2)


async def test_redirect_of_unknown_tab_is_not_sent(server: BrowserServer) -> None:
    assert await server.redirect_tab(99, "task") is False
    async with connect(url(server), origin=EXT_ORIGIN) as ws:
        await hello(ws)
        assert await server.redirect_tab(99, "task") is False


async def test_redirect_after_disconnect_is_not_sent(server: BrowserServer) -> None:
    async with connect(url(server), origin=EXT_ORIGIN) as ws:
        await hello(ws)
        await ws.send(tab_msg(tab_id=7))
        await next_tab(server)
    await asyncio.sleep(0.05)
    assert server.connected == 0
    assert await server.redirect_tab(7, "task") is False


async def test_send_action_redirects_tab(server: BrowserServer) -> None:
    async with connect(url(server), origin=EXT_ORIGIN) as ws:
        await hello(ws)
        await ws.send(tab_msg(tab_id=7))
        await next_tab(server)
        action = Action(kind="redirect_tab", app_id="youtube.com", tab_id=7)
        assert await server.send_action(action, task="Physics") is True
        got = json.loads(await asyncio.wait_for(ws.recv(), TIMEOUT))
        assert got["tab_id"] == 7 and got["task"] == "Physics"


@pytest.mark.parametrize(
    "action",
    [
        Action(kind="freeze", app_id="x", tab_id=7),
        Action(kind="redirect_tab", app_id="x", tab_id=None),
    ],
)
async def test_send_action_rejects_other_actions(server: BrowserServer, action: Action) -> None:
    with pytest.raises(ValueError):
        await server.send_action(action, task="Physics")


async def test_task_name_is_truncated(server: BrowserServer) -> None:
    async with connect(url(server), origin=EXT_ORIGIN) as ws:
        await hello(ws)
        await ws.send(tab_msg(tab_id=7))
        await next_tab(server)
        await server.redirect_tab(7, "t" * 1000)
        got = json.loads(await asyncio.wait_for(ws.recv(), TIMEOUT))
        assert len(got["task"]) == browser.MAX_TASK


async def test_too_many_clients_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser, "MAX_CLIENTS", 1)
    async with BrowserServer(TOKEN, port=0) as srv, connect(url(srv), origin=EXT_ORIGIN) as a:
        await hello(a)
        async with connect(url(srv), origin=EXT_ORIGIN) as b:
            await b.send(json.dumps({"type": "hello", "token": TOKEN}))
            assert await closed_code(b) == 1013


async def test_queue_keeps_newest_when_nobody_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser, "MAX_QUEUED", 2)
    async with BrowserServer(TOKEN, port=0) as srv:
        async with connect(url(srv), origin=EXT_ORIGIN) as ws:
            await hello(ws)
            for tab_id in (1, 2, 3):
                await ws.send(tab_msg(tab_id=tab_id))
            await ws.send(json.dumps({"type": "ping"}))
            await asyncio.wait_for(ws.recv(), TIMEOUT)  # all three tabs were handled
        assert [(await next_tab(srv)).tab_id for _ in range(2)] == [2, 3]


# --- the token ------------------------------------------------------------------------------


def test_token_from_config_wins(tmp_path: Path) -> None:
    cfg = BrowserConfig(token="configured-token-123456")
    assert browser.resolve_token(cfg, tmp_path / "browser-token") == "configured-token-123456"
    assert not (tmp_path / "browser-token").exists()


def test_empty_token_generates_a_private_file_once(tmp_path: Path) -> None:
    path = tmp_path / "warden" / "browser-token"
    first = browser.resolve_token(BrowserConfig(), path)
    assert len(first) >= 32
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert browser.resolve_token(BrowserConfig(), path) == first


def test_too_short_token_file_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "browser-token"
    path.write_text("short\n")
    with pytest.raises(ValueError, match="browser-token"):
        browser.resolve_token(BrowserConfig(), path)


def test_default_token_path_is_next_to_the_config() -> None:
    from warden.config import default_config_path

    assert browser.default_token_path() == default_config_path().parent / "browser-token"


# --- the CLI --------------------------------------------------------------------------------


def test_format_tab_shows_domain_path_and_title() -> None:
    tab = BrowserTab(
        ts=0, domain="youtube.com", path="/watch", title="Cats", tab_id=3, focused=True
    )
    line = browser.format_tab(tab)
    assert "youtube.com/watch" in line and "Cats" in line and "tab 3" in line
    internal = BrowserTab(ts=0, domain="", path="", title="New Tab", tab_id=4, focused=False)
    assert "(browser page)" in browser.format_tab(internal)


async def test_cli_redirect_respects_dry_run(server: BrowserServer) -> None:
    async with connect(url(server), origin=EXT_ORIGIN) as ws:
        await hello(ws)
        await ws.send(tab_msg(tab_id=7))
        await next_tab(server)

        out = await browser.handle_command("r", server, Config(), task="Physics")
        assert "dry-run" in out
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(ws.recv(), 0.2)

        live = Config(dry_run=False)
        out = await browser.handle_command("redirect 7", server, live, task="Physics")
        assert "sent" in out
        got = json.loads(await asyncio.wait_for(ws.recv(), TIMEOUT))
        assert got == {"type": "redirect", "tab_id": 7, "task": "Physics"}


@pytest.mark.parametrize("line", ["redirect x", "bogus", "r 99"])
async def test_cli_bad_commands_explain_themselves(server: BrowserServer, line: str) -> None:
    out = await browser.handle_command(line, server, Config(dry_run=False), task="T")
    assert out


async def test_cli_redirect_without_any_tab(server: BrowserServer) -> None:
    out = await browser.handle_command("r", server, Config(dry_run=False), task="T")
    assert "no tab" in out


# --- the extension (static checks only) -----------------------------------------------------

EXT = Path(__file__).resolve().parents[1] / "extension"


def test_manifest_is_mv3_with_needed_permissions() -> None:
    manifest = json.loads((EXT / "manifest.json").read_text())
    assert manifest["manifest_version"] == 3
    assert {"tabs", "storage", "alarms"} <= set(manifest["permissions"])
    assert "host_permissions" not in manifest  # it reads tabs, never page content
    assert "content_scripts" not in manifest
    assert manifest["background"]["service_worker"] == "background.js"
    for rel in (manifest["background"]["service_worker"], manifest["options_ui"]["page"]):
        assert (EXT / rel).is_file()
    assert (EXT / "blocked.html").is_file()


def test_background_keeps_alive_and_never_sends_query_strings() -> None:
    js = (EXT / "background.js").read_text()
    assert "KEEPALIVE_MS = 20_000" in js
    assert "ws://127.0.0.1:" in js
    for leak in (".search", ".hash", ".href"):
        assert leak not in js


def test_pages_use_no_inline_script_and_no_innerhtml() -> None:
    for name in ("blocked.html", "options.html"):
        html = (EXT / name).read_text()
        assert "<script>" not in html  # MV3 CSP forbids inline script
    for name in ("blocked.js", "options.js", "background.js"):
        assert "innerHTML" not in (EXT / name).read_text()  # untrusted text stays text


def test_cli_runs_with_stdin_that_cannot_be_polled(tmp_path: Path) -> None:
    # /dev/null can't be registered with epoll; the CLI must still serve tab events.
    import os
    import socket
    import subprocess
    import sys

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    config = tmp_path / "config.toml"
    config.write_text(f'[browser]\nport = {port}\ntoken = "{"x" * 32}"\n')
    with open(os.devnull) as devnull:
        proc = subprocess.Popen(
            [sys.executable, "-m", "warden.browser", "--config", str(config)],
            stdin=devnull,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
    try:
        assert proc.stdout is not None
        assert "listening on" in proc.stdout.readline()
        with pytest.raises(subprocess.TimeoutExpired):
            proc.wait(timeout=1)  # still serving, not crashed
    finally:
        proc.terminate()
        proc.wait(timeout=5)


async def test_a_tab_playing_sound_says_so(server: BrowserServer) -> None:
    async with connect(url(server), origin=EXT_ORIGIN) as ws:
        assert await hello(ws) == {"type": "hello_ok"}
        await ws.send(tab_msg(focused=False, audible=True))
        playing = await next_tab(server)
        await ws.send(tab_msg(tab_id=8))  # an older extension: no "audible"
        older = await next_tab(server)
    assert (playing.focused, playing.audible) == (False, True)
    assert older.audible is False
