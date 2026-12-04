"""Process snapshot (Chunk 1): which processes are read and what each field holds, how a
fixture is scrubbed so it is safe to commit, and the `python -m warden.sensors.procs` CLI.

Most tests drive ProcSampler with stand-ins for psutil.Process and a fake /proc folder in
tmp_path, so they never depend on what is running. The few that read the real machine
rely only on the test's own process existing.
"""

import contextlib
import json
import os
import select
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psutil
import pytest
from pydantic import ValidationError

from warden.models import ProcInfo
from warden.sensors import procs
from warden.sensors.procs import (
    MAX_ARG_LEN,
    MAX_ARGS,
    REDACTED,
    ProcSampler,
    format_table,
    load_fixture,
    main,
    record_fixture,
    scrub,
    snapshot,
)

ME = 1000
HOME = "/home/alice"
MIB = 1024 * 1024
STARTED = 1_796_169_600.0  # 2026-12-02T00:00:00Z
SCOPE = "/user.slice/user-1000.slice/user@1000.service/app.slice/app-foot-1.scope"
# Steam's reaper starting a Proton game, as it appears in /proc/<pid>/cmdline.
REAPER = [
    "/home/alice/.local/share/Steam/ubuntu12_32/reaper",
    "SteamLaunch",
    "AppId=1245620",
    "--",
    "/home/alice/.local/share/Steam/ubuntu12_32/steam-launch-wrapper",
    "--",
    "/home/alice/.local/share/Steam/steamapps/common/SteamLinuxRuntime_sniper/_v2-entry-point",
    "--verb=waitforexitandrun",
    "--",
    "/home/alice/.local/share/Steam/steamapps/common/Proton 9.0 (Beta)/proton",
    "waitforexitandrun",
    "/home/alice/.local/share/Steam/steamapps/common/ELDEN RING/Game/start_protected_game.exe",
]


@dataclass
class FakeProcess:
    """Stands in for psutil.Process: canned answers, and `fail` maps a method name to the
    exception that method raises."""

    pid: int
    real_uid: int = ME
    effective_uid: int = ME
    parent: int = 1
    comm: str = "app"
    path: str = "/usr/bin/app"
    args: list[str] = field(default_factory=lambda: ["/usr/bin/app", "--flag"])
    rss: int = 8 * MIB
    cpu_s: float = 0.0  # CPU seconds used so far
    created: float = STARTED
    fail: dict[str, Exception] = field(default_factory=dict)

    def _answer(self, method: str, value: Any) -> Any:
        if method in self.fail:
            raise self.fail[method]
        return value

    def oneshot(self):
        return contextlib.nullcontext()

    def uids(self):
        ids = SimpleNamespace(real=self.real_uid, effective=self.effective_uid, saved=0)
        return self._answer("uids", ids)

    def ppid(self):
        return self._answer("ppid", self.parent)

    def name(self):
        return self._answer("name", self.comm)

    def exe(self):
        return self._answer("exe", self.path)

    def cmdline(self):
        return self._answer("cmdline", list(self.args))

    def memory_info(self):
        return self._answer("memory_info", SimpleNamespace(rss=self.rss))

    def cpu_times(self):
        times = SimpleNamespace(user=self.cpu_s * 0.75, system=self.cpu_s * 0.25)
        return self._answer("cpu_times", times)

    def create_time(self):
        return self._answer("create_time", self.created)


class FakeMachine:
    """A process table, a fake /proc folder for cgroup and environ files, and a clock the
    test moves by hand."""

    def __init__(self, root: Path, uid: int = ME) -> None:
        self.root = root
        self.procs: dict[int, FakeProcess] = {}
        self.vanished: set[int] = set()  # listed, but gone before they can be opened
        self.now = 500.0
        self.sampler = ProcSampler(
            uid=uid,
            proc_root=root,
            list_pids=lambda: sorted({*self.procs, *self.vanished}),
            open_process=self.open,
            clock=lambda: self.now,
        )

    def open(self, pid: int) -> FakeProcess:
        if pid not in self.procs:
            raise psutil.NoSuchProcess(pid)
        return self.procs[pid]

    def add(
        self,
        proc: FakeProcess,
        *,
        cgroup: str | None = f"0::{SCOPE}\n",
        environ: dict[str, str] | None = None,
    ) -> FakeProcess:
        self.procs[proc.pid] = proc
        folder = self.root / str(proc.pid)
        folder.mkdir(parents=True, exist_ok=True)
        if cgroup is not None:
            (folder / "cgroup").write_text(cgroup)
        if environ is not None:
            entries = (f"{key}={value}\0".encode() for key, value in environ.items())
            (folder / "environ").write_bytes(b"".join(entries))
        return proc

    def snapshot(self) -> dict[int, ProcInfo]:
        return {info.pid: info for info in self.sampler.snapshot()}


