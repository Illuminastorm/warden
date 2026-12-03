"""Actuators (Chunk 8): every action against a fake host, then real freeze/thaw/close
against a throwaway `systemd-run --user --scope sleep` (skipped without a user systemd)."""

import asyncio
import json
import secrets
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

from warden.actuators import ActionResult, Host, execute, thaw_all
from warden.config import ActionsConfig
from warden.models import Action, App, AppTable, Pass, SessionState, TaskProfile, Verdict

T0 = 1_796_212_200.0
SCOPE = "app-steam-app322170-42266.scope"
SPLIT = "pid-47005"


def app(app_id: str = SCOPE, *, pids=(100, 101), own_scope: bool = True, name="Geometry Dash"):
    return App(
        app_id=app_id,
        name=name,
        pids=list(pids),
        cpu_pct=50.0,
        rss_mb=100.0,
        gpu_pct=None,
        is_game_likely=True,
        game_markers=["steam_app_id=322170"],
        first_seen=T0 - 100,
        own_scope=own_scope,
    )


def table(*apps: App) -> AppTable:
    return AppTable(ts=T0, apps=list(apps) or [app()])


def state(
    verdict: str | None = "off", key: str = SCOPE, *, passes=None, scope="app"
) -> SessionState:
    profile = TaskProfile(
        task="physics worksheet",
        minutes=45,
        allowed_apps=[],
        allowed_domains=[],
        keywords=[],
        forbidden=[],
    )
    verdicts = {}
    if verdict is not None:
        verdicts[key] = Verdict(
            app_id=key, ts=T0, verdict=verdict, reason="r", source="agent", scope=scope
        )
    return SessionState(
        session_id="s",
        task=profile,
        started_at=T0 - 60,
        ends_at=T0 + 2700,
        verdicts=verdicts,
        passes=passes or [],
    )


def act(kind: str, app_id: str | None = SCOPE, **kw) -> Action:
    return Action(kind=kind, app_id=app_id, message=kw.pop("message", "a message"), **kw)


class FakeHost(Host):
    """Records commands and signals instead of running them."""

    def __init__(self, ledger: Path) -> None:
        super().__init__(ledger=ledger)
        self.commands: list[list[str]] = []
        self.signals: list[tuple[int, int]] = []
        self.dead: set[int] = set()
        self.protected_ids: set[str] = set()
        self.fail: set[str] = set()  # systemctl verbs that fail
        self.dies_on: dict[int, set[int]] = {}  # signal → pids it kills
        self.answer = ""
        self.slept = 0.0
        self.now = T0

    async def run(self, argv: list[str], timeout: float) -> tuple[int, str]:
        self.commands.append(argv)
        if argv[0] == "systemctl":
            verb = argv[2]
            if verb in self.fail:
                return 1, ""
            if verb == "kill":
                sig = signal.Signals[argv[3].removeprefix("--signal=")]
                self.dead |= self.dies_on.get(sig, set())
            return 0, ""
        if argv[0] == "notify-send":
            return 0, self.answer
        return 127, ""

    def signal(self, pid: int, sig: int) -> bool:
        if pid in self.dead:
            return False
        self.signals.append((pid, sig))
        self.dead |= self.dies_on.get(sig, set()) & {pid}
        return True

    def alive(self, pid: int) -> bool:
        return pid not in self.dead

    def protected(self, target: App) -> bool:
        return target.app_id in self.protected_ids

    async def sleep(self, seconds: float) -> None:
        self.slept += seconds
        self.now += seconds

    def clock(self) -> float:
        return self.now

    def notifications(self) -> list[list[str]]:
        return [c for c in self.commands if c[0] == "notify-send"]

    def systemctl(self) -> list[list[str]]:
        return [c for c in self.commands if c[0] == "systemctl"]


@pytest.fixture
def host(tmp_path) -> FakeHost:
    return FakeHost(tmp_path / "frozen.json")


def ledger(host: FakeHost) -> list[dict]:
    if not host.ledger.exists():
        return []
    return json.loads(host.ledger.read_text())["entries"]


# --- dry run --------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["notify", "warn", "freeze", "close", "ask_user"])
async def test_a_dry_run_checks_everything_and_touches_nothing(host, kind):
    verdict = "unsure" if kind == "ask_user" else "off"
    result = await execute(act(kind), table(), True, state=state(verdict), host=host)
    assert result.ok
    assert result.dry_run
    assert result.detail.startswith("dry run: would ")
    assert host.commands == []
    assert host.signals == []
    assert ledger(host) == []


