"""Login session scopes beside app scopes: which ``session-N.scope`` is grouped, and how.

A login session's scope is grouped by process tree, beside the app scopes, when it runs a
desktop: a compositor or window manager Warden knows by name (``groups.DESKTOPS``). On a
plain login (Sway, i3 or ``startx`` without uwsm) the desktop and everything it starts sit
in that scope, while Chromium, Electron, Flatpak and ``systemd-run --scope`` apps sit in
scopes of their own. Until this change one such app hid every app in the session scope.

The snapshots are drawn in the shape the real fixtures have (``idle.json`` and friends, from
this uwsm/Hyprland machine) and the Chunk 17 runs saw: only the user's processes (``login``
and ``sshd-session``'s monitor run as root, so they are absent and their children's ppid
points nowhere), real cgroup paths, start times as psutil reports them, cmdlines as
``procs.scrub`` keeps them. Orphans on a tty login go to PID 1 (no subreaper there), so
i3's double-forked children, Xwayland and Chromium's crashpad handlers have ppid 1.
"""

from pathlib import Path

import pytest

from warden.models import App, ProcInfo
from warden.protect import is_protected
from warden.sensors.groups import DESKTOPS, SESSION_PLUMBING, group
from warden.sensors.procs import load_fixture

FIXTURES = Path(__file__).parent / "fixtures"
USER = "/user.slice/user-1000.slice"
MANAGER = f"{USER}/user@1000.service"
SWAY_SESSION = f"{USER}/session-2.scope"  # tty1
I3_SESSION = f"{USER}/session-3.scope"  # tty1, another boot
TTY_SESSION = f"{USER}/session-5.scope"  # tty2
SSH_SESSION = f"{USER}/session-7.scope"
UWSM_SESSION = f"{USER}/session-1.scope"  # as recorded in idle.json
CHROMIUM_SCOPE = "app-org.chromium.Chromium-1402.scope"
FLATPAK_SCOPE = "app-flatpak-com.discordapp.Discord-1400.scope"
RUN_SCOPE = "run-r5f0c3a9e1d2b4c6a8e0f1a2b3c4d5e6f.scope"


def proc(
    pid: int,
    ppid: int,
    name: str,
    cgroup: str,
    started_at: float,
    *cmdline: str,
    exe: str | None = "",
    rss_mb: float = 10.0,
) -> ProcInfo:
    return ProcInfo(
        pid=pid,
        ppid=ppid,
        uid=1000,
        name=name,
        exe=f"/usr/bin/{name}" if exe == "" else exe,
        cmdline=list(cmdline) or [name],
        cgroup=cgroup,
        cpu_pct=0.0,
        rss_mb=rss_mb,
        gpu_pct=None,
        started_at=started_at,
        steam_app_id=None,
    )


def services(t0: float) -> list[ProcInfo]:
    """The user manager and a few of its services, there on every login."""
    return [
        proc(1105, 1, "systemd", f"{MANAGER}/init.scope", t0 + 0.38,
             "/usr/lib/systemd/systemd", "--user", exe="/usr/lib/systemd/systemd"),
        proc(1107, 1105, "(sd-pam)", f"{MANAGER}/init.scope", t0 + 0.39, "(sd-pam)", exe=None),
        proc(1116, 1105, "dbus-broker-launch", f"{MANAGER}/session.slice/dbus-broker.service",
             t0 + 0.49, "/usr/bin/dbus-broker-launch", "--scope", "user"),
        proc(1117, 1116, "dbus-broker", f"{MANAGER}/session.slice/dbus-broker.service",
             t0 + 0.5, "dbus-broker", "--log", "11"),
        proc(1118, 1105, "pipewire", f"{MANAGER}/session.slice/pipewire.service", t0 + 0.5),
        proc(1121, 1105, "wireplumber", f"{MANAGER}/session.slice/wireplumber.service", t0 + 0.53),
    ]  # fmt: skip


