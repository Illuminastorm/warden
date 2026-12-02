"""Per-process GPU use (Chunk 3). The DRM path runs on a fake /proc in tmp_path built from
the real fdinfo of Geometry Dash on the amdgpu iGPU (fixtures/fdinfo_game.txt: three fds
of one DRM client, id 160). The game was idle when sampled, so the second sample is the
same text with the engine counters bumped. NVIDIA runs on the real `nvidia-smi pmon -c 1`
output (no process rows) and on hand-written rows in the same format."""

import os
import re
from pathlib import Path

import pytest

from warden.models import ProcInfo
from warden.sensors import gpu
from warden.sensors.gpu import GpuSampler, nvidia_asleep, parse_fdinfo, parse_pmon, with_gpu

FIXTURES = Path(__file__).parent / "fixtures"
FDINFO = (FIXTURES / "fdinfo_game.txt").read_text()
PMON_EMPTY = (FIXTURES / "nvidia_pmon.txt").read_text()
GAME = 42443
GFX_NS = 17589335616
COMPUTE_NS = 4186077


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def blocks(text: str) -> list[str]:
    """The fixture is three fdinfo files run together; split them back at each driver line."""
    parts = re.split(r"(?m)^(?=drm-driver:)", text)
    return [part for part in parts if part.strip()]


def bump(text: str, gfx_ns: int = 0, compute_ns: int = 0) -> str:
    text = text.replace(f"drm-engine-gfx:\t{GFX_NS} ns", f"drm-engine-gfx:\t{GFX_NS + gfx_ns} ns")
    return text.replace(
        f"drm-engine-compute:\t{COMPUTE_NS} ns",
        f"drm-engine-compute:\t{COMPUTE_NS + compute_ns} ns",
    )


def write_pid(root: Path, pid: int, fds: dict[int, tuple[str, str]]) -> None:
    """``fds``: fd number → (link target, fdinfo text)."""
    (root / str(pid) / "fd").mkdir(parents=True, exist_ok=True)
    (root / str(pid) / "fdinfo").mkdir(parents=True, exist_ok=True)
    for fd, (target, info) in fds.items():
        link = root / str(pid) / "fd" / str(fd)
        if link.is_symlink():
            link.unlink()
        link.symlink_to(target)
        (root / str(pid) / "fdinfo" / str(fd)).write_text(f"pos:\t0\nflags:\t02100002\n{info}")


def write_game(root: Path, text: str) -> None:
    fds = {10 + i: ("/dev/dri/renderD128", block) for i, block in enumerate(blocks(text))}
    fds[3] = ("/home/alice/save.dat", "")  # not a DRM fd: never parsed
    write_pid(root, GAME, fds)


def sampler(root: Path, clock: Clock, nvidia=None) -> GpuSampler:
    return GpuSampler(proc_root=root, clock=clock, nvidia=nvidia)


# --- Parsing ------------------------------------------------------------------------------


def test_the_fixture_holds_three_fds_of_one_client():
    clients = parse_fdinfo(FDINFO)
    assert len(clients) == 3
    assert {c.key for c in clients} == {("amdgpu", "0000:06:00.0", "160")}
    assert clients[0].engines == {"gfx": GFX_NS, "compute": COMPUTE_NS}


def test_a_client_without_engine_counters_is_kept_without_engines():
    [client] = parse_fdinfo("drm-driver:\tnvidia-drm\ndrm-client-id:\t7\n")
    assert client.engines == {} and not client.has_usage


def test_intel_style_capacity_and_cycles_are_read():
    text = (
        "drm-driver:\txe\ndrm-client-id:\t3\ndrm-pdev:\t0000:00:02.0\n"
        "drm-cycles-rcs:\t500\ndrm-total-cycles-rcs:\t1000\n"
        "drm-engine-capacity-vcs:\t2\n"
    )
    [client] = parse_fdinfo(text)
    assert client.cycles == {"rcs": (500, 1000)}
    assert client.capacity == {"vcs": 2}


# --- The DRM fdinfo path ---------------------------------------------------------------


def test_first_sample_has_no_baseline_then_the_rate_appears(tmp_path):
    clock = Clock()
    write_game(tmp_path, FDINFO)
    s = sampler(tmp_path, clock)
    assert s.sample([GAME]) == {GAME: None}  # a client, but nothing to compare with yet
    clock.now += 2.0
    write_game(tmp_path, bump(FDINFO, gfx_ns=1_000_000_000, compute_ns=100_000_000))
    # gfx busy 1 s of 2 s; compute 0.1 s. The busiest engine counts, once per client.
    assert s.sample([GAME]) == {GAME: pytest.approx(50.0)}


def test_the_three_fds_sharing_a_client_id_are_counted_once(tmp_path):
    clock = Clock()
    write_game(tmp_path, FDINFO)
    s = sampler(tmp_path, clock)
    s.sample([GAME])
    clock.now += 1.0
    write_game(tmp_path, bump(FDINFO, gfx_ns=300_000_000))
    assert s.sample([GAME])[GAME] == pytest.approx(30.0)  # not 90