@pytest.fixture
def machine(tmp_path: Path) -> FakeMachine:
    return FakeMachine(tmp_path / "proc")


def proc_with(args: list[str], exe: str | None = "/usr/bin/app", **fields: Any) -> ProcInfo:
    values: dict[str, Any] = {
        "pid": 10,
        "ppid": 1,
        "uid": ME,
        "name": "app",
        "exe": exe,
        "cmdline": args,
        "cgroup": SCOPE,
        "cpu_pct": 1.5,
        "rss_mb": 20.0,
        "gpu_pct": None,
        "started_at": STARTED,
        "steam_app_id": None,
    }
    return ProcInfo(**(values | fields))


# --- What a snapshot reads ---------------------------------------------------------------


def test_reads_a_process_into_procinfo(machine):
    machine.add(
        FakeProcess(
            4242,
            parent=4200,
            comm="foot",
            path="/usr/bin/foot",
            args=["foot", "-e", "htop"],
            rss=48 * MIB,
        )
    )
    assert machine.snapshot() == {
        4242: ProcInfo(
            pid=4242,
            ppid=4200,
            uid=ME,
            name="foot",
            exe="/usr/bin/foot",
            cmdline=["foot", "-e", "htop"],
            cgroup=SCOPE,
            cpu_pct=0.0,
            rss_mb=48.0,
            gpu_pct=None,  # Chunk 3 fills it
            started_at=STARTED,
            steam_app_id=None,
        )
    }


@pytest.mark.parametrize(
    ("real", "effective", "kept"),
    [
        pytest.param(ME, ME, True, id="ours"),
        pytest.param(0, 0, False, id="root"),
        pytest.param(ME + 1, ME + 1, False, id="another-user"),
        pytest.param(ME, 0, False, id="setuid-helper-we-started"),  # e.g. fusermount3
        pytest.param(0, ME, False, id="root-acting-as-us"),
    ],
)
def test_keeps_only_processes_running_as_the_current_user(machine, real, effective, kept):
    machine.add(FakeProcess(10, real_uid=real, effective_uid=effective))
    machine.add(FakeProcess(11))
    assert sorted(machine.snapshot()) == ([10, 11] if kept else [11])


def test_never_opens_a_process_whose_proc_folder_another_user_owns(tmp_path):
    # The kernel gives /proc/<pid> the process's effective UID, so by default the sampler
    # looks only at folders the user owns. Here they all belong to whoever runs the tests.
    for name in ("10", "11", "self", "sys"):
        (tmp_path / name).mkdir()
    opened: list[int] = []

    def open_process(pid):
        opened.append(pid)
        return FakeProcess(pid, real_uid=os.getuid(), effective_uid=os.getuid())

    def pids_seen_by(uid):
        sampler = ProcSampler(uid=uid, proc_root=tmp_path, open_process=open_process)
        return [proc.pid for proc in sampler.snapshot()]

    assert pids_seen_by(os.getuid()) == [10, 11]
    opened.clear()
    assert pids_seen_by(os.getuid() + 1) == []
    assert opened == []


def test_skips_kernel_threads(tmp_path):
    machine = FakeMachine(tmp_path / "proc", uid=0)  # as root, kernel threads pass the UID check
    root = {"real_uid": 0, "effective_uid": 0}
    machine.add(FakeProcess(1, parent=0, comm="systemd", args=["/sbin/init"], **root))
    machine.add(FakeProcess(2, parent=0, comm="kthreadd", path="", args=[], **root))
    machine.add(FakeProcess(3, parent=2, comm="kworker/0:0", path="", args=[], **root))
    # A program the kernel starts (modprobe, a core dump handler) is kthreadd's child but
    # not a kernel thread: it has a command line.
    machine.add(FakeProcess(4, parent=2, comm="modprobe", args=["/sbin/modprobe", "-q"], **root))
    assert sorted(machine.snapshot()) == [1, 4]