def chromium(t0: float, parent: int, session: str) -> list[ProcInfo]:
    """Chromium started from the desktop: the main process moved itself into
    ``app-org.chromium.Chromium-<pid>.scope`` after forking its zygotes, network service and
    crashpad handlers, which stayed in the login session's scope (as in browser.json)."""
    scope = f"{MANAGER}/app.slice/{CHROMIUM_SCOPE}"
    lib = "/usr/lib/chromium"
    crashpad = f"{lib}/chrome_crashpad_handler"
    zygote = (f"{lib}/chromium", "--type=zygote", "--crashpad-handler-pid=1404")

    def c(pid: int, ppid: int, cgroup: str, dt: float, *args: str) -> ProcInfo:
        return proc(pid, ppid, "chromium", cgroup, t0 + dt, f"{lib}/chromium", *args,
                    exe=f"{lib}/chromium")  # fmt: skip

    return [
        c(1402, parent, scope, 0.0, "--ozone-platform=wayland"),
        proc(1404, 1, "chrome_crashpad_handler", session, t0 + 0.16, crashpad,
             "--monitor-self", "--monitor-self-annotation=ptype=crashpad-handler", exe=crashpad),
        proc(1406, 1, "chrome_crashpad_handler", session, t0 + 0.16, crashpad,
             "--no-periodic-tasks", "--monitor-self-annotation=ptype=crashpad-handler",
             exe=crashpad),
        c(1410, 1402, session, 0.24, "--type=zygote", "--no-zygote-sandbox",
          "--crashpad-handler-pid=1404"),
        proc(1411, 1402, "chromium", session, t0 + 0.25, *zygote, exe=f"{lib}/chromium"),
        proc(1413, 1411, "chromium", session, t0 + 0.31, *zygote, exe=f"{lib}/chromium"),
        c(1440, 1410, session, 0.49, "--type=gpu-process", "--gpu-recent-crash-count=0"),
        c(1442, 1402, session, 0.49, "--type=utility",
          "--utility-sub-type=network.mojom.NetworkService", "--lang=en-US"),
        c(1470, 1413, session, 0.65, "--type=renderer", "--crashpad-handler-pid=1404"),
        c(1471, 1413, session, 0.69, "--type=renderer", "--crashpad-handler-pid=1404"),
        # Started after the move, so in the new scope.
        c(1502, 1402, scope, 5.41, "--type=utility",
          "--utility-sub-type=audio.mojom.AudioService", "--lang=en-US"),
    ]  # fmt: skip


CHROMIUM_PIDS = [1402, 1404, 1406, 1410, 1411, 1413, 1440, 1442, 1470, 1471, 1502]


# --- Plain Sway login --------------------------------------------------------------------

SWAY_T0 = 1796271000.0


def sway_desktop(session: str = SWAY_SESSION) -> list[ProcInfo]:
    """``exec sway`` from ``~/.bash_profile`` on tty1 (so sway's parent is ``login``, root),
    with Arch's stock config: a wallpaper, a bar with its status line, swayidle; Xwayland,
    double-forked away to PID 1; two foot windows, one of them playing a lecture in mpv."""
    t0 = SWAY_T0
    status = ("sh", "-c", "while date +'%Y-%m-%d %X'; do sleep 1; done")
    return [
        *services(t0),
        proc(1186, 1180, "sway", session, t0 + 0.61, "sway"),
        proc(1201, 1186, "swaybg", session, t0 + 0.83, "swaybg", "-o", "*", "-i"),
        proc(1202, 1186, "swaybar", session, t0 + 0.84, "swaybar", "-b", "bar-0"),
        proc(1203, 1202, "sh", session, t0 + 0.85, *status, exe="/usr/bin/bash"),
        proc(1215, 1186, "swayidle", session, t0 + 0.86, "swayidle", "-w", "timeout", "300"),
        proc(1219, 1, "Xwayland", session, t0 + 0.9, "Xwayland", ":0", "-rootless", "-core"),
        proc(1260, 1186, "foot", session, t0 + 41.07, "foot"),
        proc(1263, 1260, "bash", session, t0 + 41.12, "/usr/bin/bash"),
        proc(1290, 1263, "mpv", session, t0 + 95.3, "mpv", "lecture-07.mkv", rss_mb=180.0),
        proc(1310, 1186, "foot", session, t0 + 130.55, "foot"),
        proc(1312, 1310, "bash", session, t0 + 130.6, "/usr/bin/bash"),
        proc(9875, 1203, "sleep", session, t0 + 7213.0, "sleep", "1"),
    ]


