"""Game markers (Chunk 3), on the real game fixture (Geometry Dash, AppId 322170, under
Proton Experimental via Steam) and hand-built processes for the other launchers."""

from pathlib import Path

import pytest

from warden.models import App, ProcInfo
from warden.sensors.games import detect_markers, is_game_likely
from warden.sensors.groups import format_apps, group, main
from warden.sensors.procs import load_fixture

FIXTURES = Path(__file__).parent / "fixtures"
GAME_SCOPE = "app-steam-app322170-42266.scope"
STEAM_SCOPE = r"app-Hyprland-gtk\x2dlaunch-a2d6895d.scope"
SCOPE = "/user.slice/user-1000.slice/user@1000.service/app.slice/app-x-1.scope"


@pytest.fixture(scope="module")
def game_procs() -> list[ProcInfo]:
    return load_fixture(FIXTURES / "game.json")


@pytest.fixture(scope="module")
def game_apps(game_procs) -> dict[str, App]:
    return {app.app_id: app for app in group(game_procs)}


def test_the_proton_game_carries_every_marker(game_apps, game_procs):
    game = game_apps[GAME_SCOPE]
    markers = detect_markers(game, game_procs)
    assert markers == ["steam_app_id=322170", "steam_launch", "proton", "wine", "wineserver"]
    assert game.game_markers == markers  # group() fills them in
    assert game.is_game_likely


def test_steam_itself_is_not_marked_as_the_game(game_apps, game_procs):
    # One Steam helper carries the game's app id; Steam is a launcher, not the game.
    steam = game_apps[STEAM_SCOPE]
    assert detect_markers(steam, game_procs) == []
    assert not steam.is_game_likely


@pytest.mark.parametrize("name", ["idle", "browser", "terminal_app", "game"])
def test_nothing_else_on_the_desktop_looks_like_a_game(name):
    for app in group(load_fixture(FIXTURES / f"{name}.json")):
        if app.app_id != GAME_SCOPE:
            assert app.game_markers == [], app
            assert not app.is_game_likely


_PID = [100]


def proc(name, *, cmdline=None, exe=None, ppid=1, steam_app_id=None, pid=None):
    _PID[0] += 1
    return ProcInfo(
        pid=pid or _PID[0], ppid=ppid, uid=1000, name=name, exe=exe or f"/usr/bin/{name}",
        cmdline=cmdline if cmdline is not None else [name], cgroup=SCOPE, cpu_pct=0.0,
        rss_mb=1.0, gpu_pct=None, started_at=float(_PID[0]), steam_app_id=steam_app_id,
    )  # fmt: skip


def app_of(procs: list[ProcInfo], *pids: int) -> App:
    return App(
        app_id="a", name="a", pids=sorted(pids), cpu_pct=0.0, rss_mb=0.0, gpu_pct=None,
        is_game_likely=False, game_markers=[], first_seen=0.0, own_scope=True,
    )  # fmt: skip


def test_gamescope_in_the_ancestry_marks_the_app():
    gamescope = proc("gamescope", pid=200)
    child = proc("factorio", pid=201, ppid=200)
    assert detect_markers(app_of([gamescope, child], 201), [gamescope, child]) == ["gamescope"]


def test_wine_without_proton():
    wine = proc("notepad.exe", pid=300, exe="/usr/bin/wine64-preloader",
                cmdline=["C:\\windows\\notepad.exe"])  # fmt: skip
    server = proc("wineserver", pid=301)
    assert detect_markers(app_of([], 300, 301), [wine, server]) == ["wine", "wineserver"]


def test_an_environment_app_id_on_the_root_marks_the_app():
    root = proc("hl2_linux", pid=400, steam_app_id=220)
    helper = proc("helper", pid=401, ppid=400)
    assert detect_markers(app_of([], 400, 401), [root, helper]) == ["steam_app_id=220"]


def test_a_minority_app_id_below_the_root_does_not():
    root = proc("steam", pid=500)
    kids = [proc("steamwebhelper", pid=501 + i, ppid=500) for i in range(3)]
    launcher = proc("steam-runtime-launch-client", pid=510, ppid=500, steam_app_id=322170)
    procs = [root, *kids, launcher]
    assert detect_markers(app_of([], *(p.pid for p in procs)), procs) == []


def test_names_in_arguments_are_not_markers():
    # A text editor opening a file called proton.txt is not Proton.
    editor = proc("nvim", pid=600, cmdline=["nvim", "notes/proton.txt", "wine.md"])
    assert detect_markers(app_of([], 600), [editor]) == []


def test_markers_ignore_pids_that_are_missing():
    assert detect_markers(app_of([], 999), []) == []


def test_is_game_likely():
    assert is_game_likely(["proton"])
    assert not is_game_likely([])


def test_the_printout_shows_gpu_and_markers(game_apps, capsys):
    table = format_apps(game_apps.values())
    line = next(line for line in table.splitlines() if "Geometry Dash" in line)
    assert "steam_app_id=322170" in line and "proton" in line
    assert main(["--fixture", str(FIXTURES / "game.json")]) == 0
    assert "MARKERS" in capsys.readouterr().out
