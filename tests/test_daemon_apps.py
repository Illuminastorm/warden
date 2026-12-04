"""The daemon's ``{"cmd": "apps"}`` (Chunk 19): the app table and what Warden made of each
row, for the window. Fixture processes, a fake clock, a fake focus adapter and a fake
browser, a real SQLite store in a temp dir, a dry run: no desktop is touched."""

import asyncio
import shutil
import tempfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

from warden.actuators import Host
from warden.adapters.base import FocusAdapter, FocusEvent
from warden.config import Config
from warden.control import request
from warden.daemon import Daemon
from warden.models import Action, BrowserTab, Pass, ProcInfo, Verdict
from warden.sensors.procs import load_fixture
from warden.store import Store

FIXTURES = Path(__file__).parent / "fixtures"
T0 = 1_796_212_200.0
STEAM = r"app-Hyprland-gtk\x2dlaunch-a2d6895d.scope"
CLAUDE_DESKTOP = "app-com.anthropic.Claude-4451.scope"
CHROMIUM = "app-org.chromium.Chromium-46469.scope"
HERDR = "app-Hyprland-herdr-98d2f481.scope"
CHROMIUM_PID = 46469
FOOT_PID = 45051

# AppRow in gui/src/shared/api.ts
ROW_KEYS = {
    "key",
    "kind",
    "name",
    "focused",
    "title",
    "cpu_pct",
    "gpu_pct",
    "rss_mb",
    "is_game_likely",
    "verdict",
    "source",
    "reason",
    "offtask_since",
    "strikes",
    "rung",
    "frozen",
    "pass_until",
}