def test_skips_a_process_that_exits_before_it_is_opened(machine):
    machine.vanished.add(10)
    machine.add(FakeProcess(11))
    assert sorted(machine.snapshot()) == [11]


@pytest.mark.parametrize(
    "method",
    ["uids", "ppid", "name", "exe", "cmdline", "memory_info", "cpu_times", "create_time"],
)
@pytest.mark.parametrize("error", [psutil.NoSuchProcess, psutil.ZombieProcess])
def test_skips_a_process_that_exits_mid_read_or_is_a_zombie(machine, method, error):
    machine.add(FakeProcess(10, fail={method: error(10)}))
    machine.add(FakeProcess(11))
    assert sorted(machine.snapshot()) == [11]


@pytest.mark.parametrize(
    ("method", "blank"),
    [
        ("exe", {"exe": None}),
        ("cmdline", {"cmdline": []}),
        ("memory_info", {"rss_mb": 0.0}),
        ("cpu_times", {"cpu_pct": 0.0}),
    ],
)
def test_access_denied_to_a_detail_leaves_just_that_blank(machine, method, blank):
    proc = machine.add(FakeProcess(10, comm="ssh-agent"))
    machine.snapshot()  # primes the CPU baseline, so cpu_pct would not be 0.0 by itself
    proc.cpu_s += 1.0
    proc.fail = {method: psutil.AccessDenied(10)}
    machine.now += 1.0
    info = machine.snapshot()[10]
    assert info.name == "ssh-agent"
    assert info.model_dump(include=set(blank)) == blank


@pytest.mark.parametrize("method", ["uids", "ppid", "name", "create_time"])
def test_access_denied_to_its_identity_skips_the_process(machine, method):
    machine.add(FakeProcess(10, fail={method: psutil.AccessDenied(10)}))
    machine.add(FakeProcess(11))
    assert sorted(machine.snapshot()) == [11]


def test_an_exe_psutil_cannot_name_is_none(machine):
    machine.add(FakeProcess(10, path=""))
    assert machine.snapshot()[10].exe is None


def test_cpu_pct_is_measured_since_the_previous_snapshot(machine):
    proc = machine.add(FakeProcess(10, cpu_s=100.0))
    assert machine.snapshot()[10].cpu_pct == 0.0  # first sight: nothing to compare with yet
    proc.cpu_s += 1.0
    machine.now += 2.0
    assert machine.snapshot()[10].cpu_pct == 50.0
    proc.cpu_s += 3.0  # three busy cores for a second
    machine.now += 1.0
    assert machine.snapshot()[10].cpu_pct == 300.0


def test_cpu_baseline_does_not_carry_over_to_a_reused_pid(machine):
    machine.add(FakeProcess(10, cpu_s=100.0))
    machine.snapshot()
    machine.add(FakeProcess(10, cpu_s=5000.0, created=STARTED + 30))  # same pid, new process
    machine.now += 1.0
    assert machine.snapshot()[10].cpu_pct == 0.0


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(f"0::{SCOPE}\n", SCOPE, id="cgroup-v2"),
        pytest.param(
            f"12:cpu,cpuacct:/user.slice\n1:name=systemd:/legacy{SCOPE}\n0::{SCOPE}\n",
            SCOPE,
            id="hybrid",
        ),
        pytest.param(f"5:memory:/user.slice\n1:name=systemd:{SCOPE}\n", SCOPE, id="cgroup-v1"),
        pytest.param("0::/\n", "/", id="root-cgroup"),
        pytest.param("", None, id="empty"),
        pytest.param(None, None, id="unreadable"),
    ],
)
def test_reads_the_cgroup_path(machine, text, expected):
    machine.add(FakeProcess(10), cgroup=text)
    assert machine.snapshot()[10].cgroup == expected


