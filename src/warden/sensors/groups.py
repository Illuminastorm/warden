"""Group processes into apps and filter out system noise (Chunk 2).

``group(procs)`` is pure: it reads nothing but the ``ProcInfo`` it is given.

**Which processes count.** Those in a systemd scope under the user's ``app.slice``
(``/user.slice/user-<uid>.slice/user@<uid>.service/app.slice/…/<name>.scope``), which is
where GNOME, KDE and uwsm (Omarchy) start apps. User services (``*.service``), the
session, background and init units, other users and ``system.slice`` are left out, and so
is the compositor, which runs as a service there.

On a plain login (Sway, i3 or ``startx`` from a tty, without uwsm) the compositor or window
manager and all it starts sit in the login session's scope (``session-N.scope``), while
Chromium, Electron and Flatpak apps, and anything run with ``systemd-run --user --scope``,
sit in scopes of their own. So a login session's scope that runs a desktop (a compositor or
window manager in ``DESKTOPS``) is grouped too, beside the app scopes, split by process
tree. Left out of it: the session plumbing (X server, window manager, compositor, login
shell), whatever the desktop runs under (``dbus-run-session sway``), and the desktop's own
helpers (a bar, wallpaper, nag dialog, idle daemon or lock screen: Sway's, i3's, X11's)
with everything they run. A session scope with no desktop in it is never grouped: an ssh login, a tty with only
a shell, or uwsm's leftovers (the login shell, uwsm and its ``systemctl --wait``), since
uwsm runs the compositor as a service. An X server alone doesn't make a session count,
because Warden must be able to name the window manager it keeps out.

**How they are grouped.** The primary key is the scope: one scope, one app, with the
scope's unit name as ``app_id``. Three corrections follow, each seen on a real machine:

1. *Left-behind children.* Chromium and Electron apps move their main process into a new
   scope named for its pid (``app-org.chromium.Chromium-46469.scope``) after the zygotes
   and renderers have been forked, so those stay in the scope the app was started in. A
   process whose parent sits in a scope named for that parent follows the parent, with its
   descendants, and so does an orphaned helper (a crash handler) from the same scope whose
   program lies in the same folder as one that followed. A process in a scope named for
   *itself* never follows: that is Steam starting a game in a scope of its own.
2. *Terminals.* A scope holding a terminal emulator, or an interactive shell, is split by
   process tree: each program started from a shell is its own app (the top-most process
   below the terminal and shells, with its descendants), keyed ``pid-<pid>`` (not
   the start time: psutil's reading of it jitters by a second between processes).
   The terminal and its shells stay one app and keep the scope's id, so the id doesn't
   change when something is started in it. A terminal that runs a program directly
   (``foot -e btop``) goes with that program, since it is that program's window.
3. *Names.* An app is named after its top process, looking through a launching shell
   script (``bash steam.sh`` → ``steam``). A Steam game is named after its folder under
   ``steamapps/common`` (a Proton game's exe has a comm like "Main"), else
   ``steam app <id>``.

**Game markers** come from ``warden.sensors.games`` (Chunk 3) and ``gpu_pct`` is the sum
of the processes' readings, None when none is known (fill them with
``warden.sensors.gpu.with_gpu`` first).

**own_scope** is True only when the app is the only thing in exactly one scope, so
freezing that scope freezes the app and nothing else. Apps split out of a terminal, apps
spread over two scopes and anything in a login session's scope get False.

``python -m warden.sensors.groups`` prints the apps live, with GPU use and
game markers (or from ``--fixture PATH``, without GPU).
"""

import argparse
import os
import re
import shutil
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import NoReturn

from warden.models import App, ProcInfo
from warden.sensors.games import detect_markers, is_game_likely

APP_SCOPE = re.compile(
    r"/user\.slice/user-(?P<uid>\d+)\.slice/user@(?P=uid)\.service/app\.slice/"
    r"(?:[^/]+\.slice/)*(?P<leaf>[^/]+\.scope)"
)
SESSION_SCOPE = re.compile(r"/user\.slice/user-(?P<uid>\d+)\.slice/(?P<leaf>session-[^/]+\.scope)")
_STEAM_GAME_DIR = re.compile(r"(?i)steamapps[\\/]common[\\/]([^\\/]+)[\\/]")
# Folders under steamapps/common that hold Steam's own tools, not games.
_STEAM_TOOL_DIR = re.compile(r"(?i)^(proton\b|steamlinuxruntime|steam linux runtime|steamworks)")

