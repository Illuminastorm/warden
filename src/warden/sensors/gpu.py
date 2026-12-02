"""Per-process GPU use: DRM fdinfo on AMD/Intel, NVML on NVIDIA (Chunk 3).

``GpuSampler().sample(pids)`` gives each pid's GPU use in percent of one GPU, or None when
it can't be known. Keep one sampler and call it on an interval, like ``ProcSampler``.

**DRM fdinfo** (amdgpu, i915, xe, msm, panfrost, …). Each of a process's fds that points at
``/dev/dri/*`` has an ``/proc/<pid>/fdinfo/<fd>`` with ``drm-client-id`` and busy counters:
``drm-engine-<engine>: <ns> ns`` (divided by ``drm-engine-capacity-<engine>`` when there
are several engines of that kind) or Intel xe's ``drm-cycles-<engine>`` over
``drm-total-cycles-<engine>``. Several fds (and processes) can share one client, so each
client, keyed by driver, PCI device and client id, counts once, for the lowest pid holding
it. A client's use is its busiest engine's share of the time since the last sample; a pid's
use is the sum over its clients, capped at 100. A client seen for the first time has nothing
to compare with: a pid whose clients are all new reads None. A pid with no DRM client
reads 0.0, once any process has shown DRM counters (before that, the path doesn't work on
this machine and everything reads None).

**NVIDIA.** The proprietary driver's fdinfo has no counters, so per-process use comes from
NVML (``nvidia-ml-py``, the optional ``nvidia`` extra) or, failing that, from
``nvidia-smi pmon -c 1`` (which takes about a second). On a laptop the dGPU sleeps when
idle, and asking it anything wakes it, so a dGPU whose PCI runtime status is
``suspended`` is not asked: nothing can be using it, and every pid reads 0.0 for it.
NVIDIA readings are added to the DRM ones.

Errors fail open: a reader that raises is logged and treated as unavailable for that
sample; nothing here ever signals or writes to a process.

``with_gpu(procs, readings)`` puts readings into ``ProcInfo.gpu_pct``; ``doctor()`` gives
the lines ``warden doctor`` prints about which GPU path works.
"""

import importlib.util
import logging
import os
import shutil
import subprocess
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from warden.models import ProcInfo
from warden.sensors.procs import PROC_ROOT

log = logging.getLogger(__name__)

SYS_ROOT = Path("/sys")
NVIDIA_VENDOR = "0x10de"
PMON_TIMEOUT_S = 5.0

type ClientKey = tuple[str, str, str]  # driver, PCI device, client id
type NvidiaReader = Callable[[], dict[int, float]]


@dataclass
class DrmClient:
    """One DRM client's counters, from one fdinfo block."""

    driver: str = ""
    pdev: str = ""
    client_id: str = ""
    engines: dict[str, int] = field(default_factory=dict)  # busy ns per engine
    cycles: dict[str, tuple[int, int]] = field(default_factory=dict)  # busy, total
    capacity: dict[str, int] = field(default_factory=dict)

    @property
    def key(self) -> ClientKey:
        return (self.driver, self.pdev, self.client_id)

    @property
    def has_usage(self) -> bool:
        return bool(self.engines or self.cycles)


def parse_fdinfo(text: str) -> list[DrmClient]:
    """The DRM clients in fdinfo text: one file, or several run together (each starts at
    its ``drm-driver`` line). Lines that aren't ``drm-*`` are skipped."""
    clients: list[DrmClient] = []
    current: DrmClient | None = None
    total_cycles: dict[str, int] = {}
    busy_cycles: dict[str, int] = {}

    def finish() -> None:
        if current is not None and current.client_id:
            for engine, busy in busy_cycles.items():
                current.cycles[engine] = (busy, total_cycles.get(engine, 0))
            clients.append(current)

    for line in text.splitlines():
        key, sep, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if not sep or not key.startswith("drm-"):
            continue
        if current is None or key == "drm-driver" or (key == "drm-client-id" and current.client_id):
            finish()
            current, total_cycles, busy_cycles = DrmClient(), {}, {}
        number = _leading_int(value)
        if key == "drm-driver":
            current.driver = value
        elif key == "drm-client-id":
            current.client_id = value
        elif key == "drm-pdev":
            current.pdev = value
        elif number is None:
            continue
        elif key.startswith("drm-engine-capacity-"):
            current.capacity[key.removeprefix("drm-engine-capacity-")] = max(number, 1)
        elif key.startswith("drm-engine-"):
            current.engines[key.removeprefix("drm-engine-")] = number
        elif key.startswith("drm-total-cycles-"):
            total_cycles[key.removeprefix("drm-total-cycles-")] = number
        elif key.startswith("drm-cycles-"):
            busy_cycles[key.removeprefix("drm-cycles-")] = number
    finish()
    return clients


