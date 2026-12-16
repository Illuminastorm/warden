"""The dev suite (``warden.dev`` and the daemon's ``dev_*`` commands): the password lock, test
sessions, and that a lesson turns all of it off. Fixture processes, a fake clock and a fake
host: no desktop is touched, and no model is asked."""

import asyncio
import shutil
import tempfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

from warden.actuators import Host
from warden.config import Config, DevConfig
from warden.daemon import TEST_MARK, Daemon
from warden.dev import (
    BUILT_IN_HASH,
    LOCKOUT_S,
    MAX_FAILURES,
    TOKEN_IDLE_S,
    DevError,
    DevLock,
    hash_password,
    password_matches,
)
from warden.llm import ScriptedBackend
from warden.models import ProcInfo
from warden.sensors.procs import load_fixture
from warden.store import Store

FIXTURES = Path(__file__).parent / "fixtures"
T0 = 1_796_212_200.0
STEAM = r"app-Hyprland-gtk\x2dlaunch-a2d6895d.scope"
PASSWORD = "grief"


class Clock:
    def __init__(self, now: float = T0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class FakeHost(Host):
    """Fixture pids are alive and unprotected; commands are recorded, none is run."""

    def __init__(self, ledger: Path) -> None:
        super().__init__(ledger=ledger)
        self.commands: list[list[str]] = []

    async def run(self, argv: list[str], timeout: float) -> tuple[int, str]:
        self.commands.append(argv)
        return 0, ""

    def signal(self, pid: int, sig: int) -> bool:
        return True

    def alive(self, pid: int) -> bool:
        return True

    def protected(self, target) -> bool:
        return False

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(0)

    def verbs(self) -> list[tuple[str, str]]:
        return [(c[2], c[-1]) for c in self.commands if c[0] == "systemctl"]


def procs() -> list[ProcInfo]:
    return load_fixture(FIXTURES / "idle.json")


class Rig:
    def __init__(self, store: Store, short_dir: Path, config: Config | None = None) -> None:
        self.clock = Clock()
        self.host = FakeHost(short_dir / "frozen.json")
        self.llm = ScriptedBackend([])
        self.replay = ScriptedBackend([])
        self.daemon = Daemon(
            config or Config(),
            store,
            socket_path=short_dir / "warden.sock",
            sense=lambda: (procs(), {}),
            focus_detect=lambda: None,
            browser=None,
            clock=self.clock,
            host=self.host,
            autotick=False,
            llm=self.llm,
            replay_llm=self.replay,
        )

    async def ask(self, cmd: str, **args) -> dict:
        return await self.daemon.handle({"cmd": cmd, **args})

    async def unlock(self) -> str:
        reply = await self.ask("dev_unlock", password=PASSWORD)
        assert reply["ok"], reply
        return reply["token"]

    async def tick(self, seconds: float = 2.0) -> None:
        self.clock.now += seconds
        await self.daemon.tick()
        await self.daemon.drain()


@pytest.fixture
def short_dir() -> Iterator[Path]:
    path = Path(tempfile.mkdtemp(prefix="wd-"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def store(tmp_path) -> Iterator[Store]:
    with Store(tmp_path / "warden.db") as s:
        yield s


@pytest.fixture
async def rig(store, short_dir) -> AsyncIterator[Rig]:
    r = Rig(store, short_dir)
    yield r
    await r.daemon.shutdown()


# --- the lock -------------------------------------------------------------------------------


def test_the_built_in_password_is_grief_and_nothing_else():
    assert password_matches("grief", BUILT_IN_HASH)
    assert not password_matches("Grief", BUILT_IN_HASH)
    assert not password_matches("", BUILT_IN_HASH)
    assert not password_matches("grief", "plain$text")


def test_a_hash_from_hash_password_matches_only_its_password():
    stored = hash_password("hunter2")
    assert password_matches("hunter2", stored)
    assert not password_matches("grief", stored)
    assert DevConfig(password_hash=stored).password_hash == stored


def test_a_configured_hash_replaces_the_built_in_one():
    lock = DevLock(hash_password("hunter2"), Clock())
    with pytest.raises(DevError):
        lock.unlock("grief")
    lock.check(lock.unlock("hunter2"))


def test_wrong_passwords_lock_the_lock_for_a_while():
    clock = Clock()
    lock = DevLock("", clock)
    for _ in range(MAX_FAILURES):
        with pytest.raises(DevError, match="wrong password"):
            lock.unlock("nope")
    with pytest.raises(DevError, match="too many"):
        lock.unlock(PASSWORD)  # even the right one, while locked out
    clock.now += LOCKOUT_S
    lock.check(lock.unlock(PASSWORD))


def test_tokens_expire_when_idle_and_can_be_revoked():
    clock = Clock()
    lock = DevLock("", clock)
    token = lock.unlock(PASSWORD)
    clock.now += TOKEN_IDLE_S - 1
    lock.check(token)  # used: the idle clock starts again
    clock.now += TOKEN_IDLE_S - 1
    lock.check(token)
    clock.now += TOKEN_IDLE_S + 1
    with pytest.raises(DevError, match="locked"):
        lock.check(token)
    other = lock.unlock(PASSWORD)
    lock.lock()
    with pytest.raises(DevError, match="locked"):
        lock.check(other)
    with pytest.raises(DevError):
        lock.check(None)


# --- the daemon's dev commands ----------------------------------------------------------------


async def test_every_dev_command_needs_a_token(rig):
    for cmd in ("dev_state", "dev_set", "dev_start", "dev_pass", "dev_verdict", "dev_rung"):
        reply = await rig.ask(cmd, token="made-up")
        assert reply == {"ok": False, "error": "the dev suite is locked"}, cmd
    assert (await rig.ask("dev_unlock", password="wrong"))["ok"] is False


async def test_a_config_can_turn_the_dev_suite_off(store, short_dir):
    r = Rig(store, short_dir, Config(dev=DevConfig(enabled=False)))
    reply = await r.ask("dev_unlock", password=PASSWORD)
    assert reply["ok"] is False
    assert "enabled = false" in reply["error"]


async def test_a_lesson_turns_the_dev_suite_off_and_revokes_unlocks(rig):
    token = await rig.unlock()
    await rig.daemon.start_session("physics worksheet", 45)  # a lesson
    for cmd in ("dev_unlock", "dev_state", "dev_set"):
        reply = await rig.ask(cmd, token=token, password=PASSWORD)
        assert reply["ok"] is False
        assert "lesson is running" in reply["error"]
    assert rig.daemon.status()["session"]["test"] is False
    await rig.daemon.end_session("done")
    reply = await rig.ask("dev_state", token=token)
    assert reply == {"ok": False, "error": "the dev suite is locked"}  # the lesson revoked it


async def test_a_lesson_runs_on_the_configs_dry_run_and_model(rig):
    token = await rig.unlock()
    reply = await rig.ask("dev_set", token=token, dry_run=False, model="none")
    assert reply["dev"]["dry_run"] is False
    state = await rig.daemon.start_session("physics worksheet", 45)
    assert rig.daemon.dry_run is True
    assert rig.daemon.status()["dry_run"] is True
    assert rig.daemon._session is not None
    assert rig.daemon._session.llm is rig.daemon._llm  # the configured model, not "none"
    await rig.daemon.end_session("done")
    assert state.task.task == "physics worksheet"


async def test_a_test_session_takes_the_dev_settings(rig):
    token = await rig.unlock()
    await rig.ask("dev_set", token=token, dry_run=False, model="replay")
    reply = await rig.ask("dev_start", token=token, task="try the ladder", minutes=10)
    assert reply["ok"], reply
    assert reply["dev"]["test_session"] is True
    assert reply["dev"]["effective_dry_run"] is False
    status = rig.daemon.status()
    assert status["session"]["test"] is True
    assert status["session"]["task"] == f"{TEST_MARK} try the ladder"
    assert status["dry_run"] is False
    session = rig.daemon._session
    assert session is not None
    assert session.llm is not None
    assert session.llm is rig.daemon._replay_llm  # the replay backend, watched
    assert session.llm is not rig.daemon._llm
    # The suite stays open during its own test session.
    assert (await rig.ask("dev_state", token=token))["ok"]


async def test_dev_set_checks_its_values(rig):
    token = await rig.unlock()
    assert (await rig.ask("dev_set", token=token, dry_run="no"))["ok"] is False
    assert (await rig.ask("dev_set", token=token, model="gpt"))["ok"] is False
    reply = await rig.ask("dev_set", token=token, dry_run=None, model="none")
    assert reply["dev"] == {
        "config_dry_run": True,
        "dry_run": None,
        "model": "none",
        "test_session": False,
        "effective_dry_run": True,
    }


async def test_forcing_needs_a_test_session(rig):
    token = await rig.unlock()
    reply = await rig.ask("dev_pass", token=token, key=STEAM, minutes=5)
    assert reply == {"ok": False, "error": "start a test session first"}


async def test_a_forced_pass_counts_against_no_override(rig):
    token = await rig.unlock()
    await rig.ask("dev_start", token=token, task="t", minutes=10)
    reply = await rig.ask("dev_pass", token=token, key=STEAM, minutes=90)
    assert reply["ok"], reply
    session = rig.daemon.status()["session"]
    assert session["overrides_used"] == 0
    assert [p["key"] for p in session["passes"]] == [STEAM]
    assert (await rig.ask("dev_pass", token=token, key=STEAM, minutes=0))["ok"] is False


async def test_a_forced_verdict_reaches_the_policy(rig):
    token = await rig.unlock()
    await rig.ask("dev_start", token=token, task="t", minutes=10)
    await rig.tick()
    reply = await rig.ask("dev_verdict", token=token, key=STEAM, verdict="off")
    assert reply["ok"], reply
    await rig.tick()
    [row] = [r for r in rig.daemon.apps()["apps"] if r["key"] == STEAM]
    assert (row["verdict"], row["source"], row["reason"]) == (
        "off",
        "user",
        "forced in the dev suite",
    )
    assert rig.daemon.status()["session"]["offtask"] == [STEAM]


async def test_a_forced_freeze_goes_through_the_actuators_and_honours_dry_run(rig):
    token = await rig.unlock()
    await rig.ask("dev_start", token=token, task="t", minutes=10)
    await rig.tick()
    reply = await rig.ask("dev_rung", token=token, key=STEAM, rung="freeze")
    assert reply["ok"], reply
    await rig.daemon.drain()
    sid = rig.daemon.status()["session"]["id"]
    [record] = rig.daemon.store.actions(sid)
    assert (record.action.kind, record.action.app_id, record.dry_run) == ("freeze", STEAM, True)
    assert rig.host.verbs() == []  # a dry run: nothing ran
    await rig.tick()
    await rig.tick()
    assert rig.daemon.status()["session"]["frozen"] == [STEAM]  # the policy holds it there


async def test_a_forced_freeze_in_a_live_test_session_freezes(rig):
    token = await rig.unlock()
    await rig.ask("dev_set", token=token, dry_run=False)
    await rig.ask("dev_start", token=token, task="t", minutes=10)
    await rig.tick()
    await rig.ask("dev_rung", token=token, key=STEAM, rung="freeze")
    await rig.daemon.drain()
    assert ("freeze", STEAM) in rig.host.verbs()
    await rig.daemon.end_session("done")
    assert rig.host.verbs()[-1] == ("thaw", STEAM)


async def test_dev_rung_and_verdict_check_their_arguments(rig):
    token = await rig.unlock()
    await rig.ask("dev_start", token=token, task="t", minutes=10)
    assert (await rig.ask("dev_rung", token=token, key=STEAM, rung="explode"))["ok"] is False
    assert (await rig.ask("dev_verdict", token=token, key=STEAM, verdict="maybe"))["ok"] is False
    assert (await rig.ask("dev_verdict", token=token, key="", verdict="on"))["ok"] is False
    assert (await rig.ask("dev_verdict", token=token, key="a\nb", verdict="on"))["ok"] is False
