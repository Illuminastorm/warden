"""Sway on a real login, as `sensors.groups` and `protect` see it (Chunk 17, Sway half).

Process trees in the shapes a Sway login really has. What was seen live (headless Sway 1.12,
`ps` during the Chunk 17 run): sway starts `swaybar` (whose `status_command` runs under
`sh -c`), `swaynag` (on a config error) and every `exec` command as its own direct children,
while Xwayland is double-forked away from it (its parent is the nearest subreaper: PID 1 on a
tty login). The parts of a stock Arch config Sway didn't start there (swaybg isn't installed,
no swayidle) are drawn the same way.

- **Plain login** (a tty, greetd, ly...): Sway and everything it starts sit in the login
  session's `session-N.scope`, so `group` splits that scope by process tree, beside any app
  scopes (Chromium's; more in `test_groups_sessions.py`). Sway, Xwayland and the helpers
  that are part of the desktop (bar, wallpaper, swaynag, idle daemon, lock screen) must
  never be apps or actionable: freezing or closing swaylock would lock the user out of
  their own session.
- **uwsm**: Sway runs as `wayland-wm@sway.desktop.service` in `session.slice`, with its
  helpers; apps started with `uwsm app --` get app scopes of their own. A plain `exec foot`
  from the Sway config lands in the compositor's own unit, where Warden doesn't look at all.
"""

import pytest

from warden.models import App, ProcInfo
from warden.protect import is_protected
from warden.sensors.groups import group

USER = "/user.slice/user-1000.slice"
MANAGER = f"{USER}/user@1000.service"
SESSION = f"{USER}/session-2.scope"
SWAY_UNIT = f"{MANAGER}/session.slice/wayland-wm@sway.desktop.service"

_started = [100.0]


def proc(pid: int, ppid: int, name: str, cgroup: str, *cmdline: str) -> ProcInfo:
    _started[0] += 1
    return ProcInfo(
        pid=pid,
        ppid=ppid,
        uid=1000,
        name=name,
        exe=f"/usr/bin/{name}",
        cmdline=list(cmdline) or [name],
        cgroup=cgroup,
        cpu_pct=0.0,
        rss_mb=10.0,
        gpu_pct=None,
        started_at=_started[0],
        steam_app_id=None,
    )


def plain_sway_login(cg: str = SESSION) -> list[ProcInfo]:
    """`sway` from a tty login, with a stock bar, wallpaper, swaynag, swayidle + swaylock, and
    apps from `exec` (a keybinding or the config) and from a terminal."""
    xwayland = ["Xwayland", ":0", "-rootless", "-core", "-terminate", "10", "-listenfd", "17"]
    status = ["sh", "-c", "while date +'%Y-%m-%d %X'; do sleep 1; done"]
    return [
        proc(1201, 1, "login", cg, "login", "--", "user"),
        proc(1210, 1201, "bash", cg, "-bash"),
        proc(1250, 1210, "sway", cg, "sway"),
        proc(1251, 1250, "swaybg", cg, "swaybg", "-o", "*", "-i", "/usr/share/backgrounds/sway/Sway_Wallpaper_Blue_1920x1080.png"),
        proc(1252, 1250, "swaybar", cg, "swaybar", "-b", "bar-0"),
        proc(1253, 1252, "sh", cg, *status),
        proc(1254, 1253, "sleep", cg, "sleep", "1"),
        proc(1255, 1250, "swaynag", cg, "swaynag", "--type", "error", "--message", "There are errors in your config file"),
        proc(1256, 1, "Xwayland", cg, *xwayland),
        proc(1257, 1250, "swayidle", cg, "swayidle", "-w", "timeout", "300", "swaylock -f"),
        proc(1258, 1257, "swaylock", cg, "swaylock", "-f"),
        proc(1260, 1250, "foot", cg, "foot"),
        proc(1261, 1260, "bash", cg, "bash"),
        proc(1262, 1261, "mpv", cg, "mpv", "lecture.mkv"),
        proc(1270, 1250, "xterm", cg, "xterm"),
        proc(1271, 1270, "bash", cg, "bash"),
        proc(1280, 1250, "zathura", cg, "zathura", "notes.pdf"),
        proc(1290, 1250, "firefox", cg, "firefox"),
        proc(1291, 1290, "firefox", cg, "/usr/lib/firefox/firefox", "-contentproc"),
    ]  # fmt: skip