def _leading_int(value: str) -> int | None:
    head = value.split(maxsplit=1)[0] if value else ""
    return int(head) if head.isdigit() else None


@dataclass
class _Seen:
    at: float
    client: DrmClient


class GpuSampler:
    """Keeps each DRM client's counters from one sample to the next. The keyword
    arguments let tests stand in for the machine: the /proc folder, the clock, and the
    NVIDIA reader (default: ``nvidia_reader()``, None when there is no NVIDIA GPU)."""

    def __init__(
        self,
        *,
        proc_root: Path = PROC_ROOT,
        clock: Callable[[], float] = time.monotonic,
        nvidia: NvidiaReader | Literal["auto"] | None = "auto",
    ) -> None:
        self._proc_root = proc_root
        self._clock = clock
        self._nvidia = nvidia_reader() if nvidia == "auto" else nvidia
        self._seen: dict[ClientKey, _Seen] = {}
        self._drm_works = False

    def sample(self, pids: Iterable[int]) -> dict[int, float | None]:
        """GPU use per pid, in percent; None where unknown. See the module docstring."""
        now = self._clock()
        wanted = sorted(set(pids))
        drm = self._sample_drm(wanted, now)
        nvidia = self._sample_nvidia()
        readings: dict[int, float | None] = {}
        for pid in wanted:
            value = drm[pid]
            if nvidia is not None:
                extra = nvidia.get(pid, 0.0)
                value = extra if value is None else value + extra
            readings[pid] = None if value is None else round(min(value, 100.0), 1)
        return readings

    def _sample_drm(self, pids: list[int], now: float) -> dict[int, float | None]:
        owned: dict[int, list[DrmClient] | None] = {}
        claimed: set[ClientKey] = set()
        for pid in pids:  # in pid order, so a shared client counts for the lowest pid
            clients = self._clients(pid)
            if clients is None:
                owned[pid] = None
                continue
            mine = []
            for client in clients:
                if client.has_usage and client.key not in claimed:
                    claimed.add(client.key)
                    mine.append(client)
            owned[pid] = mine
        self._drm_works = self._drm_works or bool(claimed)
        seen: dict[ClientKey, _Seen] = {}
        readings: dict[int, float | None] = {}
        for pid, clients in owned.items():
            if clients is None or not self._drm_works:
                readings[pid] = None
                continue
            rates = [self._rate(client, now) for client in clients]
            for client in clients:
                seen[client.key] = _Seen(now, client)
            known = [rate for rate in rates if rate is not None]
            readings[pid] = None if clients and not known else sum(known)
        self._seen = seen
        return readings

    def _clients(self, pid: int) -> list[DrmClient] | None:
        """The DRM clients behind a process's fds, or None if its fds can't be read."""
        folder = self._proc_root / str(pid)
        try:
            fds = os.listdir(folder / "fd")
        except OSError:
            return None
        clients = []
        for fd in fds:
            try:
                if not os.readlink(folder / "fd" / fd).startswith("/dev/dri/"):
                    continue
                text = (folder / "fdinfo" / fd).read_text(errors="replace")
            except OSError:
                continue  # closed since the folder was listed
            clients += parse_fdinfo(text)
        return clients

    def _rate(self, client: DrmClient, now: float) -> float | None:
        """The busiest engine's share since the last sample, in percent."""
        before = self._seen.get(client.key)
        if before is None or now <= before.at:
            return None
        wall_ns = (now - before.at) * 1e9
        shares = [0.0]
        for engine, busy in client.engines.items():
            if engine in before.client.engines:
                spent = busy - before.client.engines[engine]
                shares.append(spent / wall_ns / client.capacity.get(engine, 1))
        for engine, (busy, total) in client.cycles.items():
            if engine in before.client.cycles:
                old_busy, old_total = before.client.cycles[engine]
                if total > old_total:
                    share = (busy - old_busy) / (total - old_total)
                    shares.append(share / client.capacity.get(engine, 1))
        # A counter going backwards means a new client reused the id: it reads 0.
        return min(max(max(shares), 0.0) * 100, 100.0)

    def _sample_nvidia(self) -> dict[int, float] | None:
        if self._nvidia is None:
            return None
        try:
            return self._nvidia()
        except Exception:
            log.warning("NVIDIA GPU reading failed; treating it as unknown", exc_info=True)
            return None