def test_an_idle_game_reads_zero(tmp_path):
    clock = Clock()
    write_game(tmp_path, FDINFO)
    s = sampler(tmp_path, clock)
    s.sample([GAME])
    clock.now += 1.0
    assert s.sample([GAME]) == {GAME: 0.0}


def test_a_client_shared_by_two_processes_counts_for_the_lower_pid(tmp_path):
    clock = Clock()
    write_game(tmp_path, FDINFO)
    write_pid(tmp_path, 42444, {5: ("/dev/dri/renderD128", blocks(FDINFO)[0])})
    s = sampler(tmp_path, clock)
    s.sample([GAME, 42444])
    clock.now += 1.0
    write_game(tmp_path, bump(FDINFO, gfx_ns=200_000_000))
    write_pid(tmp_path, 42444, {5: ("/dev/dri/renderD128", blocks(bump(FDINFO, 200_000_000))[0])})
    assert s.sample([42444, GAME]) == {GAME: pytest.approx(20.0), 42444: 0.0}


def test_a_process_without_drm_fds_reads_zero_once_the_path_works(tmp_path):
    clock = Clock()
    write_game(tmp_path, FDINFO)
    write_pid(tmp_path, 500, {1: ("/dev/pts/0", "")})
    s = sampler(tmp_path, clock)
    assert s.sample([GAME, 500])[500] == 0.0


def test_utilisation_is_capped_at_100_and_counter_resets_read_zero(tmp_path):
    clock = Clock()
    write_game(tmp_path, FDINFO)
    s = sampler(tmp_path, clock)
    s.sample([GAME])
    clock.now += 1.0
    write_game(tmp_path, bump(FDINFO, gfx_ns=5_000_000_000))
    assert s.sample([GAME])[GAME] == 100.0
    clock.now += 1.0
    write_game(tmp_path, FDINFO)  # the counter went backwards: a new client reused the id
    assert s.sample([GAME])[GAME] == 0.0


def test_capacity_divides_and_cycles_give_a_ratio(tmp_path):
    clock = Clock()

    def info(ns: int, cycles: int, total: int) -> str:
        return (
            "drm-driver:\ti915\ndrm-client-id:\t9\ndrm-pdev:\t0000:00:02.0\n"
            f"drm-engine-video:\t{ns} ns\ndrm-engine-capacity-video:\t2\n"
            f"drm-cycles-rcs:\t{cycles}\ndrm-total-cycles-rcs:\t{total}\n"
        )

    write_pid(tmp_path, 7, {4: ("/dev/dri/renderD128", info(0, 0, 0))})
    s = sampler(tmp_path, clock)
    s.sample([7])
    clock.now += 1.0
    # video: 1 s busy over 2 engines → 50 %; rcs: 250 of 1000 cycles → 25 %.
    write_pid(tmp_path, 7, {4: ("/dev/dri/renderD128", info(1_000_000_000, 250, 1000))})
    assert s.sample([7])[7] == pytest.approx(50.0)


def test_a_process_that_vanished_or_hides_its_fds_reads_none(tmp_path):
    clock = Clock()
    write_game(tmp_path, FDINFO)
    s = sampler(tmp_path, clock)
    assert s.sample([GAME, 31337])[31337] is None


def test_a_machine_without_gpu_stats_reads_none_everywhere(tmp_path):
    write_pid(tmp_path, 500, {1: ("/dev/pts/0", "")})
    write_pid(
        tmp_path, 501, {1: ("/dev/dri/card1", "drm-driver:\tnvidia-drm\ndrm-client-id:\t1\n")}
    )
    s = sampler(tmp_path, Clock())
    assert s.sample([500, 501]) == {500: None, 501: None}
    assert s.sample([]) == {}


def test_a_broken_nvidia_reader_fails_open(tmp_path):
    def broken() -> dict[int, float]:
        raise RuntimeError("driver gone")

    write_pid(tmp_path, 500, {1: ("/dev/pts/0", "")})
    assert sampler(tmp_path, Clock(), nvidia=broken).sample([500]) == {500: None}


# --- NVIDIA ------------------------------------------------------------------------------

PMON_ROWS = """\
# gpu         pid   type     sm    mem    enc    dec    jpg    ofa    command
# Idx           #    C/G      %      %      %      %      %      %    name
    0      42443     G     71     20      -      -      -      -    GeometryDash.ex
    0       1334     G      3      1      -      -      -      -    Hyprland
    0       9000     C      -      -      -      -      -      -    idle job
"""
PMON_OLD = """\
# gpu        pid  type    sm   mem   enc   dec   command
# Idx          #   C/G     %     %     %     %   name
    0      42443     G    40    10     0     0   game
    1      42443     C    30     5     0     0   game
"""


def test_pmon_with_no_processes_yields_nothing():
    assert parse_pmon(PMON_EMPTY) == {}


def test_pmon_rows_give_sm_use_per_pid():
    assert parse_pmon(PMON_ROWS) == {42443: 71.0, 1334: 3.0, 9000: 0.0}


def test_pmon_columns_come_from_the_header_and_gpus_add_up():
    assert parse_pmon(PMON_OLD) == {42443: 70.0}