SWAY_DESKTOP_PIDS = {1186, 1201, 1202, 1203, 1215, 1219}  # sway, its helpers, Xwayland
SWAY_STATUS_LINE = {9875}  # the bar's `sleep 1`: left out with the bar, not protected by name


def plain_sway_with_chromium() -> list[ProcInfo]:
    return [*sway_desktop(), *chromium(SWAY_T0 + 160.0, 1186, SWAY_SESSION)]


def by_pid(apps: list[App], pid: int) -> App:
    [app] = [app for app in apps if pid in app.pids]
    return app


def summary(apps: list[App]) -> list[tuple[str, str, list[int], bool]]:
    return [(app.app_id, app.name, app.pids, app.own_scope) for app in apps]


def test_plain_sway_with_chromium_in_its_own_scope_sees_the_session_apps_too():
    assert summary(group(plain_sway_with_chromium())) == [
        (CHROMIUM_SCOPE, "chromium", CHROMIUM_PIDS, False),
        ("pid-1260", "foot", [1260, 1263], False),
        ("pid-1290", "mpv", [1290], False),
        ("pid-1310", "foot", [1310, 1312], False),
    ]


def test_chromiums_processes_left_in_the_session_go_with_chromium():
    """Its zygotes, renderers and crashpad handlers stayed in the session scope: they are
    Chromium's, so freezing Chromium's scope alone would miss them (own_scope False)."""
    apps = group(plain_sway_with_chromium())
    for pid in (1404, 1410, 1440, 1470):
        assert by_pid(apps, pid).app_id == CHROMIUM_SCOPE


def test_sway_and_its_helpers_stay_out_beside_app_scopes():
    grouped = {pid for app in group(plain_sway_with_chromium()) for pid in app.pids}
    assert not grouped & (SWAY_DESKTOP_PIDS | SWAY_STATUS_LINE)
    assert not grouped & {1105, 1107, 1116, 1117, 1118, 1121}  # the user manager's services


def test_the_same_session_groups_the_same_with_or_without_an_app_scope():
    """Chromium's arrival changes nothing for the other apps: same ids, same pids."""
    alone = summary(group(sway_desktop()))
    with_chromium = [
        row for row in summary(group(plain_sway_with_chromium())) if row[1] != "chromium"
    ]
    assert with_chromium == alone


def test_a_compositor_under_an_unknown_wrapper_is_never_part_of_an_app():
    """``exec dbus-run-session sway``: the wrapper isn't plumbing by name, but it runs the
    compositor, so it and its D-Bus daemon are part of the session, not an app holding Sway
    and every window."""
    t0, s = SWAY_T0, SWAY_SESSION
    desktop = plain_sway_with_chromium()
    procs = [
        proc(1185, 1180, "dbus-run-session", s, t0 + 0.6, "dbus-run-session", "sway"),
        proc(1187, 1185, "dbus-daemon", s, t0 + 0.6, "dbus-daemon", "--nofork", "--print-address"),
        *[p.model_copy(update={"ppid": 1185}) if p.pid == 1186 else p for p in desktop],
    ]
    apps = group(procs)
    assert [app.name for app in apps] == ["chromium", "foot", "mpv", "foot"]
    left_out = {1185, 1187} | SWAY_DESKTOP_PIDS | SWAY_STATUS_LINE
    assert not {pid for app in apps for pid in app.pids} & left_out


