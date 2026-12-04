"""Grouping processes into apps (Chunk 2), on the real fixtures recorded on the dev machine
(Omarchy/Hyprland via uwsm) and on small hand-built process trees for the edge cases.

What the fixtures hold, in short:
- every snapshot: Hyprland and its helpers in session.slice, user services in app.slice,
  Claude Desktop (main process in `app-com.anthropic.Claude-4451.scope`, its zygotes and
  renderers left behind in the gtk-launch scope it started in), and a foot terminal
  (`xdg-terminal-exec-8ffb1742.scope`) running bash → claude → tools.
- browser.json: Chromium launched from that terminal. Its main process moved itself into
  `app-org.chromium.Chromium-46469.scope`; its zygotes, renderers and crashpad handlers
  stayed in the terminal's scope.
- terminal_app.json: `foot -e btop`, orphaned into the terminal's scope.
- game.json: Steam (gtk-launch scope) and Geometry Dash under Proton in its own
  `app-steam-app322170-42266.scope`; the game exe's comm is "Main".
"""

import json
from collections import Counter
from pathlib import Path

import pytest

from warden.models import App, ProcInfo
from warden.sensors.groups import group, main
from warden.sensors.procs import load_fixture

FIXTURES = Path(__file__).parent / "fixtures"
USER = "/user.slice/user-1000.slice"
MANAGER = f"{USER}/user@1000.service"
GRAPHICAL = f"{MANAGER}/app.slice/app-graphical.slice"
TERMINAL_SCOPE = r"app-Hyprland-xdg\x2dterminal\x2dexec-8ffb1742.scope"
STEAM_SCOPE = r"app-Hyprland-gtk\x2dlaunch-a2d6895d.scope"
GAME_SCOPE = "app-steam-app322170-42266.scope"
CHROMIUM_SCOPE = "app-org.chromium.Chromium-46469.scope"
CLAUDE_SCOPE = "app-com.anthropic.Claude-4451.scope"


def fixture(name: str) -> list[ProcInfo]:
    return load_fixture(FIXTURES / f"{name}.json")


def app_of(apps: list[App], pid: int) -> App:
    [app] = [app for app in apps if pid in app.pids]
    return app


def by_id(apps: list[App], app_id: str) -> App:
    [app] = [app for app in apps if app.app_id == app_id]
    return app


ALL_FIXTURES = ["idle", "browser", "terminal_app", "game"]


# --- What every snapshot must satisfy ---------------------------------------------------


@pytest.mark.parametrize("name", ALL_FIXTURES)
def test_each_process_is_in_at_most_one_app(name):
    apps = group(fixture(name))
    counts = Counter(pid for app in apps for pid in app.pids)
    assert counts and max(counts.values()) == 1


@pytest.mark.parametrize("name", ALL_FIXTURES)
def test_app_ids_are_unique(name):
    apps = group(fixture(name))
    assert len({app.app_id for app in apps}) == len(apps)


@pytest.mark.parametrize("name", ALL_FIXTURES)
def test_nothing_from_system_services_the_session_or_the_compositor(name):
    procs = fixture(name)
    grouped = {pid for app in group(procs) for pid in app.pids}
    for proc in procs:
        cgroup = proc.cgroup or ""
        leaf = cgroup.rsplit("/", 1)[-1]
        if (
            "/session.slice/" in cgroup
            or "/background.slice/" in cgroup
            or "/system.slice/" in cgroup
            or leaf.endswith(".service")
            or leaf in ("init.scope", "session-1.scope")
        ):
            assert proc.pid not in grouped, proc
    names = {procs_by_pid.name for procs_by_pid in procs if procs_by_pid.pid in grouped}
    for daemon in ("Hyprland", "Xwayland", "quickshell", "systemd", "pipewire", "mpd"):
        assert daemon not in names


@pytest.mark.parametrize("name", ALL_FIXTURES)
def test_totals_are_the_sum_of_the_processes(name):
    procs = {proc.pid: proc for proc in fixture(name)}
    for app in group(procs.values()):
        members = [procs[pid] for pid in app.pids]
        assert app.pids == sorted(app.pids)
        assert app.cpu_pct == pytest.approx(sum(p.cpu_pct for p in members), abs=0.05)
        assert app.rss_mb == pytest.approx(sum(p.rss_mb for p in members), abs=0.05)
        assert app.first_seen == min(p.started_at for p in members)
        assert app.gpu_pct is None  # the fixtures carry no GPU readings