def with_gpu(procs: Iterable[ProcInfo], readings: Mapping[int, float | None]) -> list[ProcInfo]:
    """``procs`` with ``gpu_pct`` set from ``readings``; pids without a reading keep theirs."""
    return [
        proc.model_copy(update={"gpu_pct": readings[proc.pid]}) if proc.pid in readings else proc
        for proc in procs
    ]


# --- NVIDIA -------------------------------------------------------------------------------


def nvidia_devices(sys_root: Path = SYS_ROOT) -> dict[str, str]:
    """NVIDIA display controllers on the PCI bus: address → runtime power status."""
    devices: dict[str, str] = {}
    root = sys_root / "bus" / "pci" / "devices"
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return devices
    for device in entries:
        try:
            vendor = (device / "vendor").read_text().strip()
            kind = (device / "class").read_text().strip()
        except OSError:
            continue
        if vendor != NVIDIA_VENDOR or not kind.startswith("0x03"):
            continue
        try:
            devices[device.name] = (device / "power" / "runtime_status").read_text().strip()
        except OSError:
            devices[device.name] = "unknown"
    return devices


def nvidia_asleep(sys_root: Path = SYS_ROOT) -> bool | None:
    """True if every NVIDIA GPU is runtime-suspended, False if one is awake, None if
    there is no NVIDIA GPU."""
    devices = nvidia_devices(sys_root)
    if not devices:
        return None
    return all(status == "suspended" for status in devices.values())


def parse_pmon(text: str) -> dict[int, float]:
    """SM use per pid from ``nvidia-smi pmon -c 1``, summed over GPUs. The columns come
    from the header line (``# gpu pid type sm mem …``); "-" reads 0."""
    columns: list[str] | None = None
    usage: dict[int, float] = {}
    for line in text.splitlines():
        if line.startswith("#"):
            names = line.lstrip("#").split()
            if columns is None and "pid" in names and "sm" in names:
                columns = names
            continue
        if columns is None:
            continue
        fields = line.split(maxsplit=len(columns) - 1)
        if len(fields) < columns.index("sm") + 1:
            continue
        pid_text, sm_text = fields[columns.index("pid")], fields[columns.index("sm")]
        if not pid_text.isdigit():
            continue
        sm = float(sm_text) if sm_text.replace(".", "", 1).isdigit() else 0.0
        usage[int(pid_text)] = usage.get(int(pid_text), 0.0) + sm
    return usage


def _run_pmon(smi: str) -> str:
    return subprocess.run(
        [smi, "pmon", "-c", "1"],
        capture_output=True,
        text=True,
        timeout=PMON_TIMEOUT_S,
        check=True,
    ).stdout


def _nvml_available() -> bool:
    return importlib.util.find_spec("pynvml") is not None


