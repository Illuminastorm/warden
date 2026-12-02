"""Snapshot of the current user's processes as ProcInfo (Chunk 1).

``snapshot()`` reads every process whose real and effective UID are the caller's (so not a
setuid helper running as root), skips kernel threads, and fills one ``ProcInfo`` each;
``gpu_pct`` stays None for Chunk 3 to fill. A process that exits mid-read or is a zombie is
left out, and a detail psutil is denied (``AccessDenied``) is left blank: ``exe`` None,
``cmdline`` empty, ``rss_mb`` or ``cpu_pct`` 0.0. Neither case is logged.

- ``cpu_pct``: share of one CPU used since the previous snapshot, as in ``top``, so three
  busy cores read 300. A process seen for the first time has nothing to compare with and
  reads 0.0, so keep one ``ProcSampler`` and call it on an interval.
- ``cgroup``: the cgroup v2 path (the ``0::`` line of ``/proc/<pid>/cgroup``), or the
  ``name=systemd`` path on a cgroup v1 host.
- ``steam_app_id``: ``SteamAppId`` or ``STEAM_COMPAT_APP_ID`` from ``/proc/<pid>/environ``
  when it is readable (that key is extracted and the rest discarded), else ``AppId=<n>``
  after ``SteamLaunch`` in the cmdline, as Steam's reaper has it.

``record_fixture(path)`` writes a snapshot as JSON that is safe to commit (see
``scrub()``), and ``load_fixture(path)`` reads one back. From a shell::

    uv run python -m warden.sensors.procs                    # live table until Ctrl-C
    uv run python -m warden.sensors.procs --record out.json  # one scrubbed snapshot
"""

import argparse
import functools
import math
import os
import re
import shutil
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import NoReturn

import psutil

from warden.models import ProcInfo, WardenModel

PROC_ROOT = Path("/proc")
KTHREADD_PID = 2  # the parent of every kernel thread
MIB = 1024 * 1024
DEFAULT_INTERVAL_S = 2.0

# What scrub() keeps of a cmdline.
KEEP_ARGS = 3  # args after the executable
MAX_ARGS = 12  # tokens in all, game markers included
MAX_ARG_LEN = 100  # characters per token, and for exe
REDACTED = "<redacted>"

# Environment keys holding a Steam app id, in order of preference, each with its pattern.
_STEAM_ENV = [
    (key, re.compile(rb"(?:\A|\0)" + key + rb"=(\d{1,10})(?:\0|\Z)"))
    for key in (b"SteamAppId", b"STEAM_COMPAT_APP_ID")
]
_STEAM_LAUNCH_APP_ID = re.compile(r"AppId=(\d{1,10})")
_SURROGATE = re.compile("[\ud800-\udfff]")
# Args that game detection (Chunk 3) needs: Steam's launch args, the Proton/Wine chain.
_GAME_MARKER = re.compile(r"(?i)proton|wine|gamescope|reaper|^steamlaunch$|^appid=\d+$")
_URL_TAIL = re.compile(r"([a-z][a-z0-9+.-]*://[^\s?#]*)[?#]\S*", re.IGNORECASE)
_SECRET = re.compile(
    r"(?i)token|secret|passw|bearer|cookie|credential|api[-_]?key|auth"
    r"|[^\s@/]+@[^\s@/]+\.[a-z]{2,}"  # an e-mail address
    r"|(?=[\w+=.-]*\d)(?=[\w+=.-]*[a-z])[\w+=.-]{32,}"  # a long opaque run: key, hash or id
)

# CPU seconds used and the clock reading, per (pid, start time), at the last snapshot.
type _CpuSeen = dict[tuple[int, float], tuple[float, float]]