async def test_a_dry_run_still_refuses_what_it_could_not_do(host):
    host.protected_ids.add(SCOPE)
    result = await execute(act("freeze"), table(), True, state=state(), host=host)
    assert (result.ok, result.refused) == (False, "protected")


# --- guards ---------------------------------------------------------------------------------


async def test_an_app_that_is_gone_is_refused(host):
    result = await execute(
        act("freeze", "app-other-1.scope"), table(), False, state=state(), host=host
    )
    assert (result.ok, result.refused) == (False, "gone")
    host.dead |= {100, 101}
    result = await execute(act("freeze"), table(), False, state=state(), host=host)
    assert (result.ok, result.refused) == (False, "gone")
    assert host.commands == []


async def test_a_protected_app_is_refused(host):
    host.protected_ids.add(SCOPE)
    for kind in ("notify", "warn", "freeze", "close"):
        result = await execute(act(kind), table(), False, state=state(), host=host)
        assert (result.ok, result.refused) == (False, "protected")
    assert host.commands == []
    assert host.signals == []


@pytest.mark.parametrize(
    ("verdict", "passes"),
    [
        ("on", None),
        ("unsure", None),
        (None, None),
        ("off", [Pass(app_id=SCOPE, until=T0 + 60, reason="break")]),
    ],
)
async def test_a_stale_verdict_is_refused(host, verdict, passes):
    for kind in ("notify", "warn", "freeze", "close"):
        result = await execute(
            act(kind), table(), False, state=state(verdict, passes=passes), host=host
        )
        assert (result.ok, result.refused) == (False, "stale"), kind
    assert host.commands == []


async def test_an_expired_pass_does_not_make_a_verdict_stale(host):
    passes = [Pass(app_id=SCOPE, until=T0 - 1, reason="over")]
    result = await execute(act("freeze"), table(), False, state=state(passes=passes), host=host)
    assert result.ok


async def test_a_session_that_is_over_makes_every_verdict_stale(host):
    st = state().model_copy(update={"ends_at": T0 - 1})
    result = await execute(act("freeze"), table(), False, state=st, host=host)
    assert result.refused == "stale"


async def test_ask_user_needs_an_unsure_verdict(host):
    result = await execute(act("ask_user"), table(), False, state=state("off"), host=host)
    assert result.refused == "stale"


# --- notify, warn, ask_user -----------------------------------------------------------------


async def test_notify_and_warn_send_a_notification(host):
    result = await execute(
        act("notify", message="Is this part of it?"), table(), False, state=state(), host=host
    )
    assert result.ok
    assert result.method == "notify"
    [cmd] = host.notifications()
    assert "--urgency=normal" in cmd
    assert cmd[-2:] == ["Warden: Geometry Dash", "Is this part of it?"]
    await execute(act("warn"), table(), False, state=state(), host=host)
    assert "--urgency=critical" in host.notifications()[-1]


async def test_notification_text_cannot_carry_markup(host):
    evil = app(name="<b>x</b><a href='http://e'>y</a>")
    await execute(
        act("notify", message="a & <i>b</i>"), table(evil), False, state=state(), host=host
    )
    [cmd] = host.notifications()
    assert "<" not in cmd[-1] and "<" not in cmd[-2]
    assert cmd[-1] == "a &amp; &lt;i&gt;b&lt;/i&gt;"


@pytest.mark.parametrize(
    ("stdout", "answer"), [("yes\n", "yes"), ("no\n", "no"), ("", None), ("2\n", None)]
)
async def test_ask_user_waits_for_an_answer(host, stdout, answer):
    host.answer = stdout
    result = await execute(act("ask_user"), table(), False, state=state("unsure"), host=host)
    assert result.ok
    assert result.answer == answer
    [cmd] = host.notifications()
    assert any(arg.startswith("--action=yes=") for arg in cmd)
    assert any(arg.startswith("--action=no=") for arg in cmd)


async def test_a_missing_notify_send_fails_open(host):
    async def missing(argv, timeout):
        return 127, ""

    host.run = missing  # type: ignore[method-assign]
    result = await execute(act("notify"), table(), False, state=state(), host=host)
    assert not result.ok
    assert "notify-send" in result.detail