TERMINALS = frozenset({
    "alacritty", "blackbox", "contour", "cool-retro-term", "foot", "footclient", "ghostty",
    "gnome-terminal", "gnome-terminal-server", "guake", "kgx", "kitty", "konsole",
    "lxterminal", "ptyxis", "ptyxis-agent", "qterminal", "rio", "rxvt", "sakura", "st",
    "terminator", "termite", "tilda", "tilix", "urxvt", "warp", "warp-terminal", "wezterm",
    "wezterm-gui", "xfce4-terminal", "xterm", "yakuake",
})  # fmt: skip
SHELLS = frozenset({
    "ash", "bash", "csh", "dash", "elvish", "fish", "ksh", "mksh", "nu", "osh", "sh",
    "tcsh", "xonsh", "yash", "zsh",
})  # fmt: skip
MULTIPLEXERS = frozenset({"abduco", "dtach", "screen", "SCREEN", "tmux", "tmux: server", "zellij"})
# The desktop itself: a compositor or window manager. A login session's scope that runs one
# is grouped beside the app scopes. An X server alone doesn't count: Warden groups a
# session only when it can name the desktop it must keep out.
DESKTOPS = frozenset({
    "awesome", "bspwm", "cage", "dwm", "fluxbox", "gnome-shell", "herbstluftwm", "Hyprland",
    "i3", "icewm", "kwin_wayland", "kwin_x11", "labwc", "mutter", "niri", "openbox", "qtile",
    "river", "sway", "wayfire", "weston", "xfwm4", "xmonad",
    # less common ones: a session whose window manager isn't named here is left unsensed
    "2bwm", "berry", "budgie-wm", "cinnamon", "compiz", "cosmic-comp", "ctwm", "cwm", "dwl",
    "e16", "enlightenment", "evilwm", "fvwm", "fvwm3", "gala", "hikari", "jwm", "leftwm",
    "marco", "metacity", "miracle-wm", "muffin", "pekwm", "ratpoison", "sawfish", "spectrwm",
    "twm", "wmaker", "xmonad-x86_64-linux",
})  # fmt: skip
# What starts or runs a graphical session: never an app in a login session's scope.
SESSION_PLUMBING = DESKTOPS | frozenset({
    "X", "Xorg", "Xorg.bin", "Xwayland", "agetty", "dbus-daemon", "dbus-launch", "gdm",
    "gnome-session", "gnome-session-binary", "lightdm", "login", "sddm", "sddm-helper",
    "start-hyprland", "startplasma-wayland", "startplasma-x11", "startx", "systemd", "uwsm",
    "xinit",
    "compton", "picom", "xcompmgr",  # X11 compositors run beside the window manager
})  # fmt: skip
# Parts of the desktop that the compositor, or its config, starts in a login session: a bar,
# a wallpaper, a dialog, an idle daemon, a lock screen (acting on that would lock the user out).
# In a login session's scope they, and all they run (a bar's status line), are never apps.
SESSION_HELPERS = frozenset({
    "swaybar", "swaybg", "swayidle", "swaylock", "swaynag",
    "hypridle", "hyprlock", "i3bar", "i3lock", "i3nagbar", "light-locker", "slock",
    "xautolock", "xidlehook", "xscreensaver", "xsecurelock", "xss-lock",
})  # fmt: skip
# Launchers a name looks through when they start exactly one program.
_WRAPPERS = SHELLS | {"env", "gtk-launch", "nohup", "setsid", "systemd-run", "uwsm", "uwsm-app"}

type _Unit = str  # a scope's unit name, e.g. "app-steam-app322170-42266.scope"


@dataclass(frozen=True)
class _Group:
    """One app before it becomes an App: its unit, its top process, its members."""

    unit: _Unit
    root: int
    pids: frozenset[int]
    keeps_unit_id: bool


def group(procs: Iterable[ProcInfo]) -> list[App]:
    """The apps among ``procs``, sorted by ``app_id``. See the module docstring."""
    by_pid = {proc.pid: proc for proc in procs}
    home, sessions = _home_units(by_pid)
    if not home:
        return []
    unit_of = _follow_moved_parents(by_pid, home, sessions)
    members: dict[_Unit, set[int]] = defaultdict(set)
    for pid, unit in unit_of.items():
        members[unit].add(pid)
    groups = [
        g for unit, pids in members.items() for g in _split(unit, pids, by_pid, unit in sessions)
    ]
    scope_size = Counter(home.values())
    apps = [_to_app(g, by_pid, home, scope_size, sessions) for g in groups]
    return sorted(apps, key=lambda app: app.app_id)