def test_a_session_numbered_like_a_pid_is_not_that_pids_scope():
    """``session-1186.scope`` holding sway as pid 1186: a scope named for a pid is an app's
    (correction 1), never a login session's, so mpv started from sway with ``systemd-run
    --user --scope`` keeps its own scope instead of folding into the session."""
    s = f"{USER}/session-1186.scope"
    run = f"{MANAGER}/app.slice/{RUN_SCOPE}"
    mpv = proc(1600, 1186, "mpv", run, SWAY_T0 + 400.0, "mpv", "lofi.opus")
    apps = group([*sway_desktop(s), mpv])
    assert by_pid(apps, 1600).app_id == RUN_SCOPE
    assert by_pid(apps, 1600).own_scope


# --- startx + i3 ---------------------------------------------------------------------------

I3_T0 = 1796357400.0


def startx_i3_with_flatpak() -> list[ProcInfo]:
    """``exec startx`` from ``~/.bash_profile``; ``~/.xinitrc`` ends in ``exec i3``. Xorg runs
    rootless as the user. i3 double-forks what it starts (picom, i3bar, a terminal, dmenu's
    shell), so their parent is PID 1. Discord is a Flatpak: ``flatpak run`` moved itself into
    a scope named for its pid and became bwrap. mpv was started from the terminal with
    ``systemd-run --user --scope``."""
    t0, s = I3_T0, I3_SESSION
    flatpak = f"{MANAGER}/app.slice/{FLATPAK_SCOPE}"
    run = f"{MANAGER}/app.slice/{RUN_SCOPE}"
    discord = "/app/discord/Discord"
    firefox = "/usr/lib/firefox/firefox"
    return [
        *services(t0),
        proc(1182, 1176, "startx", s, t0 + 0.71, "/bin/sh", "/usr/bin/startx", exe="/usr/bin/bash"),
        proc(1201, 1182, "xinit", s, t0 + 0.75, "xinit", "~/.xinitrc", "--", "/etc/X11/xinit/xserverrc"),
        proc(1202, 1201, "Xorg", s, t0 + 0.75, "/usr/lib/Xorg", ":0", "vt1", "-keeptty",
             exe="/usr/lib/Xorg", rss_mb=95.0),
        proc(1210, 1201, "i3", s, t0 + 1.62, "i3"),
        proc(1222, 1, "picom", s, t0 + 1.9, "picom", "-b"),
        proc(1230, 1, "i3bar", s, t0 + 1.91, "i3bar", "--bar_id=bar-0",
             "--socket=/run/user/1000/i3/ipc-socket.1210"),
        proc(1231, 1230, "i3status", s, t0 + 1.92, "i3status"),
        proc(1300, 1, "alacritty", s, t0 + 12.4, "alacritty"),
        proc(1302, 1300, "zsh", s, t0 + 12.47, "/usr/bin/zsh"),
        proc(1340, 1302, "nvim", s, t0 + 20.03, "nvim", "thesis.tex"),
        proc(1365, 1302, "mpv", run, t0 + 250.8, "mpv", "--no-terminal", "lofi.opus"),
        proc(1350, 1, "bash", s, t0 + 61.2, "/bin/bash", exe="/usr/bin/bash"),  # dmenu_run's
        proc(1351, 1350, "firefox", s, t0 + 61.25, firefox, exe=firefox, rss_mb=420.0),
        proc(1355, 1351, "Socket Process", s, t0 + 61.9, firefox, "-contentproc", exe=firefox),
        proc(1358, 1351, "Isolated Web Co", s, t0 + 62.4, firefox, "-contentproc", exe=firefox),
        proc(1400, 1, "bwrap", flatpak, t0 + 300.1, "bwrap", "--args", "41", "--"),
        proc(1410, 1400, "bwrap", flatpak, t0 + 300.14, "bwrap", "--args", "39", "--"),
        proc(1411, 1410, "xdg-dbus-proxy", flatpak, t0 + 300.15, "xdg-dbus-proxy", "--args=42"),
        proc(1415, 1400, "bwrap", flatpak, t0 + 300.2, "bwrap", "--args", "41", "--"),
        proc(1416, 1415, "Discord", flatpak, t0 + 300.31, discord, exe=discord, rss_mb=310.0),
        proc(1430, 1416, "Discord", flatpak, t0 + 300.9, discord, "--type=zygote", exe=discord),
        proc(1450, 1430, "Discord", flatpak, t0 + 301.5, discord, "--type=renderer", exe=discord),
    ]  # fmt: skip