# --- freeze and thaw ------------------------------------------------------------------------


async def test_freeze_an_own_scope_app_freezes_its_scope(host):
    result = await execute(act("freeze"), table(), False, state=state(), host=host)
    assert result.ok
    assert result.method == "scope"
    assert host.systemctl() == [["systemctl", "--user", "freeze", "--", SCOPE]]
    assert host.signals == []
    assert [(e["app_id"], e["method"], e["unit"]) for e in ledger(host)] == [
        (SCOPE, "scope", SCOPE)
    ]
    assert len(host.notifications()) == 1  # the user is told


async def test_freeze_an_app_sharing_its_scope_stops_its_pids(host):
    split = app(SPLIT, pids=(47002, 47005), own_scope=False, name="btop")
    result = await execute(
        act("freeze", SPLIT), table(split), False, state=state(key=SPLIT), host=host
    )
    assert result.ok
    assert result.method == "signal"
    assert host.systemctl() == []
    assert host.signals == [(47002, signal.SIGSTOP), (47005, signal.SIGSTOP)]
    assert ledger(host)[0]["pids"] == [47002, 47005]


async def test_freeze_falls_back_to_signals_when_the_scope_will_not_freeze(host):
    host.fail.add("freeze")
    result = await execute(act("freeze"), table(), False, state=state(), host=host)
    assert result.ok
    assert result.method == "signal"
    assert [s for _, s in host.signals] == [signal.SIGSTOP, signal.SIGSTOP]
    assert [e["method"] for e in ledger(host)] == ["signal"]


async def test_thaw_undoes_what_freeze_did(host):
    await execute(act("freeze"), table(), False, state=state(), host=host)
    result = await execute(act("thaw"), table(), False, state=state("on"), host=host)
    assert result.ok
    assert host.systemctl()[-1] == ["systemctl", "--user", "thaw", "--", SCOPE]
    assert ledger(host) == []

    split = app(SPLIT, pids=(7, 8), own_scope=False)
    await execute(act("freeze", SPLIT), table(split), False, state=state(key=SPLIT), host=host)
    await execute(act("thaw", SPLIT), table(split), False, state=state(None), host=host)
    assert host.signals[-2:] == [(7, signal.SIGCONT), (8, signal.SIGCONT)]
    assert ledger(host) == []


async def test_thaw_of_something_never_frozen_does_nothing(host):
    result = await execute(act("thaw"), table(), False, state=state(), host=host)
    assert result.ok
    assert "not frozen" in result.detail
    assert host.commands == [] and host.signals == []


async def test_thaw_works_for_an_app_that_has_gone(host):
    await execute(act("freeze"), table(), False, state=state(), host=host)
    result = await execute(act("thaw"), AppTable(ts=T0, apps=[]), False, host=host)
    assert result.ok
    assert ledger(host) == []


async def test_thaw_all_thaws_everything_in_the_ledger(host):
    split = app(SPLIT, pids=(7, 8), own_scope=False)
    await execute(act("freeze"), table(app(), split), False, state=state(), host=host)
    await execute(
        act("freeze", SPLIT), table(app(), split), False, state=state(key=SPLIT), host=host
    )
    results = await thaw_all(host=host)
    assert sorted(r.app_id for r in results) == sorted([SCOPE, SPLIT])
    assert all(r.ok for r in results)
    assert ledger(host) == []
    assert await thaw_all(host=host) == []


async def test_a_corrupt_ledger_is_set_aside_not_fatal(host, caplog):
    host.ledger.write_text("{not json")
    assert await thaw_all(host=host) == []
    assert "ledger" in caplog.text


# --- close ----------------------------------------------------------------------------------


async def test_close_asks_the_scope_to_quit(host):
    host.dies_on[signal.SIGTERM] = {100, 101}
    result = await execute(act("close"), table(), False, state=state(), host=host)
    assert result.ok
    assert host.systemctl() == [["systemctl", "--user", "kill", "--signal=SIGTERM", "--", SCOPE]]
    assert "closed" in result.detail


async def test_close_of_a_shared_scope_app_signals_its_pids(host):
    split = app(SPLIT, pids=(7, 8), own_scope=False)
    host.dies_on[signal.SIGTERM] = {7, 8}
    result = await execute(
        act("close", SPLIT), table(split), False, state=state(key=SPLIT), host=host
    )
    assert result.ok
    assert host.signals == [(7, signal.SIGTERM), (8, signal.SIGTERM)]