def _home_units(by_pid: dict[int, ProcInfo]) -> tuple[dict[int, _Unit], frozenset[_Unit]]:
    """Each candidate process's own scope, and which of those are login sessions. App scopes
    are keyed by their unit name, and a login session's scope, counted only when it runs a
    desktop (``DESKTOPS``), by its whole path."""
    home: dict[int, _Unit] = {}
    sessions: dict[_Unit, list[int]] = defaultdict(list)
    for pid, proc in by_pid.items():
        if proc.cgroup is None:
            continue
        if (match := APP_SCOPE.fullmatch(proc.cgroup)) and int(match["uid"]) == proc.uid:
            home[pid] = match["leaf"]
        elif (match := SESSION_SCOPE.fullmatch(proc.cgroup)) and int(match["uid"]) == proc.uid:
            sessions[proc.cgroup].append(pid)
    desktops = frozenset(
        unit for unit, pids in sessions.items() if any(by_pid[p].name in DESKTOPS for p in pids)
    )
    for unit in desktops:
        home.update(dict.fromkeys(sessions[unit], unit))
    return home, desktops


def _named_for(unit: _Unit, pid: int) -> bool:
    """A scope systemd made for one process carries its pid: ``app-…-<pid>.scope``."""
    return unit.endswith(f"-{pid}.scope")


def _follow_moved_parents(
    by_pid: dict[int, ProcInfo], home: dict[int, _Unit], sessions: frozenset[_Unit]
) -> dict[int, _Unit]:
    """The unit each process is grouped in: its own, unless it was left behind by a parent
    that moved to a scope of its own (correction 1 in the module docstring)."""
    unit_of: dict[int, _Unit] = {}
    followed: dict[_Unit, dict[str, _Unit]] = defaultdict(dict)  # left unit → exe dir → unit

    def named_for(unit: _Unit, pid: int) -> bool:  # session-7.scope isn't pid 7's
        return unit not in sessions and _named_for(unit, pid)

    def resolve(pid: int) -> _Unit:
        if pid in unit_of:
            return unit_of[pid]
        unit_of[pid] = home[pid]  # a guard against ppid loops; replaced below
        proc = by_pid[pid]
        parent = proc.ppid
        if parent in home and parent != pid:
            if home[parent] == home[pid]:
                unit_of[pid] = resolve(parent)
            elif named_for(home[parent], parent) and not named_for(home[pid], pid):
                unit_of[pid] = resolve(parent)
                if (folder := _program_dir(proc)) is not None:
                    followed[home[pid]][folder] = unit_of[pid]
        return unit_of[pid]

    for pid in sorted(home):
        resolve(pid)
    # Orphaned helpers whose program sits beside one that followed its parent.
    for pid in sorted(home):
        proc = by_pid[pid]
        if proc.ppid in home or unit_of[pid] != home[pid]:
            continue
        folder = _program_dir(proc)
        if folder is not None and folder in followed.get(home[pid], {}):
            target = followed[home[pid]][folder]
            for member in sorted(home):
                if _descends_within(member, pid, by_pid, home):
                    unit_of[member] = target
    return unit_of


def _descends_within(
    pid: int, ancestor: int, by_pid: dict[int, ProcInfo], home: dict[int, _Unit]
) -> bool:
    """Is ``pid`` ``ancestor`` or below it, without leaving ``ancestor``'s scope?"""
    seen: set[int] = set()
    while pid in home and pid not in seen and home[pid] == home[ancestor]:
        if pid == ancestor:
            return True
        seen.add(pid)
        pid = by_pid[pid].ppid
    return False


def _program_dir(proc: ProcInfo) -> str | None:
    """The folder of the process's program, unless it is a shared ``bin`` folder."""
    if not proc.exe or not proc.exe.startswith(("/", "~")):
        return None
    folder = PurePosixPath(proc.exe).parent
    return None if folder.name in ("bin", "sbin") else str(folder)


def _is_terminal(proc: ProcInfo) -> bool:
    return proc.name in TERMINALS


def _is_host(proc: ProcInfo, session: bool) -> bool:
    """A process that hosts programs rather than being one: terminal, shell, multiplexer,
    and in a login session's scope, what starts the session and the desktop's helpers."""
    host = proc.name in TERMINALS or proc.name in SHELLS or proc.name in MULTIPLEXERS
    return host or (session and (proc.name in SESSION_PLUMBING or proc.name in SESSION_HELPERS))