def test_order_of_the_input_does_not_matter():
    procs = fixture("game")
    assert group(procs) == group(reversed(procs))


@pytest.mark.parametrize("name", ALL_FIXTURES)
def test_the_real_fixtures_group_as_the_golden_file_says(name):
    """A regression guard: `groups_golden.json` holds what `group()` made of each real
    fixture (uwsm on Hyprland, with uwsm's leftovers in `session-1.scope`) before the
    plain-login change. Rewrite it only on purpose, when the grouping of a uwsm desktop is
    meant to change."""
    golden = json.loads((FIXTURES / "groups_golden.json").read_text())[name]
    apps = [
        {"app_id": app.app_id, "name": app.name, "pids": app.pids, "own_scope": app.own_scope}
        for app in group(fixture(name))
    ]
    assert apps == golden


# --- game.json: Steam and a Proton game ---------------------------------------------------


def test_steam_and_the_proton_game_are_two_apps():
    apps = group(fixture("game"))
    game = by_id(apps, GAME_SCOPE)
    steam = by_id(apps, STEAM_SCOPE)
    assert game is not steam
    assert 42443 in game.pids  # the game exe, comm "Main"
    assert {42266, 42360, 42356} <= set(game.pids)  # reaper, wineserver, proton
    assert len(game.pids) == 16
    assert {41022, 41605, 41665, 42262, 42487} <= set(steam.pids)  # steam.sh … overlay
    assert not set(game.pids) & set(steam.pids)


def test_the_game_is_named_after_its_steam_folder_not_its_comm():
    game = by_id(group(fixture("game")), GAME_SCOPE)
    assert game.name == "Geometry Dash"


def test_steam_is_named_steam_not_the_shell_script_that_started_it():
    assert by_id(group(fixture("game")), STEAM_SCOPE).name == "steam"


def test_the_game_and_steam_each_own_their_scope():
    apps = group(fixture("game"))
    assert by_id(apps, GAME_SCOPE).own_scope
    assert by_id(apps, STEAM_SCOPE).own_scope


def test_chunk_2_leaves_game_markers_for_chunk_3():
    for app in group(fixture("idle")):
        assert app.is_game_likely is False
        assert app.game_markers == []


# --- browser.json: Chromium's processes across two scopes ----------------------------------


def test_chromium_is_one_app_with_every_chromium_process():
    procs = fixture("browser")
    apps = group(procs)
    chromium = by_id(apps, CHROMIUM_SCOPE)
    assert chromium.name == "chromium"
    expected = {p.pid for p in procs if p.exe and p.exe.startswith("/usr/lib/chromium/")}
    assert len(expected) == 21  # main, audio, zygotes, renderers, gpu, two crashpad handlers
    assert set(chromium.pids) == expected


def test_chromium_does_not_own_a_scope_it_shares_with_the_terminal():
    apps = group(fixture("browser"))
    assert by_id(apps, CHROMIUM_SCOPE).own_scope is False
    assert by_id(apps, TERMINAL_SCOPE).own_scope is False


@pytest.mark.parametrize("name", ALL_FIXTURES)
def test_claude_desktop_is_one_app_across_its_two_scopes(name):
    procs = fixture(name)
    apps = group(procs)
    claude = by_id(apps, CLAUDE_SCOPE)
    expected = {p.pid for p in procs if p.exe and p.exe.startswith("/usr/lib/claude-desktop/")}
    assert set(claude.pids) == expected
    assert 4670 in claude.pids  # its crashpad handler, orphaned to systemd
    assert claude.own_scope is False  # freezing one scope would leave the renderers running
    assert not any("gtk\\x2dlaunch-92bae4ac" in app.app_id for app in apps)


# --- Terminals ---------------------------------------------------------------------------


def test_a_program_started_from_a_terminal_is_its_own_app_without_its_own_scope():
    apps = group(fixture("terminal_app"))
    btop = app_of(apps, 47005)
    assert btop.name == "btop"
    assert btop.pids == [47002, 47005]  # `foot -e btop`: the window goes with its program
    assert btop.own_scope is False
    assert btop.app_id == "pid-47005"


def test_the_terminal_keeps_the_scope_id_and_its_shell():
    apps = group(fixture("terminal_app"))
    terminal = by_id(apps, TERMINAL_SCOPE)
    assert terminal.name == "foot"
    assert terminal.pids == [45051, 45069]
    assert terminal.own_scope is False