@pytest.mark.parametrize(
    ("environ", "args", "expected"),
    [
        pytest.param({"HOME": HOME, "SteamAppId": "1245620"}, ["game.exe"], 1245620, id="env"),
        pytest.param({"STEAM_COMPAT_APP_ID": "730"}, ["game.exe"], 730, id="env-compat"),
        pytest.param(
            {"SteamAppId": "0", "STEAM_COMPAT_APP_ID": "730"}, ["game.exe"], 730, id="env-zero"
        ),
        pytest.param({"SteamAppId": "12ab"}, ["game.exe"], None, id="env-not-a-number"),
        pytest.param({"SteamAppId": str(2**32)}, ["game.exe"], None, id="env-out-of-range"),
        pytest.param({"NOT_SteamAppId": "5", "SteamAppIdX": "6"}, ["x"], None, id="env-lookalike"),
        pytest.param(None, REAPER, 1245620, id="cmdline-without-environ"),
        pytest.param({"PATH": "/usr/bin"}, REAPER, 1245620, id="cmdline-when-env-lacks-it"),
        pytest.param(
            {"SteamAppId": "1"}, ["reaper", "SteamLaunch", "AppId=2"], 1, id="env-before-cmdline"
        ),
        pytest.param({}, ["tool", "AppId=5"], None, id="AppId-without-SteamLaunch"),
    ],
)
def test_finds_the_steam_app_id(machine, environ, args, expected):
    machine.add(FakeProcess(10, args=args), environ=environ)
    assert machine.snapshot()[10].steam_app_id == expected


def test_keeps_nothing_else_from_the_environment(machine):
    environ = {"SteamAppId": "1245620", "API_TOKEN": "hunter2", "HOME": HOME}
    machine.add(FakeProcess(10), environ=environ)
    dumped = machine.snapshot()[10].model_dump_json()
    assert "hunter2" not in dumped
    assert "API_TOKEN" not in dumped


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file whatever its mode")
def test_falls_back_to_the_cmdline_when_environ_is_unreadable(machine):
    machine.add(FakeProcess(10, args=REAPER), environ={"SteamAppId": "1"})
    (machine.root / "10" / "environ").chmod(0)
    assert machine.snapshot()[10].steam_app_id == 1245620


def test_bytes_that_are_not_utf8_cannot_break_json(machine, tmp_path):
    # psutil decodes /proc with surrogateescape: a Latin-1 "é" arrives as a lone surrogate,
    # which pydantic accepts but cannot write as JSON.
    machine.add(FakeProcess(10, comm="caf\udce9", path="/opt/caf\udce9", args=["a", "\udce9.txt"]))
    info = machine.snapshot()[10]
    assert (info.name, info.exe, info.cmdline) == (
        "caf\ufffd",
        "/opt/caf\ufffd",
        ["a", "\ufffd.txt"],
    )
    info.model_dump_json()
    path = tmp_path / "odd.json"
    record_fixture(path, [info])
    assert load_fixture(path) == [scrub(info)]


def test_snapshot_reads_this_machine():
    mine = {proc.pid: proc for proc in snapshot()}
    me = mine[os.getpid()]
    assert me.uid == os.getuid()
    assert me.cmdline
    assert me.started_at <= time.time()
    assert all(proc.gpu_pct is None for proc in mine.values())
    assert not [proc for proc in mine.values() if proc.ppid == 2 and not proc.cmdline]


def test_cpu_pct_shows_a_busy_process_on_this_machine():
    sampler = ProcSampler()
    sampler.snapshot()
    deadline = time.monotonic() + 0.3
    while time.monotonic() < deadline:
        pass
    me = {proc.pid: proc for proc in sampler.snapshot()}[os.getpid()]
    assert me.cpu_pct > 20


# --- Scrubbing for fixtures ---------------------------------------------------------------


def test_scrub_writes_the_home_directory_as_tilde():
    args = [
        "/home/alice/.local/bin/tool",
        "--config=/home/alice/.config/tool.toml",
        "Z:\\home\\alice\\Games\\x.exe",  # Wine's spelling of the same folder
        "/home/alicex/notes",  # someone else's home
    ]
    clean = scrub(proc_with(args, exe="/home/alice/.local/bin/tool"), home=HOME)
    assert clean.exe == "~/.local/bin/tool"
    assert clean.cmdline == [
        "~/.local/bin/tool",
        "--config=~/.config/tool.toml",
        "Z:~\\Games\\x.exe",
        "/home/alicex/notes",
    ]


def test_scrub_keeps_the_executable_and_a_few_args():
    args = ["/usr/bin/app", *(f"--opt{i}" for i in range(20))]
    assert scrub(proc_with(args), home=HOME).cmdline == args[:4]


def test_scrub_caps_long_args_and_keeps_both_ends():
    long = "/usr/share/" + "x" * 300 + "/proton"
    [_, capped] = scrub(proc_with(["app", long]), home=HOME).cmdline
    assert len(capped) == MAX_ARG_LEN
    assert capped.startswith("/usr/share/xxx")
    assert capped.endswith("xxx/proton")
    assert "…" in capped


