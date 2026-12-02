"""Game markers: Steam app ids and Proton/Wine/gamescope ancestry (Chunk 3).

``detect_markers(app, procs)`` lists the evidence that ``app`` is a game, in this order:

- ``steam_app_id=<n>``: the app's top process carries a Steam app id, or most of its
  processes do. ``ProcInfo.steam_app_id`` already holds it (from ``SteamAppId`` /
  ``STEAM_COMPAT_APP_ID`` in the environment, else ``SteamLaunch AppId=<n>`` in the
  cmdline; see ``warden.sensors.procs``). The Steam client has one helper carrying the id
  of the game it launched, which doesn't make Steam the game.
- ``steam_launch``: Steam's reaper (``reaper SteamLaunch AppId=… -- …``).
- ``proton``: a program run from a Proton folder, or the ``proton`` script itself.
- ``wine``: a Windows program (``*.exe``) or Wine's loader.
- ``wineserver``, ``gamescope``.

All but the first also count when found in an ancestor outside the app (a game started
inside gamescope, say). Only a process's own program (its exe, comm and first two args)
is looked at, never its other arguments, so ``nvim proton.txt`` is not Proton. Names are
untrusted: a marker only makes an app look more like a game, never less.

``is_game_likely(markers)`` is True when there is any marker.
"""

import re
from collections.abc import Iterable

from warden.models import App, ProcInfo

GAMESCOPE = frozenset({"gamescope", "gamescope-wl", "gamescopereaper"})
_PROTON = re.compile(r"(?i)(?:^|[/\\])proton(?:$|[ /\\-])")
_WINE_LOADER = re.compile(r"(?i)^wine(?:64)?(?:-preloader)?$")
_MAX_DEPTH = 64  # ancestors looked through, in case of a ppid loop


def detect_markers(app: App, procs: Iterable[ProcInfo]) -> list[str]:
    """The game markers of ``app``, whose processes are looked up in ``procs``."""
    by_pid = {proc.pid: proc for proc in procs}
    members = [by_pid[pid] for pid in app.pids if pid in by_pid]
    if not members:
        return []
    markers = []
    if (app_id := _steam_app_id(members)) is not None:
        markers.append(f"steam_app_id={app_id}")
    found = {kind for proc in [*members, *_ancestors(members, by_pid)] for kind in _kinds(proc)}
    markers += [kind for kind in ("steam_launch", "proton", "wine", "wineserver", "gamescope")
                if kind in found]  # fmt: skip
    return markers


def is_game_likely(markers: list[str]) -> bool:
    return bool(markers)


def _steam_app_id(members: list[ProcInfo]) -> int | None:
    """The app id on the app's top process, else the one most of its processes carry."""
    pids = {proc.pid for proc in members}
    tops = [proc for proc in members if proc.ppid not in pids]
    top = min(tops or members, key=lambda proc: (proc.started_at, proc.pid))
    if top.steam_app_id is not None:
        return top.steam_app_id
    ids = [proc.steam_app_id for proc in members if proc.steam_app_id is not None]
    for app_id in set(ids):
        if ids.count(app_id) * 2 > len(members):
            return app_id
    return None


def _ancestors(members: list[ProcInfo], by_pid: dict[int, ProcInfo]) -> list[ProcInfo]:
    """Processes above the app's own, outside it."""
    inside = {proc.pid for proc in members}
    found: dict[int, ProcInfo] = {}
    for proc in members:
        pid = proc.ppid
        for _ in range(_MAX_DEPTH):
            if pid in inside or pid in found or pid not in by_pid:
                break
            found[pid] = by_pid[pid]
            pid = by_pid[pid].ppid
    return list(found.values())


def _basename(path: str) -> str:
    return re.split(r"[/\\]", path)[-1]


def _kinds(proc: ProcInfo) -> set[str]:
    """The markers one process's own program shows."""
    kinds = set()
    program = [proc.exe or "", *proc.cmdline[:2]]
    names = {
        proc.name,
        _basename(proc.exe or ""),
        _basename(proc.cmdline[0] if proc.cmdline else ""),
    }
    if "SteamLaunch" in proc.cmdline:
        kinds.add("steam_launch")
    if any(_PROTON.search(part) for part in program):
        kinds.add("proton")
    if any(name.lower().endswith(".exe") or _WINE_LOADER.match(name) for name in names):
        kinds.add("wine")
    if "wineserver" in names:
        kinds.add("wineserver")
    if names & GAMESCOPE:
        kinds.add("gamescope")
    return kinds