def test_pmon_garbage_yields_nothing():
    assert parse_pmon("") == {}
    assert parse_pmon("NVIDIA-SMI has failed because it couldn't communicate\n") == {}


def test_nvidia_readings_are_added_to_drm_ones(tmp_path):
    clock = Clock()
    write_game(tmp_path, FDINFO)
    write_pid(tmp_path, 1334, {})
    s = sampler(tmp_path, clock, nvidia=lambda: parse_pmon(PMON_ROWS))
    first = s.sample([GAME, 1334])
    assert first == {GAME: 71.0, 1334: 3.0}  # DRM has no baseline yet; NVIDIA has a reading
    clock.now += 1.0
    write_game(tmp_path, bump(FDINFO, gfx_ns=100_000_000))
    assert s.sample([GAME])[GAME] == pytest.approx(81.0)


def test_nvidia_alone_works_without_drm(tmp_path):
    write_pid(tmp_path, 500, {})
    s = sampler(tmp_path, Clock(), nvidia=lambda: {})
    assert s.sample([500]) == {500: 0.0}


def nvidia_device(sys_root: Path, name: str, vendor: str, status: str) -> None:
    folder = sys_root / "bus" / "pci" / "devices" / name
    (folder / "power").mkdir(parents=True)
    (folder / "vendor").write_text(f"{vendor}\n")
    (folder / "class").write_text("0x030000\n")
    (folder / "power" / "runtime_status").write_text(f"{status}\n")


def test_a_suspended_nvidia_gpu_is_not_woken(tmp_path):
    nvidia_device(tmp_path, "0000:01:00.0", "0x10de", "suspended")
    nvidia_device(tmp_path, "0000:06:00.0", "0x1002", "active")
    assert nvidia_asleep(tmp_path) is True


def test_an_active_or_missing_nvidia_gpu_is_not_asleep(tmp_path):
    assert nvidia_asleep(tmp_path) is None  # no NVIDIA device at all
    nvidia_device(tmp_path, "0000:01:00.0", "0x10de", "active")
    assert nvidia_asleep(tmp_path) is False


def test_the_default_reader_skips_a_sleeping_gpu(tmp_path, monkeypatch):
    nvidia_device(tmp_path, "0000:01:00.0", "0x10de", "suspended")
    calls = []
    monkeypatch.setattr(gpu, "_run_pmon", lambda smi: calls.append(smi) or PMON_ROWS)
    reader = gpu.nvidia_reader(sys_root=tmp_path, use_nvml=False, smi="nvidia-smi")
    assert reader is not None
    assert reader() == {}
    assert calls == []


def test_the_default_reader_falls_back_to_pmon(tmp_path, monkeypatch):
    nvidia_device(tmp_path, "0000:01:00.0", "0x10de", "active")
    monkeypatch.setattr(gpu, "_run_pmon", lambda smi: PMON_ROWS)
    reader = gpu.nvidia_reader(sys_root=tmp_path, use_nvml=False, smi="nvidia-smi")
    assert reader is not None and reader()[42443] == 71.0


def test_no_nvidia_device_or_tool_means_no_reader(tmp_path):
    assert gpu.nvidia_reader(sys_root=tmp_path, use_nvml=False, smi="nvidia-smi") is None
    nvidia_device(tmp_path, "0000:01:00.0", "0x10de", "active")
    assert gpu.nvidia_reader(sys_root=tmp_path, use_nvml=False, smi=None) is None


# --- Filling ProcInfo and the doctor line -------------------------------------------------


def test_with_gpu_fills_gpu_pct():
    proc = ProcInfo(
        pid=GAME, ppid=1, uid=1000, name="Main", exe=None, cmdline=[], cgroup=None,
        cpu_pct=0.0, rss_mb=0.0, gpu_pct=None, started_at=0.0, steam_app_id=None,
    )  # fmt: skip
    [filled] = with_gpu([proc], {GAME: 12.5})
    assert filled.gpu_pct == 12.5
    assert with_gpu([proc], {}) == [proc]


def test_doctor_names_the_working_paths(tmp_path):
    write_game(tmp_path, FDINFO)
    nvidia_device(tmp_path / "sys", "0000:01:00.0", "0x10de", "suspended")
    lines = gpu.doctor(proc_root=tmp_path, sys_root=tmp_path / "sys", pids=[GAME], smi=None)
    text = "\n".join(lines)
    assert "DRM fdinfo: ok" in text and "amdgpu" in text
    assert "NVIDIA" in text and "asleep" in text


def test_doctor_on_a_machine_without_gpu_stats(tmp_path):
    lines = gpu.doctor(proc_root=tmp_path, sys_root=tmp_path, pids=[], smi=None)
    text = "\n".join(lines)
    assert "DRM fdinfo: no" in text
    assert "gpu_pct stays unknown" in text


def test_doctor_runs_on_this_machine_without_crashing():
    lines = gpu.doctor()
    assert lines and all(isinstance(line, str) for line in lines)
    assert os.getpid()  # nothing was signalled; doctor only reads
