"""Processes Warden must never act on: ``is_protected()`` (Chunk 2).

A process is protected unless every one of these holds:

- it belongs to the current user (real UID, as ``ProcInfo.uid`` or the owner of
  ``/proc/<pid>``), and is not PID 1;
- it is not Warden: not this process and not one of its ancestors (stopping the terminal
  or ``uv`` that runs Warden would stall it);
- its cgroup is a scope in that user's ``app.slice``, where desktops start apps, or the
  user's login session scope (``session-N.scope``, where a plain Sway, i3 or ``startx``
  login runs its apps) for a process that is not a shell, session plumbing (X server,
  compositor, window manager, login) or one of the desktop's helpers (Sway's bar,
  wallpaper, swaynag, idle daemon, lock screen). Everything else is protected:
  ``system.slice``, user services, ``session.slice`` (where uwsm, GNOME and KDE run the
  compositor), ``background.slice``, ``init.scope``, another user's slice, and an unknown
  cgroup.

``group()`` leaves out more of a session scope than this check does: a session with no
desktop in it (an ssh login, uwsm's leftovers) and whatever the desktop runs under
(``dbus-run-session sway``). Telling those apart takes the whole snapshot, and no app is
ever made of them, so this per-process check doesn't repeat them. The other way round, a
process that ``group()`` puts in an app from a session scope is refused here only for its
name: a shell there (a terminal's, or one an app runs) looks like the login shell, so no
action is taken on that app.

Names are untrusted, so a name never removes protection, and inside an app scope it never
adds any either: a game that calls itself "Hyprland" is still a game.

``is_protected(app)`` re-reads each of the app's pids from ``/proc`` (owner, cgroup, comm)
rather than trusting the snapshot, since a pid may have been reused by now. Pids that have
exited are skipped; an app with none left, or with any pid that can't be read or is
protected, is protected. When in doubt, Warden takes no action (fail open).
"""

import os
from collections.abc import Callable, Collection
from pathlib import Path

from warden.models import App, ProcInfo
from warden.sensors.groups import (
    APP_SCOPE,
    SESSION_HELPERS,
    SESSION_PLUMBING,
    SESSION_SCOPE,
    SHELLS,
)
from warden.sensors.procs import PROC_ROOT, _parse_cgroup

COMM_LEN = 15  # the kernel cuts /proc/<pid>/comm to this many characters
_SESSION_KEEP_OFF = frozenset(
    name[:COMM_LEN] for name in SESSION_PLUMBING | SESSION_HELPERS | SHELLS
)


def is_protected(
    target: App | ProcInfo,
    *,
    uid: int | None = None,
    self_pids: Collection[int] | None = None,
    proc_root: Path = PROC_ROOT,
    owner: Callable[[int], int] | None = None,
) -> bool:
    """True if Warden must not act on ``target``; see the module docstring.

    The keyword arguments let tests stand in for the machine: the user (default: ours),
    Warden's own pids (default: this process and its ancestors), the folder to read
    ``<pid>/cgroup`` and ``<pid>/comm`` from, and how to find a pid's owner.
    """
    uid = os.getuid() if uid is None else uid
    warden = _warden_pids() if self_pids is None else set(self_pids)
    if isinstance(target, ProcInfo):
        return _protected(target.pid, target.uid, target.cgroup, target.name, uid, warden)
    if owner is None:
        owner = _owner_reader(proc_root)
    alive = 0
    for pid in target.pids:
        try:
            pid_uid = owner(pid)
            cgroup = _parse_cgroup((proc_root / str(pid) / "cgroup").read_text(errors="replace"))
            name = (proc_root / str(pid) / "comm").read_text(errors="replace").rstrip("\n")
        except (FileNotFoundError, ProcessLookupError):
            continue  # exited since the snapshot
        except OSError:
            return True
        if _protected(pid, pid_uid, cgroup, name, uid, warden):
            return True
        alive += 1
    return alive == 0


def _protected(
    pid: int, pid_uid: int, cgroup: str | None, name: str, uid: int, warden: set[int]
) -> bool:
    if pid_uid != uid or pid <= 1 or pid in warden or cgroup is None:
        return True
    if (match := APP_SCOPE.fullmatch(cgroup)) and int(match["uid"]) == uid:
        return False
    if (match := SESSION_SCOPE.fullmatch(cgroup)) and int(match["uid"]) == uid:
        return name[:COMM_LEN] in _SESSION_KEEP_OFF
    return True


def _owner_reader(proc_root: Path) -> Callable[[int], int]:
    def owner(pid: int) -> int:
        return (proc_root / str(pid)).stat().st_uid

    return owner


def _warden_pids() -> set[int]:
    """This process and its ancestors, read from the real /proc."""
    pids: set[int] = set()
    pid = os.getpid()
    while pid > 1 and pid not in pids:
        pids.add(pid)
        try:
            stat = (PROC_ROOT / str(pid) / "stat").read_text()
        except OSError:
            break
        # The comm in parentheses may itself hold spaces or ")": split after the last ")".
        pid = int(stat.rsplit(")", 1)[1].split()[1])
    return pids