async def test_close_waits_and_does_not_kill_unless_allowed(host):
    result = await execute(act("close"), table(), False, state=state(), host=host)
    assert not result.ok
    assert "still running" in result.detail
    assert host.slept == pytest.approx(10.0)
    assert not any("--signal=SIGKILL" in c for c in host.systemctl())


async def test_close_kills_after_the_wait_when_allowed(host):
    host.dies_on[signal.SIGKILL] = {100, 101}
    config = ActionsConfig(allow_kill=True, kill_after_s=3)
    result = await execute(act("close"), table(), False, state=state(), host=host, config=config)
    assert result.ok
    assert host.slept >= 3.0
    assert host.systemctl()[-1] == ["systemctl", "--user", "kill", "--signal=SIGKILL", "--", SCOPE]


async def test_close_thaws_a_frozen_app_so_it_can_quit(host):
    await execute(act("freeze"), table(), False, state=state(), host=host)
    host.dies_on[signal.SIGTERM] = {100, 101}
    await execute(act("close"), table(), False, state=state(), host=host)
    verbs = [c[2] for c in host.systemctl()]
    assert verbs == ["freeze", "kill", "thaw"]
    assert ledger(host) == []


# --- redirect_tab ---------------------------------------------------------------------------


class FakeBrowser:
    def __init__(self, ok: bool = True) -> None:
        self.sent: list[tuple[Action, str]] = []
        self.ok = ok

    async def send_action(self, action: Action, task: str) -> bool:
        self.sent.append((action, task))
        return self.ok


async def test_redirect_tab_goes_through_the_browser(host):
    browser = FakeBrowser()
    st = state(key="youtube.com", scope="domain")
    action = act("redirect_tab", "youtube.com", tab_id=7)
    result = await execute(action, table(), False, state=st, host=host, browser=browser)
    assert result.ok
    assert browser.sent == [(action, "physics worksheet")]


async def test_redirect_tab_refusals(host):
    st = state(key="youtube.com", scope="domain")
    no_tab = await execute(
        act("redirect_tab", "youtube.com"),
        table(),
        False,
        state=st,
        host=host,
        browser=FakeBrowser(),
    )
    assert no_tab.refused == "no_tab"
    no_browser = await execute(
        act("redirect_tab", "youtube.com", tab_id=7), table(), False, state=st, host=host
    )
    assert no_browser.refused == "no_browser"
    stale = await execute(
        act("redirect_tab", "youtube.com", tab_id=7),
        table(),
        False,
        state=state("on", key="youtube.com"),
        host=host,
        browser=FakeBrowser(),
    )
    assert stale.refused == "stale"
    browser = FakeBrowser()
    dry = await execute(
        act("redirect_tab", "youtube.com", tab_id=7),
        table(),
        True,
        state=st,
        host=host,
        browser=browser,
    )
    assert dry.ok and dry.dry_run and browser.sent == []
    gone = await execute(
        act("redirect_tab", "youtube.com", tab_id=7),
        table(),
        False,
        state=st,
        host=host,
        browser=FakeBrowser(ok=False),
    )
    assert not gone.ok


async def test_a_website_gets_notifications_named_for_it(host):
    st = state(key="youtube.com", scope="domain")
    result = await execute(act("warn", "youtube.com"), table(), False, state=st, host=host)
    assert result.ok
    [cmd] = host.notifications()
    assert cmd[-2] == "Warden: youtube.com"
    frozen = await execute(act("freeze", "youtube.com"), table(), False, state=st, host=host)
    assert (frozen.ok, frozen.refused) == (False, "gone")
    assert host.systemctl() == [] and host.signals == []
    stale = await execute(
        act("notify", "youtube.com"),
        table(),
        False,
        state=state("on", key="youtube.com", scope="domain"),
        host=host,
    )
    assert stale.refused == "stale"


def test_action_results_are_json():
    result = ActionResult(kind="freeze", app_id=SCOPE, ok=True, dry_run=True, detail="d")
    assert ActionResult.model_validate_json(result.model_dump_json()) == result


# --- for real: a dummy `sleep` in its own scope -----------------------------------------------


def _user_systemd() -> bool:
    if not (shutil.which("systemd-run") and shutil.which("systemctl")):
        return False
    probe = subprocess.run(
        ["systemctl", "--user", "is-system-running"], capture_output=True, text=True, timeout=5
    )
    return probe.stdout.strip() in {"running", "degraded"}