def test_scrub_keeps_what_game_detection_needs():
    clean = scrub(proc_with(REAPER, exe=REAPER[0]), home=HOME)
    assert clean.exe == "~/.local/share/Steam/ubuntu12_32/reaper"
    assert clean.cmdline == [
        "~/.local/share/Steam/ubuntu12_32/reaper",
        "SteamLaunch",
        "AppId=1245620",
        "--",
        "~/.local/share/Steam/steamapps/common/Proton 9.0 (Beta)/proton",
    ]


@pytest.mark.parametrize(
    "marker",
    [
        "SteamLaunch",
        "AppId=730",
        "~/.local/share/Steam/steamapps/common/Proton - Experimental/proton",
        "/usr/bin/wine64",
        "~/.steam/root/compatibilitytools.d/GE-Proton9-20/files/bin/wineserver",
        "/usr/bin/gamescope",
        "~/.local/share/Steam/ubuntu12_32/reaper",
    ],
)
def test_scrub_keeps_game_markers_beyond_the_first_few_args(marker):
    args = ["/usr/bin/launcher", "-a", "-b", "-c", "-d", "-e", marker, "-f"]
    assert scrub(proc_with(args), home=HOME).cmdline == [*args[:4], marker]


def test_scrub_keeps_at_most_max_args():
    args = ["/usr/bin/wine", *(f"wine-{i}" for i in range(50))]
    assert len(scrub(proc_with(args), home=HOME).cmdline) == MAX_ARGS


@pytest.mark.parametrize(
    ("arg", "expected"),
    [
        ("--token=abc123", REDACTED),
        ("--password=hunter2", REDACTED),
        ("Authorization: Bearer abc", REDACTED),
        ("alice@example.com", REDACTED),
        ("sk-proj-4f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c", REDACTED),
        ("https://example.com/reset?code=123456#top", "https://example.com/reset"),
        ("--app=https://example.com/watch?v=1&token=x", "--app=https://example.com/watch"),
        ("--type=renderer", "--type=renderer"),
    ],
)
def test_scrub_hides_args_that_look_secret(arg, expected):
    assert scrub(proc_with(["app", arg]), home=HOME).cmdline == ["app", expected]


def test_scrub_changes_nothing_but_exe_and_cmdline():
    proc = proc_with(REAPER, exe=REAPER[0], steam_app_id=1245620, cpu_pct=12.5)
    others = set(ProcInfo.model_fields) - {"exe", "cmdline"}
    assert scrub(proc, home=HOME).model_dump(include=others) == proc.model_dump(include=others)


# --- Fixtures -----------------------------------------------------------------------------


def test_a_recorded_fixture_loads_back_scrubbed(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", HOME)
    game = proc_with(REAPER, exe=REAPER[0], pid=20, steam_app_id=1245620)
    shell = proc_with(["/home/alice/bin/fish"], exe="/usr/bin/fish", pid=10)
    path = tmp_path / "new-folder" / "game.json"
    written = record_fixture(path, [game, shell])
    assert written == [scrub(shell, home=HOME), scrub(game, home=HOME)]  # by pid
    assert load_fixture(path) == written
    text = path.read_text()
    assert HOME not in text
    assert set(json.loads(text)) == {"ts", "procs"}


def test_records_and_reloads_this_machine(tmp_path):
    path = tmp_path / "live.json"
    written = record_fixture(path, interval=0.05)
    loaded = load_fixture(path)
    assert loaded == written
    assert os.getpid() in {proc.pid for proc in loaded}
    assert all(proc.uid == os.getuid() for proc in loaded)
    if len(Path.home().parts) > 1:
        assert str(Path.home()) not in path.read_text()


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("[]", id="a-bare-list"),
        pytest.param('{"ts": 1.0}', id="no-procs"),
        pytest.param('{"ts": 1.0, "procs": [], "environ": {}}', id="unknown-key"),
    ],
)
def test_load_fixture_rejects_other_json(tmp_path, text):
    path = tmp_path / "other.json"
    path.write_text(text)
    with pytest.raises(ValidationError):
        load_fixture(path)


# --- The table ----------------------------------------------------------------------------