I3_DESKTOP_PIDS = {1182, 1201, 1202, 1210, 1222, 1350}  # startx … picom, and dmenu's shell


def test_startx_i3_with_a_flatpak_sees_the_session_apps_too():
    apps = group(startx_i3_with_flatpak())
    rows = {app.pids[0]: (app.app_id, app.pids, app.own_scope) for app in apps}
    assert rows[1400] == (FLATPAK_SCOPE, [1400, 1410, 1411, 1415, 1416, 1430, 1450], True)
    assert rows[1365] == (RUN_SCOPE, [1365], True)
    assert rows[1300] == ("pid-1300", [1300, 1302], False)
    assert rows[1340] == ("pid-1340", [1340], False)
    assert rows[1351] == ("pid-1351", [1351, 1355, 1358], False)
    assert by_pid(apps, 1351).name == "firefox"


def test_startx_i3_x_server_window_manager_and_compositor_stay_out():
    grouped = {pid for app in group(startx_i3_with_flatpak()) for pid in app.pids}
    assert not grouped & I3_DESKTOP_PIDS


# --- uwsm (Hyprland on this machine) -------------------------------------------------------


def uwsm_from_a_tty() -> list[ProcInfo]:
    """idle.json with ``uwsm start`` run from a tty login instead of from SDDM: the login
    shell, uwsm and its ``systemctl --wait`` are left in the session scope."""
    t0 = 1796188784.9
    recorded = [p for p in load_fixture(FIXTURES / "idle.json") if p.cgroup != UWSM_SESSION]
    return [
        *recorded,
        proc(1058, 1052, "bash", UWSM_SESSION, t0, "-bash", exe="/usr/bin/bash"),
        proc(1131, 1058, "uwsm", UWSM_SESSION, t0 + 0.63, "/usr/bin/python3", "/usr/bin/uwsm",
             "start", "hyprland.desktop", exe="/usr/bin/python3.14"),
        proc(1223, 1131, "systemctl", UWSM_SESSION, t0 + 0.95, "systemctl", "--user", "start",
             "--wait"),
    ]  # fmt: skip


@pytest.mark.parametrize("variant", ["sddm", "tty"])
def test_uwsm_leftovers_in_the_session_scope_add_no_apps(variant):
    """The compositor runs in session.slice; session-1.scope holds only what waits for it
    (SDDM's uwsm signal handler or a tty's login shell and uwsm, and a `systemctl --wait`).
    No desktop there, so it adds nothing: the apps are those of the recorded snapshot."""
    idle = load_fixture(FIXTURES / "idle.json")
    procs = idle if variant == "sddm" else uwsm_from_a_tty()
    leftovers = {p.pid for p in procs if p.cgroup == UWSM_SESSION}
    assert leftovers
    apps = group(procs)
    assert not {pid for app in apps for pid in app.pids} & leftovers
    assert apps == group([p for p in idle if p.cgroup != UWSM_SESSION])