def _desktop_ancestors(pids: set[int], by_pid: dict[int, ProcInfo]) -> set[int]:
    """The processes a login session's desktop runs under, whatever their names
    (``dbus-run-session sway``): part of the session, never an app holding the desktop."""
    above: set[int] = set()
    for pid in pids:
        if by_pid[pid].name in DESKTOPS:
            parent = by_pid[pid].ppid
            while parent in pids and parent not in above:
                above.add(parent)
                parent = by_pid[parent].ppid
    return above


def _is_interactive_shell(proc: ProcInfo) -> bool:
    """A shell with nothing to run but options (``bash``, ``-zsh``, ``fish -l``)."""
    return proc.name in SHELLS and all(arg.startswith("-") for arg in proc.cmdline[1:])


def _split(unit: _Unit, pids: set[int], by_pid: dict[int, ProcInfo], session: bool) -> list[_Group]:
    """The apps in one unit: the whole unit, or split by process tree (correction 2). A login
    session's scope is always split, and what runs the desktop is left out of it."""
    children: dict[int, list[int]] = defaultdict(list)
    roots = []
    for pid in sorted(pids):
        parent = by_pid[pid].ppid
        if parent in pids and parent != pid:
            children[parent].append(pid)
        else:
            roots.append(pid)
    primary = min(roots or sorted(pids), key=lambda pid: (by_pid[pid].started_at, pid))
    split = (
        session
        or any(_is_terminal(by_pid[pid]) for pid in pids)
        or _is_interactive_shell(by_pid[primary])
    )
    if not split:
        return [_Group(unit, primary, frozenset(pids), keeps_unit_id=True)]

    owner: dict[int, int] = {}  # pid → the top process of its app
    host_only: set[int] = set()  # tops of a terminal's (or shell's) own group
    above_desktop = _desktop_ancestors(pids, by_pid) if session else set()

    def is_host(pid: int) -> bool:
        return pid in above_desktop or _is_host(by_pid[pid], session)

    def walk(pid: int, top_host: int | None, terminal: int | None, app: int | None) -> None:
        proc = by_pid[pid]
        if app is None and session and proc.name in SESSION_HELPERS:
            return  # part of the desktop: it and its whole subtree are left out
        if app is None and not is_host(pid):
            app = pid
        if app is not None:
            owner[pid] = app
        else:
            if terminal is None and _is_terminal(proc):
                terminal = pid
            top = terminal if terminal is not None else top_host if top_host is not None else pid
            owner[pid] = top
            host_only.add(top)
            top_host = top
        for child in children[pid]:
            walk(child, top_host, terminal, app)

    for root in roots:
        walk(root, None, None, None)
    # A terminal running one program directly (`foot -e btop`) is that program's window.
    for pid in sorted(pids):
        kids = children[pid]
        if pid in owner and _is_terminal(by_pid[pid]) and len(kids) == 1 and not is_host(kids[0]):
            owner[pid] = kids[0]
    tops: dict[int, set[int]] = defaultdict(set)
    for pid, top in owner.items():
        tops[top].add(pid)
    groups = []
    for top, members in tops.items():
        if session and top in host_only and not any(_is_terminal(by_pid[p]) for p in members):
            continue  # the login shell, X server or window manager
        keeps = not session and primary in members
        groups.append(_Group(unit, top, frozenset(members), keeps_unit_id=keeps))
    return groups


def _to_app(
    g: _Group,
    by_pid: dict[int, ProcInfo],
    home: dict[int, _Unit],
    scope_size: Counter[_Unit],
    sessions: frozenset[_Unit],
) -> App:
    members = [by_pid[pid] for pid in sorted(g.pids)]
    root = by_pid[g.root]
    app_id = g.unit if g.keeps_unit_id else f"pid-{root.pid}"
    scopes = {home[pid] for pid in g.pids}
    own_scope = g.unit not in sessions and scopes == {g.unit}
    own_scope = own_scope and scope_size[g.unit] == len(g.pids)
    gpu = [proc.gpu_pct for proc in members if proc.gpu_pct is not None]
    app = App(
        app_id=app_id,
        name=_name(root, g.pids, by_pid),
        pids=[proc.pid for proc in members],
        cpu_pct=round(sum(proc.cpu_pct for proc in members), 1),
        rss_mb=round(sum(proc.rss_mb for proc in members), 1),
        gpu_pct=round(sum(gpu), 1) if gpu else None,
        is_game_likely=False,
        game_markers=[],
        first_seen=min(proc.started_at for proc in members),
        own_scope=own_scope,
    )
    markers = detect_markers(app, members + _outside(g.pids, by_pid))
    return app.model_copy(
        update={"game_markers": markers, "is_game_likely": is_game_likely(markers)}
    )