DESKTOP = {  # the compositor, the session plumbing and the desktop's own helpers
    1201: "login",
    1210: "bash",
    1250: "sway",
    1251: "swaybg",
    1252: "swaybar",
    1255: "swaynag",
    1256: "Xwayland",
    1257: "swayidle",
    1258: "swaylock",
}
STATUS_LINE = {1253, 1254}  # swaybar's status_command and what it runs


def _app_of(apps: list[App], pid: int) -> App:
    [app] = [app for app in apps if pid in app.pids]
    return app


def test_a_plain_sway_login_gives_the_users_apps_only():
    apps = group(plain_sway_login())
    assert sorted(app.name for app in apps) == ["firefox", "foot", "mpv", "xterm", "zathura"]
    assert _app_of(apps, 1262).pids == [1262]  # mpv started from the terminal
    assert _app_of(apps, 1260).pids == [1260, 1261]  # the terminal and its shell
    assert _app_of(apps, 1290).pids == [1290, 1291]
    assert not any(app.own_scope for app in apps)  # one scope for everything: no per-app freeze


def test_sway_and_its_helpers_are_never_apps_on_a_plain_login():
    grouped = {pid for app in group(plain_sway_login()) for pid in app.pids}
    assert not grouped & set(DESKTOP)
    # swaybar's status line flickers through short-lived processes (`sleep 1` every second):
    # they stay out too, rather than turning up as a new app every tick.
    assert not grouped & STATUS_LINE


@pytest.mark.parametrize(("pid", "name"), sorted(DESKTOP.items()))
def test_sway_and_its_helpers_are_protected_on_a_plain_login(pid, name):
    procs = {p.pid: p for p in plain_sway_login()}
    assert procs[pid].name == name
    assert is_protected(procs[pid], uid=1000, self_pids=set())


@pytest.mark.parametrize("pid", [1262, 1280, 1290])
def test_the_users_apps_stay_actionable_on_a_plain_login(pid):
    procs = {p.pid: p for p in plain_sway_login()}
    assert not is_protected(procs[pid], uid=1000, self_pids=set())


def test_a_lock_screen_started_from_a_keybinding_is_left_alone():
    """`bindsym $mod+l exec swaylock`: a child of sway, not of swayidle."""
    procs = [*plain_sway_login(), proc(1300, 1250, "swaylock", SESSION, "swaylock", "-c", "000000")]
    assert 1300 not in {pid for app in group(procs) for pid in app.pids}
    assert is_protected(procs[-1], uid=1000, self_pids=set())


def test_a_helper_started_from_a_terminal_stays_with_the_terminal():
    """`swaynag -m hi` typed in a terminal is left out like any other swaynag; the terminal
    and its other programs are untouched."""
    procs = [*plain_sway_login(), proc(1263, 1261, "swaynag", SESSION, "swaynag", "-m", "hi")]
    apps = group(procs)
    assert sorted(app.name for app in apps) == ["firefox", "foot", "mpv", "xterm", "zathura"]
    assert 1263 not in {pid for app in apps for pid in app.pids}


def test_helper_names_inside_an_app_scope_buy_nothing():
    """Names are untrusted: inside an app scope, a "swaybar" is just a program, as a game
    calling itself "Hyprland" is still a game."""
    scope = f"{MANAGER}/app.slice/app-game-1.scope"
    apps = group([proc(1400, 1, "swaybar", scope, "swaybar")])
    assert [app.name for app in apps] == ["swaybar"]
    assert apps[0].own_scope
    assert not is_protected(proc(1400, 1, "swaybar", scope), uid=1000, self_pids=set())