class Clock:
    def __init__(self, now: float = T0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class FakeSense:
    def __init__(self, name: str) -> None:
        self.procs = load_fixture(FIXTURES / f"{name}.json")

    def __call__(self) -> tuple[list[ProcInfo], dict[int, float | None]]:
        return self.procs, {}


class FakeFocus(FocusAdapter):
    name = "fake"

    def __init__(self) -> None:
        self.queue: asyncio.Queue[FocusEvent] = asyncio.Queue()

    async def events(self) -> AsyncIterator[FocusEvent]:
        while True:
            yield await self.queue.get()


class FakeBrowser:
    def __init__(self) -> None:
        self.latest: BrowserTab | None = None
        self.sent: list[tuple[Action, str]] = []

    async def send_action(self, action: Action, task: str) -> bool:
        self.sent.append((action, task))
        return True

    @property
    def connected(self) -> int:
        return 1

    async def events(self) -> AsyncIterator[BrowserTab]:
        await asyncio.Event().wait()
        yield  # pragma: no cover


class FakeHost(Host):
    """Records what it would run; touches nothing."""

    def __init__(self, ledger: Path) -> None:
        super().__init__(ledger=ledger)
        self.commands: list[list[str]] = []
        self.signals: list[tuple[int, int]] = []

    async def run(self, argv: list[str], timeout: float) -> tuple[int, str]:
        self.commands.append(argv)
        return 0, ""

    def signal(self, pid: int, sig: int) -> bool:
        self.signals.append((pid, sig))
        return True

    def alive(self, pid: int) -> bool:
        return True

    def protected(self, target) -> bool:
        return False

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(0)


@pytest.fixture
def short_dir() -> Iterator[Path]:
    path = Path(tempfile.mkdtemp(prefix="wda-"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def store(tmp_path) -> Iterator[Store]:
    with Store(tmp_path / "warden.db") as s:
        yield s


class Rig:
    def __init__(self, store: Store, short_dir: Path) -> None:
        self.clock = Clock()
        self.focus = FakeFocus()
        self.browser = FakeBrowser()
        self.store = store
        self.host = FakeHost(short_dir / "frozen.json")
        self.daemon = Daemon(
            Config(),  # dry_run = true
            store,
            socket_path=short_dir / "warden.sock",
            sense=FakeSense("browser"),
            focus_detect=lambda: self.focus,
            browser=self.browser,
            clock=self.clock,
            host=self.host,
            autotick=False,
        )

    async def tick(self, seconds: float = 2.0) -> None:
        self.clock.now += seconds
        await self.daemon.tick()

    async def run_for(self, seconds: float) -> None:
        for _ in range(int(seconds / 2)):
            await self.tick()
        await self.daemon.drain()

    async def focus_on(self, pid: int) -> None:
        self.focus.queue.put_nowait(FocusEvent(pid=pid, title="window", ts=self.clock.now))
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 2
        while not any(e.kind == "focus" and e.data["pid"] == pid for e in self.store.events()):
            assert loop.time() < deadline, "the focus event never arrived"
            await asyncio.sleep(0.005)
        await self.tick()

    async def judge(self, key: str, kind: str = "off", *, scope: str = "app") -> None:
        verdict = Verdict(
            app_id=key, ts=self.clock.now, verdict=kind, reason=f"{kind}: test", source="agent",
            scope=scope,
        )  # fmt: skip
        assert await self.daemon.add_verdict(verdict)

    def rows(self) -> dict[str, dict]:
        reply = self.daemon.apps()
        return {row["key"]: row for row in reply["apps"]}


@pytest.fixture
async def rig(store, short_dir) -> AsyncIterator[Rig]:
    r = Rig(store, short_dir)
    yield r
    await r.daemon.shutdown()


def tab(domain: str, ts: float, *, focused: bool = True) -> BrowserTab:
    return BrowserTab(
        ts=ts, domain=domain, path="/watch?v=secret", title="A video", tab_id=7, focused=focused
    )


async def test_with_no_session_there_are_no_apps(rig):
    assert await rig.daemon.handle({"cmd": "apps"}) == {"ok": True, "sensed_at": None, "apps": []}


async def test_before_the_first_sense_there_are_no_rows(rig):
    await rig.daemon.start_session("essay", 45)
    assert rig.daemon.apps() == {"sensed_at": None, "apps": []}


async def test_every_app_in_the_table_gets_a_row(rig):
    await rig.daemon.start_session("essay", 45)
    await rig.tick()
    reply = rig.daemon.apps()
    assert reply["sensed_at"] == rig.clock.now
    keys = [row["key"] for row in reply["apps"]]
    assert keys == [app.app_id for app in rig.daemon._session.table.apps]
    assert STEAM in keys and CHROMIUM in keys
    for row in reply["apps"]:
        assert set(row) == ROW_KEYS
        assert row["kind"] == "app"
    herdr = rig.rows()[HERDR]  # not judged yet
    assert herdr["name"] == "herdr"
    assert (herdr["verdict"], herdr["source"], herdr["reason"]) == (None, None, None)
    assert (herdr["offtask_since"], herdr["strikes"], herdr["rung"]) == (None, 0, None)
    assert (herdr["frozen"], herdr["pass_until"], herdr["focused"]) == (False, None, False)
    assert isinstance(herdr["cpu_pct"], float) and isinstance(herdr["rss_mb"], float)


async def test_the_focused_app_is_marked_with_its_title(rig):
    await rig.daemon.start_session("essay", 45)
    await rig.tick()
    await rig.focus_on(CHROMIUM_PID)
    rows = rig.rows()
    assert (rows[CHROMIUM]["focused"], rows[CHROMIUM]["title"]) == (True, "window")
    assert [key for key, row in rows.items() if row["focused"]] == [CHROMIUM]


async def test_off_task_frozen_and_on_task_rows(rig):
    await rig.daemon.start_session("essay", 45)
    await rig.tick()
    await rig.judge(STEAM)
    await rig.judge(HERDR, "on")
    judged_at = rig.clock.now
    await rig.run_for(130)  # long enough to be frozen (only logged: a dry run)
    await rig.judge(CLAUDE_DESKTOP)
    await rig.run_for(24)  # past the 20 s grace period: notified
    rows = rig.rows()

    steam = rows[STEAM]
    assert (steam["verdict"], steam["source"], steam["reason"]) == ("off", "agent", "off: test")
    assert steam["offtask_since"] == judged_at + 2  # the first step that saw it off-task
    assert (steam["strikes"], steam["rung"], steam["frozen"]) == (1, "freeze", True)

    claude = rows[CLAUDE_DESKTOP]
    assert claude["verdict"] == "off" and claude["offtask_since"] is not None
    assert (claude["strikes"], claude["rung"], claude["frozen"]) == (1, "notify", False)

    herdr = rows[HERDR]
    assert (herdr["verdict"], herdr["offtask_since"], herdr["strikes"]) == ("on", None, 0)
    assert (herdr["rung"], herdr["frozen"]) == (None, False)
    assert rig.host.commands == [] and rig.host.signals == []  # a dry run touches nothing


async def test_a_struck_app_keeps_its_strikes_after_its_episode(rig):
    await rig.daemon.start_session("essay", 45)
    await rig.tick()
    await rig.judge(STEAM)
    await rig.run_for(24)
    await rig.judge(STEAM, "on")  # the episode ends; the offence stays counted
    await rig.run_for(2)
    steam = rig.rows()[STEAM]
    assert (steam["verdict"], steam["offtask_since"], steam["rung"]) == ("on", None, None)
    assert steam["strikes"] == 1


async def test_a_pass_shows_when_it_ends(rig):
    await rig.daemon.start_session("essay", 45)
    await rig.tick()
    session = rig.daemon._session
    now = rig.clock.now
    session.state = session.state.model_copy(
        update={
            "passes": [
                Pass(app_id=STEAM, until=now + 600, reason="the sim"),
                Pass(app_id=STEAM, until=now + 300, reason="an earlier one"),
                Pass(app_id=HERDR, until=now - 1, reason="over"),
            ]
        }
    )
    rows = rig.rows()
    assert rows[STEAM]["pass_until"] == now + 600
    assert rows[HERDR]["pass_until"] is None  # expired


async def test_the_site_in_front_gets_a_row(rig):
    await rig.daemon.start_session("essay", 45)
    await rig.tick()
    await rig.focus_on(CHROMIUM_PID)
    await rig.daemon.on_tab(tab("youtube.com", rig.clock.now))
    await rig.judge("youtube.com", scope="domain")
    await rig.run_for(24)
    reply = rig.daemon.apps()
    site = reply["apps"][-1]
    assert set(site) == ROW_KEYS
    assert site == {
        "key": "youtube.com",
        "kind": "site",
        "name": "youtube.com",
        "focused": True,
        "title": "A video",
        "cpu_pct": None,
        "gpu_pct": None,
        "rss_mb": None,
        "is_game_likely": False,
        "verdict": "off",
        "source": "agent",
        "reason": "off: test",
        "offtask_since": site["offtask_since"],
        "strikes": 1,
        "rung": "notify",
        "frozen": False,
        "pass_until": None,
    }
    assert site["offtask_since"] is not None
    assert [row["kind"] for row in reply["apps"]].count("site") == 1


async def test_a_site_behind_another_app_or_in_a_background_tab_gets_no_row(rig):
    await rig.daemon.start_session("essay", 45)
    await rig.tick()
    await rig.focus_on(FOOT_PID)  # a terminal in front; the extension's "focused" is stale
    await rig.daemon.on_tab(tab("youtube.com", rig.clock.now))
    assert "youtube.com" not in rig.rows()
    await rig.focus_on(CHROMIUM_PID)
    assert "youtube.com" in rig.rows()
    await rig.daemon.on_tab(tab("youtube.com", rig.clock.now, focused=False))
    assert "youtube.com" not in rig.rows()


async def test_apps_only_reads(rig):
    state = await rig.daemon.start_session("essay", 45)
    await rig.tick()
    await rig.judge(STEAM)
    await rig.run_for(130)
    session = rig.daemon._session
    before = session.state.model_dump()
    logged = (
        len(rig.store.actions(state.session_id)),
        len(rig.store.verdicts(state.session_id)),
        len(rig.store.events(state.session_id)),
    )
    for _ in range(3):
        await rig.daemon.handle({"cmd": "apps"})
    await rig.daemon.drain()
    assert session.state.model_dump() == before
    assert session.pending == [] and session.actions.empty()
    assert (
        len(rig.store.actions(state.session_id)),
        len(rig.store.verdicts(state.session_id)),
        len(rig.store.events(state.session_id)),
    ) == logged


async def test_apps_over_the_control_socket(store, short_dir):
    r = Rig(store, short_dir)
    ready = asyncio.Event()
    runner = asyncio.create_task(r.daemon.run(ready=ready))
    try:
        await asyncio.wait_for(ready.wait(), 2)
        sock = r.daemon.socket_path
        empty = await asyncio.to_thread(request, "apps", path=sock)
        assert empty == {"ok": True, "sensed_at": None, "apps": []}
        await r.daemon.start_session("essay", 45)
        await r.tick()
        reply = await asyncio.to_thread(request, "apps", path=sock)
        assert reply["ok"] is True and reply["sensed_at"] == r.clock.now
        assert {row["key"] for row in reply["apps"]} >= {STEAM, CHROMIUM}
    finally:
        r.daemon.stop()
        await asyncio.wait_for(runner, 2)