def test_a_cli_program_in_the_terminal_takes_its_children_along():
    apps = group(fixture("terminal_app"))
    claude = app_of(apps, 45310)
    assert claude.name == "claude"
    assert claude.pids == [45310, 47000, 47036, 47039]
    assert claude.own_scope is False


@pytest.mark.parametrize("name", ALL_FIXTURES)
def test_the_terminal_app_id_is_the_same_in_every_snapshot(name):
    # Stable within a session: the terminal keeps its id whatever is started from it.
    apps = group(fixture(name))
    assert app_of(apps, 45051).app_id == TERMINAL_SCOPE


# --- Hand-built trees: the edge cases ------------------------------------------------------

_NEXT_START = [1_796_200_000.0]


def proc(pid, ppid, name, cgroup, *, cmdline=None, exe=None, started_at=None, **kw):
    _NEXT_START[0] += 1
    return ProcInfo(
        pid=pid,
        ppid=ppid,
        uid=1000,
        name=name,
        exe=exe or f"/usr/bin/{name}",
        cmdline=cmdline if cmdline is not None else [name],
        cgroup=cgroup,
        cpu_pct=kw.get("cpu_pct", 0.0),
        rss_mb=kw.get("rss_mb", 1.0),
        gpu_pct=kw.get("gpu_pct"),
        started_at=started_at if started_at is not None else _NEXT_START[0],
        steam_app_id=kw.get("steam_app_id"),
    )


def scope(leaf: str) -> str:
    return f"{GRAPHICAL}/{leaf}"


def test_a_terminal_launched_on_its_own_owns_its_scope():
    leaf = "app-Hyprland-xdg\\x2dterminal\\x2dexec-1.scope"
    apps = group([proc(10, 1, "foot", scope(leaf), cmdline=["foot", "-e", "btop"]),
                  proc(11, 10, "btop", scope(leaf))])  # fmt: skip
    [btop] = apps
    assert (btop.app_id, btop.name, btop.pids, btop.own_scope) == (leaf, "btop", [10, 11], True)


def test_starting_a_program_in_a_terminal_does_not_change_the_terminal_id():
    leaf = "app-kitty-1.scope"
    terminal = [proc(10, 1, "kitty", scope(leaf)), proc(11, 10, "zsh", scope(leaf))]
    [alone] = group(terminal)
    assert (alone.app_id, alone.own_scope) == (leaf, True)
    vim = proc(12, 11, "vim", scope(leaf))
    apps = group([*terminal, vim])
    assert by_id(apps, leaf).pids == [10, 11]
    assert by_id(apps, leaf).own_scope is False
    assert app_of(apps, 12).own_scope is False


def test_an_interactive_shell_in_its_own_scope_is_split_like_a_terminal():
    # GNOME Terminal starts each tab's shell in a vte-spawn scope of its own.
    leaf = "vte-spawn-1234.scope"
    cg = f"{MANAGER}/app.slice/app-org.gnome.Terminal.slice/{leaf}"
    apps = group([proc(20, 5, "bash", cg, cmdline=["bash"]), proc(21, 20, "htop", cg)])
    assert by_id(apps, leaf).pids == [20]
    assert app_of(apps, 21).name == "htop"


def test_a_shell_running_a_script_is_not_split_off():
    leaf = "app-launcher-1.scope"
    apps = group([
        proc(30, 1, "bash", scope(leaf), cmdline=["bash", "/opt/thing/run.sh"]),
        proc(31, 30, "thing", scope(leaf)),
    ])  # fmt: skip
    [thing] = apps
    assert (thing.name, thing.pids, thing.own_scope) == ("thing", [30, 31], True)


def test_a_child_moved_into_its_own_scope_stays_there():
    # Steam's reaper: parent in the Steam scope, itself in a scope named for its pid.
    steam, game = scope("app-steam-1.scope"), f"{MANAGER}/app.slice/app-steam-app7-41.scope"
    apps = group([proc(40, 1, "steam", steam), proc(41, 40, "reaper", game, steam_app_id=7)])
    assert len(apps) == 2
    assert app_of(apps, 41).name == "steam app 7"  # no steamapps/common folder to name it