def _outside(pids: frozenset[int], by_pid: dict[int, ProcInfo]) -> list[ProcInfo]:
    """The app's ancestors outside it, for the markers that count there."""
    found = []
    seen = set(pids)
    for pid in sorted(pids):
        parent = by_pid[pid].ppid
        while parent in by_pid and parent not in seen:
            seen.add(parent)
            found.append(by_pid[parent])
            parent = by_pid[parent].ppid
    return found


def _name(root: ProcInfo, pids: frozenset[int], by_pid: dict[int, ProcInfo]) -> str:
    """A human name for the app (correction 3 in the module docstring)."""
    if root.steam_app_id is not None:
        return steam_game_name(by_pid[pid] for pid in sorted(pids)) or (
            f"steam app {root.steam_app_id}"
        )
    proc = root
    seen = {proc.pid}
    while proc.name in _WRAPPERS:
        kids = [p for p in pids if by_pid[p].ppid == proc.pid and p not in seen]
        if len(kids) != 1:
            break
        proc = by_pid[kids[0]]
        seen.add(proc.pid)
    return proc.name


def steam_game_name(procs: Iterable[ProcInfo]) -> str | None:
    """The game's folder under ``steamapps/common``, the one most of ``procs`` name in
    their command lines, leaving out Proton and the Steam runtimes."""
    counts: Counter[str] = Counter()
    for proc in procs:
        for arg in proc.cmdline:
            for folder in _STEAM_GAME_DIR.findall(arg):
                if not _STEAM_TOOL_DIR.match(folder):
                    counts[folder] += 1
    return counts.most_common(1)[0][0] if counts else None


# --- python -m warden.sensors.groups ------------------------------------------------------


def format_apps(apps: Iterable[App]) -> str:
    """One line per app, busiest first."""
    rows = sorted(apps, key=lambda app: (-app.cpu_pct, -app.rss_mb, app.app_id))
    lines = [
        f"{'CPU%':>6} {'RSS MB':>8} {'GPU%':>5} {'PIDS':>4} OWN  {'NAME':<24} {'MARKERS':<40} APP_ID"
    ]
    for app in rows:
        gpu = "-" if app.gpu_pct is None else f"{app.gpu_pct:.1f}"
        markers = ",".join(app.game_markers) or "-"
        lines.append(
            f"{app.cpu_pct:>6.1f} {app.rss_mb:>8.1f} {gpu:>5} {len(app.pids):>4} "
            f"{'yes' if app.own_scope else 'no ':<4} {_fit(app.name, 24)} {_fit(markers, 40)} {app.app_id}"
        )
    return "\n".join(lines)


def _fit(text: str, width: int) -> str:
    return (text if len(text) <= width else text[: width - 1] + "…").ljust(width)


def main(argv: Sequence[str] | None = None) -> int:
    """``python -m warden.sensors.groups``: the app table live, or from a fixture."""
    parser = argparse.ArgumentParser(
        prog="python -m warden.sensors.groups",
        description="Show your processes grouped into apps (Ctrl-C quits).",
    )
    parser.add_argument("--fixture", metavar="PATH", type=Path, help="group a recorded fixture")
    parser.add_argument("--interval", metavar="SECONDS", type=float, default=2.0)
    args = parser.parse_args(argv)
    try:
        if args.fixture is not None:
            from warden.sensors.procs import load_fixture

            print(format_apps(group(load_fixture(args.fixture))))
            return 0
        _watch(args.interval)
    except KeyboardInterrupt:
        return 0
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0


def _watch(interval: float) -> NoReturn:
    from warden.sensors.gpu import GpuSampler, with_gpu
    from warden.sensors.procs import ProcSampler

    sampler, gpu = ProcSampler(), GpuSampler()
    gpu.sample([proc.pid for proc in sampler.snapshot()])  # primes both baselines
    tty = sys.stdout.isatty()
    while True:
        time.sleep(interval)
        procs = sampler.snapshot()
        apps = group(with_gpu(procs, gpu.sample([proc.pid for proc in procs])))
        width, _ = shutil.get_terminal_size((160, 48))
        status = f"warden · {len(apps)} apps · {time.strftime('%H:%M:%S')} · Ctrl-C quits"
        table = "\n".join(line[:width] for line in format_apps(apps).splitlines())
        print(f"\x1b[H\x1b[2J{status}\n{table}" if tty else f"{status}\n{table}\n", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