real = pytest.mark.skipif(not _user_systemd(), reason="needs a running user systemd")


class Dummy:
    """`sleep 600` in a transient scope of its own: the only thing real tests touch."""

    def __init__(self) -> None:
        self.unit = f"warden-test-{secrets.token_hex(4)}.scope"
        self.proc = subprocess.Popen(
            ["systemd-run", "--user", "--scope", "--quiet", f"--unit={self.unit}", "sleep", "600"],
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                cgroup = Path(f"/proc/{self.proc.pid}/cgroup").read_text()
            except FileNotFoundError:
                cgroup = ""
            if cgroup.strip().endswith(self.unit):
                return
            time.sleep(0.05)
        raise RuntimeError("the dummy scope never appeared")

    def app(self, *, own_scope: bool = True) -> App:
        return app(self.unit, pids=(self.proc.pid,), own_scope=own_scope, name="sleep")

    def freezer(self) -> str:
        out = subprocess.run(
            ["systemctl", "--user", "show", "-p", "FreezerState", "--value", self.unit],
            capture_output=True,
            text=True,
        ).stdout
        return out.strip()

    def proc_state(self) -> str:
        stat = Path(f"/proc/{self.proc.pid}/stat").read_text()
        return stat.rsplit(")", 1)[1].split()[0]

    def cleanup(self) -> None:
        subprocess.run(["systemctl", "--user", "thaw", self.unit], capture_output=True)
        subprocess.run(["systemctl", "--user", "stop", self.unit], capture_output=True)
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=5)


class QuietHost(Host):
    """The real host, minus desktop notifications (tests don't pop up on your screen)."""

    async def run(self, argv: list[str], timeout: float) -> tuple[int, str]:
        if argv[0] == "notify-send":
            return 0, ""
        return await super().run(argv, timeout)

    def clock(self) -> float:
        return T0  # the session in state() runs around T0


@real
async def test_real_freeze_thaw_and_close_of_a_dummy_scope(tmp_path):
    dummy = Dummy()
    host = QuietHost(ledger=tmp_path / "frozen.json")
    try:
        target = dummy.app()
        st = state(key=dummy.unit)
        tbl = table(target)

        dry = await execute(act("freeze", dummy.unit), tbl, True, state=st, host=host)
        assert dry.ok and dry.dry_run
        assert dummy.freezer() == "running"

        frozen = await execute(act("freeze", dummy.unit), tbl, False, state=st, host=host)
        assert frozen.ok, frozen.detail
        assert frozen.method == "scope"
        assert dummy.freezer() == "frozen"

        thawed = await execute(act("thaw", dummy.unit), tbl, False, host=host)
        assert thawed.ok, thawed.detail
        assert dummy.freezer() == "running"

        closed = await execute(
            act("close", dummy.unit), tbl, False, state=st, host=host,
            config=ActionsConfig(kill_after_s=5),
        )  # fmt: skip
        assert closed.ok, closed.detail
        assert dummy.proc.wait(timeout=5) == -signal.SIGTERM
    finally:
        dummy.cleanup()


@real
async def test_real_sigstop_and_sigcont_of_a_dummy(tmp_path):
    dummy = Dummy()
    host = QuietHost(ledger=tmp_path / "frozen.json")
    try:
        target = dummy.app(own_scope=False)
        st = state(key=dummy.unit)
        result = await execute(act("freeze", dummy.unit), table(target), False, state=st, host=host)
        assert result.ok and result.method == "signal"
        assert dummy.proc_state() == "T"
        results = await thaw_all(host=host)
        assert [r.ok for r in results] == [True]
        assert dummy.proc_state() == "S"
    finally:
        dummy.cleanup()


@real
async def test_real_protection_holds_for_this_test_process(tmp_path):
    # pytest is in a terminal's scope or a service, and it is Warden's own process here:
    # whatever the table claims, it is never touched.
    import os

    me = app("app-me-1.scope", pids=(os.getpid(),))
    host = QuietHost(ledger=tmp_path / "frozen.json")
    result = await execute(
        act("freeze", "app-me-1.scope"),
        table(me),
        False,
        state=state(key="app-me-1.scope"),
        host=host,
    )
    assert result.refused == "protected"
    await asyncio.sleep(0)