def test_children_left_behind_follow_a_parent_that_moved_to_its_own_scope():
    old, new = scope("app-launch-1.scope"), f"{MANAGER}/app.slice/app-browser-50.scope"
    apps = group([
        proc(50, 1, "browser", new, exe="/opt/browser/browser"),
        proc(51, 50, "browser", old, exe="/opt/browser/browser"),
        proc(52, 51, "browser", old, exe="/opt/browser/browser"),
        proc(53, 1, "crash_handler", old, exe="/opt/browser/crash_handler"),
        proc(54, 1, "wl-copy", old),  # in /usr/bin: no reason to think it is the browser's
    ])  # fmt: skip
    browser = by_id(apps, "app-browser-50.scope")
    assert browser.pids == [50, 51, 52, 53]
    assert by_id(apps, "app-launch-1.scope").pids == [54]


def test_user_services_and_other_users_slices_are_left_out():
    procs = [
        proc(60, 1, "mpd", f"{MANAGER}/app.slice/mpd.service"),
        proc(61, 1, "pipewire", f"{MANAGER}/session.slice/pipewire.service"),
        proc(62, 1, "sshd", "/system.slice/sshd.service"),
        proc(63, 1, "firefox", "/user.slice/user-1001.slice/user@1001.service/app.slice/app-x.scope"),
        proc(64, 1, "nothing", None),
        proc(65, 1, "firefox", scope("app-firefox-1.scope")),
    ]  # fmt: skip
    assert [app.pids for app in group(procs)] == [[65]]


def test_legacy_session_without_app_scopes_falls_back_to_the_process_tree():
    # startx from a tty: everything sits in the login session's scope.
    cg = f"{USER}/session-2.scope"
    procs = [
        proc(70, 1, "login", cg),
        proc(71, 70, "bash", cg, cmdline=["-bash"]),
        proc(72, 71, "xinit", cg),
        proc(73, 72, "Xorg", cg),
        proc(74, 72, "i3", cg),
        proc(75, 74, "alacritty", cg),
        proc(76, 75, "zsh", cg),
        proc(77, 76, "vim", cg),
        proc(78, 74, "firefox", cg),
        proc(79, 78, "firefox", cg, cmdline=["firefox", "-contentproc"]),
    ]
    apps = group(procs)
    assert sorted(app.name for app in apps) == ["alacritty", "firefox", "vim"]
    assert app_of(apps, 79).pids == [78, 79]
    assert app_of(apps, 75).pids == [75, 76]
    assert not any(app.own_scope for app in apps)


def test_legacy_x11_session_compositor_is_session_plumbing():
    # startx with openbox and picom started from ~/.xinitrc: on X11 the compositor is its
    # own process, and like the X server and window manager it is no app.
    cg = f"{USER}/session-3.scope"
    procs = [
        proc(100, 1, "xinit", cg),
        proc(101, 100, "Xorg", cg),
        proc(102, 100, "sh", cg, cmdline=["sh", "/home/u/.xinitrc"]),
        proc(103, 102, "picom", cg),
        proc(104, 102, "openbox", cg),
        proc(105, 104, "xterm", cg),
        proc(106, 105, "bash", cg, cmdline=["bash"]),
    ]
    assert [app.name for app in group(procs)] == ["xterm"]


def test_session_scope_is_ignored_when_the_desktop_uses_app_scopes():
    procs = [
        proc(80, 1, "sh", f"{USER}/session-1.scope", cmdline=["sh", "x.sh"]),
        proc(81, 1, "firefox", scope("app-firefox-1.scope")),
    ]
    assert [app.pids for app in group(procs)] == [[81]]


def test_gpu_is_summed_where_known():
    leaf = scope("app-game-1.scope")
    apps = group([proc(90, 1, "game", leaf, gpu_pct=40.0), proc(91, 90, "helper", leaf)])
    assert apps[0].gpu_pct == 40.0


def test_empty_input_gives_no_apps():
    assert group([]) == []


# --- python -m warden.sensors.groups -----------------------------------------------------


def test_printout_of_a_fixture(capsys):
    assert main(["--fixture", str(FIXTURES / "game.json")]) == 0
    out = capsys.readouterr().out
    assert "Geometry Dash" in out
    assert "steam" in out
    assert GAME_SCOPE in out
    names = {line.split()[5] for line in out.splitlines()[1:]}
    assert not names & {"Hyprland", "Xwayland", "quickshell", "pipewire"}