def table_rows() -> list[ProcInfo]:
    return [
        proc_with(["/usr/bin/foot"], pid=1, name="foot", cpu_pct=0.5, rss_mb=30.0),
        proc_with(
            ["Z:\\game.exe", "-windowed"],
            pid=2,
            name="game.exe",
            cpu_pct=87.5,
            rss_mb=6144.0,
            steam_app_id=1245620,
        ),
        proc_with(["/usr/bin/sleep", "600"], pid=3, name="sleep", cpu_pct=0.0, rss_mb=1.0),
    ]


def test_table_lists_the_busiest_first():
    header, *rows = format_table(table_rows()).splitlines()
    assert header.split()[:3] == ["PID", "PPID", "CPU%"]
    assert "COMMAND" in header
    assert [int(row.split()[0]) for row in rows] == [2, 1, 3]
    assert "1245620" in rows[0]
    assert "app-foot-1.scope" in rows[0]
    assert "Z:\\game.exe -windowed" in rows[0]


def test_table_fits_the_terminal():
    lines = format_table(table_rows(), width=50, height=3).splitlines()
    assert len(lines) == 3
    assert all(len(line) <= 50 for line in lines)
    assert lines[-1] == "… 2 more"


# --- The command line ---------------------------------------------------------------------


def test_record_command_writes_a_fixture_and_one_line(tmp_path, capsys):
    path = tmp_path / "idle.json"
    assert main(["--record", str(path), "--interval", "0.05"]) == 0
    out = capsys.readouterr().out
    assert out.count("\n") == 1
    assert str(path) in out
    assert os.getpid() in {proc.pid for proc in load_fixture(path)}


def test_record_command_explains_a_path_it_cannot_write(tmp_path, capsys):
    blocker = tmp_path / "a-file"
    blocker.write_text("")
    assert main(["--record", str(blocker / "idle.json"), "--interval", "0.01"]) == 1
    err = capsys.readouterr().err
    assert str(blocker) in err
    assert "Traceback" not in err


def test_live_table_refreshes_until_ctrl_c(machine, monkeypatch, capsys):
    machine.add(FakeProcess(10, comm="foot", args=["foot"]))
    browser = machine.add(FakeProcess(11, comm="chromium", args=["/usr/lib/chromium/chromium"]))
    naps: list[float] = []

    def nap(seconds: float) -> None:
        naps.append(seconds)
        if len(naps) == 3:
            raise KeyboardInterrupt
        machine.now += seconds
        browser.cpu_s += seconds  # one busy core

    monkeypatch.setattr(procs, "ProcSampler", lambda: machine.sampler)
    monkeypatch.setattr(time, "sleep", nap)
    assert main(["--interval", "1.5"]) == 0
    out = capsys.readouterr().out
    assert naps == [1.5, 1.5, 1.5]
    assert out.count("COMMAND") == 2  # a frame after each of the first two naps
    assert "100.0" in out
    assert "foot" in out
    assert "\x1b[" not in out  # no screen clearing when the output is not a terminal


@pytest.mark.parametrize("interval", ["0", "-1", "soon", "inf"])
def test_interval_must_be_a_positive_number(interval, capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["--interval", interval])
    assert exit_info.value.code == 2
    assert "--interval" in capsys.readouterr().err


def start_live_table() -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-m", "warden.sensors.procs", "--interval", "0.2"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        # readline() can stop inside a multi-byte "…" of the table; communicate() then
        # decodes the bytes left over on their own, so a strict decoder would fail at random
        errors="replace",
    )


def first_line(child: subprocess.Popen[str]) -> str:
    assert child.stdout is not None
    ready, _, _ = select.select([child.stdout], [], [], 30)
    assert ready, "the live table printed nothing within 30 s"
    return child.stdout.readline()


def test_ctrl_c_ends_the_live_table_without_a_traceback():
    with start_live_table() as child:
        try:
            assert "processes" in first_line(child)
            child.send_signal(signal.SIGINT)
            _, err = child.communicate(timeout=30)
        finally:
            child.kill()  # only if a failed assertion left it running
    assert child.returncode == 0
    assert "Traceback" not in err


def test_a_closed_pipe_ends_the_live_table_without_a_traceback():
    with start_live_table() as child:
        try:
            first_line(child)
            assert child.stdout is not None and child.stderr is not None
            child.stdout.close()  # what `| head -1` does once it has its line
            child.wait(timeout=30)
            err = child.stderr.read()
        finally:
            child.kill()
    assert child.returncode == 0
    assert "Traceback" not in err