def nvidia_reader(
    *,
    sys_root: Path = SYS_ROOT,
    use_nvml: bool = True,
    smi: str | Literal["auto"] | None = "auto",
) -> NvidiaReader | None:
    """A function reading NVIDIA per-process use, or None when there is no NVIDIA GPU or
    no way to read it. It tries NVML, then ``nvidia-smi pmon``, and returns ``{}`` without
    asking while every NVIDIA GPU sleeps."""
    if not nvidia_devices(sys_root):
        return None
    tool = shutil.which("nvidia-smi") if smi == "auto" else smi
    nvml = use_nvml and _nvml_available()
    if not nvml and tool is None:
        return None
    state: dict[str, Any] = {}

    def read() -> dict[int, float]:
        if nvidia_asleep(sys_root):
            return {}
        if nvml and state.get("nvml") is not False:
            try:
                if "nvml" not in state:
                    state["nvml"] = _NvmlReader()
                return state["nvml"].read()
            except Exception:
                if tool is None:
                    raise
                log.info("NVML unavailable; falling back to nvidia-smi pmon", exc_info=True)
                state["nvml"] = False
        assert tool is not None
        return parse_pmon(_run_pmon(tool))

    return read


class _NvmlReader:  # pragma: no cover - needs an NVIDIA GPU and nvidia-ml-py
    """Per-process SM use from NVML, since the previous read."""

    def __init__(self) -> None:
        import pynvml

        self._nvml: Any = pynvml
        pynvml.nvmlInit()
        count = pynvml.nvmlDeviceGetCount()
        self._handles = [pynvml.nvmlDeviceGetHandleByIndex(i) for i in range(count)]
        self._since = [0] * count

    def read(self) -> dict[int, float]:
        usage: dict[int, float] = {}
        for i, handle in enumerate(self._handles):
            try:
                samples = self._nvml.nvmlDeviceGetProcessUtilization(handle, self._since[i])
            except self._nvml.NVMLError_NotFound:
                continue  # no samples since the last read
            for sample in samples:
                usage[sample.pid] = usage.get(sample.pid, 0.0) + float(sample.smUtil)
                self._since[i] = max(self._since[i], int(sample.timeStamp))
        return usage


# --- warden doctor ------------------------------------------------------------------------


def doctor(
    *,
    proc_root: Path = PROC_ROOT,
    sys_root: Path = SYS_ROOT,
    pids: Iterable[int] | None = None,
    smi: str | Literal["auto"] | None = "auto",
) -> list[str]:
    """Lines for ``warden doctor`` saying which GPU path works. It only reads /proc and
    /sys: it never wakes a sleeping GPU, and doesn't run nvidia-smi."""
    if pids is None:
        pids = _own_pids(proc_root)
    sampler = GpuSampler(proc_root=proc_root, nvidia=None)
    devices: set[str] = set()
    for pid in sorted(pids):
        for client in sampler._clients(pid) or []:
            if client.has_usage:
                devices.add(f"{client.driver} {client.pdev}".strip())
    lines = []
    if devices:
        lines.append(f"GPU: DRM fdinfo: ok ({', '.join(sorted(devices))})")
    else:
        lines.append("GPU: DRM fdinfo: no engine counters seen (no AMD/Intel client running, "
                     "or a driver without fdinfo stats)")  # fmt: skip
    nvidia = nvidia_devices(sys_root)
    tool = shutil.which("nvidia-smi") if smi == "auto" else smi
    if not nvidia:
        lines.append("GPU: NVIDIA: no device")
    else:
        if _nvml_available():
            how = "NVML (nvidia-ml-py)" + (", falling back to nvidia-smi pmon" if tool else "")
        elif tool:
            how = "nvidia-smi pmon (install the `nvidia` extra for NVML)"
        else:
            how = "no way to read it: install nvidia-utils, or `uv sync --extra nvidia`"
        states = ", ".join(f"{addr} {status}" for addr, status in sorted(nvidia.items()))
        lines.append(f"GPU: NVIDIA ({states}): {how}")
        if all(status == "suspended" for status in nvidia.values()):
            lines.append("GPU: NVIDIA is asleep: not asked until it wakes, so it stays asleep")
    if not devices and not (nvidia and (tool or _nvml_available())):
        lines.append("GPU: no GPU path works here: gpu_pct stays unknown (None)")
    return lines


def _own_pids(proc_root: Path) -> list[int]:
    uid = os.getuid()
    pids = []
    try:
        entries = list(os.scandir(proc_root))
    except OSError:
        return pids
    for entry in entries:
        try:
            if entry.name.isdigit() and entry.stat().st_uid == uid:
                pids.append(int(entry.name))
        except OSError:
            continue
    return pids