def uwsm_sway_login() -> list[ProcInfo]:
    """Sway under uwsm: the compositor unit in session.slice, apps in app scopes."""
    foot_scope = f"{MANAGER}/app.slice/app-sway-foot-5b3e1f.scope"
    firefox_scope = f"{MANAGER}/app.slice/app-sway-firefox-9c2d4a.scope"
    return [
        proc(1201, 1, "login", SESSION, "login", "--", "user"),
        proc(1210, 1201, "bash", SESSION, "-bash"),
        proc(1211, 1210, "uwsm", SESSION, "/usr/bin/python3", "/usr/bin/uwsm", "start", "sway.desktop"),
        proc(1212, 1211, "systemctl", SESSION, "systemctl", "--user", "start", "--wait", "wayland-wm@sway.desktop.service"),
        proc(1250, 900, "sway", SWAY_UNIT, "/usr/bin/sway"),
        proc(1252, 1250, "swaybar", SWAY_UNIT, "swaybar", "-b", "bar-0"),
        proc(1253, 1252, "sh", SWAY_UNIT, "sh", "-c", "i3status"),
        proc(1256, 900, "Xwayland", SWAY_UNIT, "Xwayland", ":0", "-rootless"),
        proc(1265, 1250, "foot", SWAY_UNIT, "foot"),  # a plain `exec foot`
        proc(1266, 1265, "bash", SWAY_UNIT, "bash"),
        proc(1310, 900, "foot", foot_scope, "foot"),  # `exec uwsm app -- foot`
        proc(1311, 1310, "bash", foot_scope, "bash"),
        proc(1320, 900, "firefox", firefox_scope, "firefox"),
    ]  # fmt: skip


def test_under_uwsm_apps_have_scopes_and_sway_is_out_of_sight():
    apps = group(uwsm_sway_login())
    assert [(app.name, app.pids, app.own_scope) for app in apps] == [
        ("firefox", [1320], True),
        ("foot", [1310, 1311], True),
    ]
    # A plain `exec foot` in the compositor's own unit isn't sensed at all.
    assert 1265 not in {pid for app in apps for pid in app.pids}


@pytest.mark.parametrize("pid", [1250, 1252, 1256, 1265, 1211])
def test_under_uwsm_the_compositor_unit_and_session_are_protected(pid):
    procs = {p.pid: p for p in uwsm_sway_login()}
    assert is_protected(procs[pid], uid=1000, self_pids=set())


def test_a_plain_login_with_one_self_scoped_app_still_sees_the_others():
    """Chromium moving itself into a scope of its own used to hide every app in the session
    scope (a strict xfail until the session scope was grouped beside the app scopes)."""
    chromium = f"{MANAGER}/app.slice/app-org.chromium.Chromium-1330.scope"
    procs = [
        *plain_sway_login(),
        proc(1330, 1250, "chromium", chromium, "chromium"),  # moved itself into a scope
        proc(1331, 1330, "chromium", SESSION, "chromium", "--type=zygote"),
    ]
    apps = group(procs)
    assert sorted(app.name for app in apps) == [
        "chromium", "firefox", "foot", "mpv", "xterm", "zathura",
    ]  # fmt: skip
    chromium_app = _app_of(apps, 1330)
    assert (chromium_app.pids, chromium_app.own_scope) == ([1330, 1331], False)
    assert not {pid for app in apps for pid in app.pids} & (set(DESKTOP) | STATUS_LINE)


def test_a_terminal_opened_by_a_helper_goes_with_the_helper():
    """swaynag's "Edit config" button (`foot -e vim ~/.config/sway/config`) runs under swaynag:
    left out with it, never an app named after the editor holding the terminal."""
    procs = [
        *plain_sway_login(),
        proc(1500, 1255, "sh", SESSION, "sh", "-c", "foot -e vim ~/.config/sway/config"),
        proc(1501, 1500, "foot", SESSION, "foot", "-e", "vim"),
        proc(1502, 1501, "vim", SESSION, "vim", "/home/user/.config/sway/config"),
    ]
    grouped = {pid for app in group(procs) for pid in app.pids}
    assert not grouped & {1500, 1501, 1502}