def test_gnome_on_x11_under_gdm_adds_nothing_from_the_session_scope():
    """GDM runs the X server in the login session's scope, while gnome-shell is a user
    service and apps get scopes. An X server alone doesn't make the session count: Warden
    groups a session only when it can name the desktop it must keep out."""
    t0 = 1796443800.0
    s = f"{USER}/session-4.scope"
    shell = f"{MANAGER}/session.slice/org.gnome.Shell@x11.service"
    firefox = f"{MANAGER}/app.slice/app-gnome-firefox-2711.scope"
    procs = [
        *services(t0),
        proc(1290, 1281, "gdm-x-session", s, t0 + 0.4, "/usr/lib/gdm-x-session", "--run-script",
             "/usr/bin/gnome-session", exe="/usr/lib/gdm-x-session"),
        proc(1292, 1290, "Xorg", s, t0 + 0.41, "/usr/lib/Xorg", "vt2", "-displayfd", "3",
             exe="/usr/lib/Xorg"),
        proc(1305, 1290, "gnome-session-binary", s, t0 + 1.2, "/usr/lib/gnome-session-binary",
             "--session=gnome", exe="/usr/lib/gnome-session-binary"),
        proc(1420, 1105, "gnome-shell", shell, t0 + 2.3, "/usr/bin/gnome-shell"),
        proc(2711, 1420, "firefox", firefox, t0 + 80.5, "/usr/lib/firefox/firefox",
             exe="/usr/lib/firefox/firefox"),
    ]  # fmt: skip
    assert summary(group(procs)) == [("app-gnome-firefox-2711.scope", "firefox", [2711], True)]


# --- Sessions without a desktop ------------------------------------------------------------


def ssh_session() -> list[ProcInfo]:
    """An ssh login: sshd-session's monitor runs as root; its unprivileged child, the shell
    and what runs in it are the user's, in the session's own scope."""
    t0 = 1796275230.0
    return [
        proc(2301, 2297, "sshd-session", SSH_SESSION, t0, "sshd-session: user@pts/1",
             exe="/usr/lib/ssh/sshd-session"),
        proc(2302, 2301, "bash", SSH_SESSION, t0 + 0.08, "-bash"),
        proc(2340, 2302, "htop", SSH_SESSION, t0 + 12.5, "htop"),
        proc(2355, 2302, "python", SSH_SESSION, t0 + 40.2, "python", "train.py",
             exe="/usr/bin/python3.14", rss_mb=900.0),
    ]  # fmt: skip


def tty_login(*programs: str) -> list[ProcInfo]:
    """A login on another tty: ``login`` (root) runs the user's shell, maybe with a program."""
    t0 = 1796276000.0
    shell = proc(2501, 2496, "bash", TTY_SESSION, t0, "-bash", exe="/usr/bin/bash")
    return [shell] + [
        proc(2510 + i, 2501, name, TTY_SESSION, t0 + 30.0 + i, name)
        for i, name in enumerate(programs)
    ]


def uwsm_idle() -> list[ProcInfo]:
    return load_fixture(FIXTURES / "idle.json")


DESKTOPS_BESIDE = {
    "plain sway": sway_desktop,
    "plain sway + chromium": plain_sway_with_chromium,
    "startx i3 + flatpak": startx_i3_with_flatpak,
    "uwsm hyprland": uwsm_idle,
}


@pytest.mark.parametrize("desktop", sorted(DESKTOPS_BESIDE))
def test_an_ssh_session_and_another_tty_beside_a_desktop_add_no_apps(desktop):
    """Only the login sessions that run a desktop count; the ssh session's and the other
    tty's programs stay out, with or without app scopes elsewhere."""
    base = DESKTOPS_BESIDE[desktop]()
    procs = [*base, *ssh_session(), *tty_login("vim")]
    assert group(procs) == group(base)


@pytest.mark.parametrize("programs", [(), ("vim",), ("htop", "tmux")])
def test_a_tty_login_without_a_desktop_yields_no_apps(programs):
    """No desktop anywhere: the login shell, and whatever runs under it, isn't sensed."""
    assert group([*services(1796276000.0), *tty_login(*programs)]) == []