class ProcSampler:
    """Reads the current user's processes, keeping the CPU baseline from one snapshot to
    the next. The module docstring says what each field holds.

    The keyword arguments let tests stand in for the machine: whose processes to read, the
    folder holding each ``<pid>/cgroup`` and ``<pid>/environ``, which pids to look at (by
    default, those whose ``<pid>`` folder there belongs to ``uid``), how to open a process
    (``psutil.Process``, or anything with the same methods), and the clock.
    """

    def __init__(
        self,
        *,
        uid: int | None = None,
        proc_root: Path = PROC_ROOT,
        list_pids: Callable[[], Iterable[int]] | None = None,
        open_process: Callable[[int], psutil.Process] = psutil.Process,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._uid = os.getuid() if uid is None else uid
        self._proc_root = proc_root
        self._list_pids = self._own_pids if list_pids is None else list_pids
        self._open_process = open_process
        self._clock = clock
        # Keyed by start time as well as pid, so a reused pid starts a fresh baseline.
        self._cpu_seen: _CpuSeen = {}

    def snapshot(self) -> list[ProcInfo]:
        """The current user's processes, in pid order."""
        cpu_seen: _CpuSeen = {}
        procs: list[ProcInfo] = []
        for pid in self._list_pids():
            try:
                info = self._read(pid, cpu_seen)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                # Gone (a ZombieProcess is a NoSuchProcess too), or we may not see its owner.
                continue
            if info is not None:
                procs.append(info)
        self._cpu_seen = cpu_seen
        return procs

    def _own_pids(self) -> list[int]:
        """Pids whose ``/proc/<pid>`` folder belongs to our UID. The kernel gives that folder
        the process's effective UID (kernel threads show root), as procps relies on, so
        other users' processes are never opened; ``_read`` still checks the real UID."""
        pids = []
        with os.scandir(self._proc_root) as entries:
            for entry in entries:
                if not entry.name.isdigit():
                    continue
                try:
                    if entry.stat().st_uid == self._uid:
                        pids.append(int(entry.name))
                except OSError:
                    continue  # exited since the folder was listed
        return sorted(pids)

    def _read(self, pid: int, cpu_seen: _CpuSeen) -> ProcInfo | None:
        """One process, or None when it isn't ours or is a kernel thread."""
        proc = self._open_process(pid)
        with proc.oneshot():
            uids = proc.uids()
            if uids.real != self._uid or uids.effective != self._uid:
                return None
            ppid = proc.ppid()
            cmdline = [_clean(arg) for arg in _or_blank(proc.cmdline, [])]
            if _is_kernel_thread(pid, ppid, cmdline):
                return None
            name = _clean(proc.name())
            started_at = proc.create_time()
            exe = _clean(_or_blank(proc.exe, ""))
            rss = _or_blank(lambda: proc.memory_info().rss, 0)
            times = _or_blank(proc.cpu_times, None)
        busy_s = None if times is None else times.user + times.system
        return ProcInfo(
            pid=pid,
            ppid=ppid,
            uid=self._uid,
            name=name,
            exe=exe or None,  # psutil says "" when it can't tell
            cmdline=cmdline,
            cgroup=self._cgroup(pid),
            cpu_pct=self._cpu_pct((pid, started_at), busy_s, cpu_seen),
            rss_mb=round(rss / MIB, 1),
            gpu_pct=None,  # Chunk 3 fills it
            started_at=started_at,
            steam_app_id=self._steam_app_id(pid, cmdline),
        )

    def _cpu_pct(self, key: tuple[int, float], busy_s: float | None, cpu_seen: _CpuSeen) -> float:
        """Share of one CPU used since the last snapshot; 0.0 with nothing to compare."""
        if busy_s is None:
            return 0.0
        now = self._clock()
        cpu_seen[key] = (busy_s, now)
        if key not in self._cpu_seen:
            return 0.0
        busy_before, before = self._cpu_seen[key]
        if now <= before:
            return 0.0
        return round(max(0.0, (busy_s - busy_before) / (now - before) * 100), 1)

    def _cgroup(self, pid: int) -> str | None:
        try:
            text = (self._proc_root / str(pid) / "cgroup").read_bytes().decode(errors="replace")
        except OSError:
            return None
        return _parse_cgroup(text)

    def _steam_app_id(self, pid: int, cmdline: list[str]) -> int | None:
        try:
            environ = (self._proc_root / str(pid) / "environ").read_bytes()
        except OSError:
            environ = b""  # not ours to read, or gone: the cmdline may still say
        app_id = _app_id_from_environ(environ)
        return app_id if app_id is not None else _app_id_from_cmdline(cmdline)


_shared = ProcSampler()


def snapshot() -> list[ProcInfo]:
    """The current user's processes, from one sampler shared by every caller in this
    process: ``cpu_pct`` covers the time since the previous call, and is 0.0 on the first."""
    return _shared.snapshot()


def _or_blank[T](read: Callable[[], T], blank: T) -> T:
    """A detail of a process, or ``blank`` when psutil is denied it."""
    try:
        return read()
    except psutil.AccessDenied:
        return blank


def _clean(text: str) -> str:
    """psutil decodes /proc with surrogateescape, so bytes that aren't UTF-8 arrive as lone
    surrogates. Pydantic accepts them but can't write them as JSON; they become U+FFFD."""
    return _SURROGATE.sub("\ufffd", text)


def _is_kernel_thread(pid: int, ppid: int, cmdline: list[str]) -> bool:
    """kthreadd and the threads it starts. A program the kernel launches (modprobe, a core
    dump handler) is kthreadd's child too, but has a command line."""
    return KTHREADD_PID in (pid, ppid) and not cmdline


def _parse_cgroup(text: str) -> str | None:
    """The cgroup v2 path (the ``0::`` line), else the cgroup v1 ``name=systemd`` path."""
    v1_path = None
    for line in text.splitlines():
        hierarchy, _, rest = line.partition(":")
        controllers, _, path = rest.partition(":")
        if hierarchy == "0" and not controllers:
            return path or None
        if controllers == "name=systemd":
            v1_path = path
    return v1_path or None


def _app_id(digits: bytes | str) -> int | None:
    """A Steam app id is a positive 32-bit number."""
    app_id = int(digits)
    return app_id if 0 < app_id < 2**32 else None


def _app_id_from_environ(environ: bytes) -> int | None:
    for key, pattern in _STEAM_ENV:
        # The substring test is a fast scan, and most processes fail it. The pattern opens
        # with an alternation, so on its own it would step through every byte.
        if key in environ and (match := pattern.search(environ)):
            app_id = _app_id(match[1])
            if app_id is not None:
                return app_id
    return None


def _app_id_from_cmdline(cmdline: list[str]) -> int | None:
    """``AppId=<n>`` after ``SteamLaunch``: ``reaper SteamLaunch AppId=1245620 -- …``."""
    if "SteamLaunch" not in cmdline:
        return None
    for arg in cmdline[cmdline.index("SteamLaunch") + 1 :]:
        if arg == "--":
            break
        if match := _STEAM_LAUNCH_APP_ID.fullmatch(arg):
            return _app_id(match[1])
    return None


# --- Fixtures -----------------------------------------------------------------------------


class ProcFixture(WardenModel):
    """A recorded snapshot as stored on disk: what ``record_fixture`` writes."""

    ts: float  # when it was recorded (Unix time), to set against ProcInfo.started_at
    procs: list[ProcInfo]


def record_fixture(
    path: str | os.PathLike[str],
    procs: Iterable[ProcInfo] | None = None,
    *,
    interval: float = DEFAULT_INTERVAL_S,
) -> list[ProcInfo]:
    """Write processes to ``path`` as a JSON fixture that is safe to commit, and return
    what was written: each process passed through ``scrub()``, in pid order.

    Without ``procs`` it records this machine: it primes a fresh ``ProcSampler``, waits
    ``interval`` seconds so ``cpu_pct`` means something, and snapshots again. Missing
    folders are created, and an existing file is replaced.
    """
    if procs is None:
        sampler = ProcSampler()
        sampler.snapshot()
        time.sleep(interval)
        procs = sampler.snapshot()
    fixture = ProcFixture(ts=time.time(), procs=sorted(map(scrub, procs), key=_by_pid))
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(fixture.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return fixture.procs


def load_fixture(path: str | os.PathLike[str]) -> list[ProcInfo]:
    """The processes in a fixture that ``record_fixture`` wrote. Raises
    ``pydantic.ValidationError`` for a file that isn't one."""
    return ProcFixture.model_validate_json(Path(path).read_bytes()).procs


def _by_pid(proc: ProcInfo) -> int:
    return proc.pid


def scrub(proc: ProcInfo, home: str | None = None) -> ProcInfo:
    """A copy of ``proc`` that is safe to commit in a test fixture.

    - The home directory (``home``, by default the current user's) becomes ``~`` in
      ``exe`` and ``cmdline``, also in Wine's spelling: ``Z:\\home\\alice`` becomes ``Z:~``.
    - The cmdline keeps the executable, the next ``KEEP_ARGS`` args, and any later arg that
      game detection (Chunk 3) needs: ``SteamLaunch``, ``AppId=<n>``, or one naming proton,
      wine, wineserver, gamescope or reaper; ``MAX_ARGS`` in all.
    - URLs lose their query and fragment, an arg that looks secret (a token, password,
      e-mail address or long opaque string) becomes ``REDACTED``, and each arg and the exe
      is capped at ``MAX_ARG_LEN`` characters, keeping both ends.

    Every other field is unchanged; none of them holds anything else from the environment.
    """
    unhome = _home_remover(str(Path.home()) if home is None else home)
    args = [unhome(arg) for arg in proc.cmdline]
    kept = [arg for i, arg in enumerate(args) if i <= KEEP_ARGS or _GAME_MARKER.search(arg)]
    return proc.model_copy(
        update={
            "exe": None if proc.exe is None else _cap(unhome(proc.exe)),
            "cmdline": [_cap(_hide_secrets(arg)) for arg in kept[:MAX_ARGS]],
        }
    )


@functools.cache
def _home_remover(home: str) -> Callable[[str], str]:
    """Replaces ``home`` with ``~``, also by its real path (``/home`` may link to
    ``/var/home``) and in Wine's ``\\home\\alice`` spelling; ``/home/alicex`` is left alone."""
    spellings: set[str] = set()
    for path in (home.rstrip("/"), os.path.realpath(home)):
        if path.startswith("/") and len(path) > 1:  # never "/" itself, which is in every path
            spellings |= {path, path.replace("/", "\\")}
    if not spellings:
        return lambda text: text
    alternatives = "|".join(map(re.escape, sorted(spellings, key=len, reverse=True)))
    pattern = re.compile(rf"(?:{alternatives})(?![\w.-])")
    return lambda text: pattern.sub("~", text)


def _hide_secrets(arg: str) -> str:
    arg = _URL_TAIL.sub(r"\1", arg)
    return REDACTED if _SECRET.search(arg) else arg


def _cap(text: str) -> str:
    """At most MAX_ARG_LEN characters, keeping both ends: a path's tail names the program."""
    if len(text) <= MAX_ARG_LEN:
        return text
    head = (MAX_ARG_LEN - 1) // 2
    return f"{text[:head]}…{text[head + 1 - MAX_ARG_LEN :]}"


# --- The table and the command line -------------------------------------------------------

_HEADER = (
    f"{'PID':>7} {'PPID':>7} {'CPU%':>6} {'RSS MB':>8} {'STEAM':>8}  "
    f"{'NAME':<16} {'CGROUP':<28} COMMAND"
)


def format_table(
    procs: Iterable[ProcInfo], *, width: int | None = None, height: int | None = None
) -> str:
    """A ``top``-like table, busiest first: at most ``height`` lines, the header and a
    closing "… N more" line included, each cut to ``width`` characters."""
    unhome = _home_remover(str(Path.home()))
    rows = sorted(procs, key=lambda proc: (-proc.cpu_pct, -proc.rss_mb, proc.pid))
    lines = [_HEADER, *(_row(proc, unhome) for proc in rows)]
    if height is not None and len(lines) > max(height, 2):
        shown = max(height, 2) - 1
        lines = [*lines[:shown], f"… {len(lines) - shown} more"]
    if width is not None:
        lines = [line[:width] for line in lines]
    return "\n".join(lines)


def _row(proc: ProcInfo, unhome: Callable[[str], str]) -> str:
    steam = "-" if proc.steam_app_id is None else str(proc.steam_app_id)
    scope = "-" if proc.cgroup is None else (proc.cgroup.rsplit("/", 1)[-1] or "/")
    command = unhome(" ".join(proc.cmdline)) if proc.cmdline else f"[{proc.name}]"
    return (
        f"{proc.pid:>7} {proc.ppid:>7} {proc.cpu_pct:>6.1f} {proc.rss_mb:>8.1f} {steam:>8}  "
        f"{_fit(proc.name, 16)} {_fit(scope, 28)} {command}"
    )


def _fit(text: str, width: int) -> str:
    return (text if len(text) <= width else text[: width - 1] + "…").ljust(width)


def main(argv: Sequence[str] | None = None) -> int:
    """``python -m warden.sensors.procs``: the live table, or ``--record PATH``."""
    args = _parser().parse_args(argv)
    try:
        if args.record is not None:
            return _record(args.record, args.interval)
        _watch(args.interval)
    except KeyboardInterrupt:  # Ctrl-C is how the table ends, but it aborts a recording
        if sys.stdout.isatty():
            print()  # the shell prompt starts on its own line, not after the echoed ^C
        return 0 if args.record is None else 130
    except BrokenPipeError:  # the reader went away (`| head`): nothing left to do
        # Point stdout at /dev/null so the flush at exit can't fail a second time.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0


def _watch(interval: float) -> NoReturn:
    sampler = ProcSampler()
    tty = sys.stdout.isatty()
    if tty:
        print(f"Measuring CPU use for {interval:g} s…", flush=True)
    sampler.snapshot()  # primes the CPU baseline: the first frame comes an interval later
    while True:
        time.sleep(interval)
        procs = sampler.snapshot()
        width, height = shutil.get_terminal_size((160, 48))
        status = (
            f"warden · {len(procs)} processes of uid {os.getuid()} · "
            f"{time.strftime('%H:%M:%S')} · every {interval:g} s · Ctrl-C quits"
        )
        table = format_table(procs, width=width, height=height - 2 if tty else None)
        if tty:
            print(f"\x1b[H\x1b[2J{status[:width]}\n{table}", flush=True)
        else:
            print(f"{status}\n{table}\n", flush=True)


def _record(path: Path, interval: float) -> int:
    try:
        procs = record_fixture(path, interval=interval)
    except OSError as error:
        print(f"warden.sensors.procs: could not record to {path}: {error}", file=sys.stderr)
        return 1
    steam = sum(proc.steam_app_id is not None for proc in procs)
    print(f"Recorded {len(procs)} processes ({steam} with a Steam app id) to {path}")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m warden.sensors.procs",
        description="Show your processes live (Ctrl-C quits), or record them as a fixture.",
    )
    parser.add_argument(
        "--record",
        metavar="PATH",
        type=Path,
        help="measure CPU for one interval, write one snapshot to PATH, scrubbed so it is "
        "safe to commit, and exit",
    )
    parser.add_argument(
        "--interval",
        metavar="SECONDS",
        type=_seconds,
        default=DEFAULT_INTERVAL_S,
        help=f"time between refreshes, and the window CPU use is measured over "
        f"(default: {DEFAULT_INTERVAL_S:g})",
    )
    return parser


def _seconds(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not (math.isfinite(value) and value > 0):
        raise argparse.ArgumentTypeError(f"expected a number of seconds above 0, not {text!r}")
    return value


if __name__ == "__main__":
    raise SystemExit(main())