def test_an_ssh_session_alone_yields_no_apps():
    assert group([*services(1796275000.0), *ssh_session()]) == []


def test_desktops_are_session_plumbing():
    """What makes a session count is never an app and always protected in a session scope."""
    assert DESKTOPS <= SESSION_PLUMBING
    assert not DESKTOPS & {"Xorg", "Xwayland", "X", "login", "systemd", "uwsm", "picom"}


# --- protect agrees ----------------------------------------------------------------------

SNAPSHOTS = {
    "plain sway + chromium": (plain_sway_with_chromium, SWAY_DESKTOP_PIDS),
    "startx i3 + flatpak": (startx_i3_with_flatpak, I3_DESKTOP_PIDS),
}


@pytest.mark.parametrize("name", sorted(SNAPSHOTS))
def test_the_desktop_is_protected_and_the_apps_are_not(name):
    """`is_protected` checks each process on its own (it can't see the session's tree), so a
    session-scope process is refused by name: plumbing, the desktop's helpers and shells.
    Every app grouped out of a session scope is actionable, except a terminal's: its shell
    is refused by name like the login shell, as before this change."""
    build, desktop = SNAPSHOTS[name]
    procs = {p.pid: p for p in build()}
    for pid in desktop:
        assert is_protected(procs[pid], uid=1000, self_pids=set()), procs[pid].name
    for app in group(procs.values()):
        refused = {pid for pid in app.pids if is_protected(procs[pid], uid=1000, self_pids=set())}
        if app.name in ("foot", "alacritty"):
            assert {procs[pid].name for pid in refused} <= {"bash", "zsh"}
        else:
            assert not refused, (app.name, refused)


# --- more window managers, and lock screens (orchestrator follow-up) -----------------------


@pytest.mark.parametrize(
    "wm",
    ["fvwm3", "spectrwm", "marco", "metacity", "enlightenment", "jwm", "xmonad-x86_64-linux",
     "cinnamon", "dwl", "cosmic-comp", "wmaker", "pekwm", "cwm", "compiz"],
)  # fmt: skip
def test_more_window_managers_make_a_plain_login_count(wm: str) -> None:
    """i3's session with another window manager in its place: still grouped, the window
    manager still left out, and still protected by name in the session scope."""
    procs = [
        p.model_copy(update={"name": wm}) if p.pid == 1210 else p for p in startx_i3_with_flatpak()
    ]
    apps = group(procs)
    grouped = {pid for app in apps for pid in app.pids}
    assert 1210 not in grouped
    assert by_pid(apps, 1340).app_id == "pid-1340"  # nvim in the terminal, as under i3
    assert is_protected(next(p for p in procs if p.pid == 1210), uid=1000, self_pids=set())


LOCKERS = ["i3lock", "xss-lock", "xautolock", "xidlehook", "slock", "xsecurelock",
           "xscreensaver", "light-locker", "hyprlock", "hypridle", "i3nagbar", "i3bar"]  # fmt: skip


@pytest.mark.parametrize("locker", LOCKERS)
def test_a_lock_screen_on_a_plain_login_is_never_an_app(locker: str) -> None:
    """Freezing or closing a lock screen would lock the user out of their own session."""
    t0, s = I3_T0, I3_SESSION
    procs = [
        *[p for p in startx_i3_with_flatpak() if p.pid not in {1230, 1231}],
        proc(1500, 1, locker, s, t0 + 400.0, locker),
        proc(1501, 1500, "i3lock" if locker != "i3lock" else "sh", s, t0 + 400.1, "child"),
    ]
    grouped = {pid for app in group(procs) for pid in app.pids}
    assert not grouped & {1500, 1501}
    assert is_protected(next(p for p in procs if p.pid == 1500), uid=1000, self_pids=set())
