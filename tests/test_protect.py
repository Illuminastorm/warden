"""is_protected() (Chunk 2): what Warden must never act on. Processes come from the real
fixtures; an App is checked against a fake /proc in tmp_path, since its processes are
re-read live (the pids may have exited or been reused since the snapshot)."""

from pathlib import Path

import pytest

from warden.models import App, ProcInfo
from warden.protect import is_protected
from warden.sensors.groups import group
from warden.sensors.procs import load_fixture

FIXTURES = Path(__file__).parent / "fixtures"
ME = 1000
APP_SCOPE = (
    "/user.slice/user-1000.slice/user@1000.service/app.slice/app-steam-app322170-42266.scope"
)


@pytest.fixture(scope="module")
def game() -> dict[int, ProcInfo]:
    return {proc.pid: proc for proc in load_fixture(FIXTURES / "game.json")}


def check(target, **kw):
    kw.setdefault("uid", ME)
    kw.setdefault("self_pids", {999_999})
    return is_protected(target, **kw)


@pytest.mark.parametrize(
    ("pid", "what"),
    [
        (1100, "systemd --user (init.scope)"),
        (1334, "Hyprland, the compositor (session.slice)"),
        (1433, "quickshell, the bar (session.slice)"),
        (1113, "pipewire (session.slice)"),
        (1112, "mpd (a user service in app.slice)"),
        (10914, "localsearch (background.slice)"),
        (1131, "the uwsm signal handler (login session scope)"),
    ],
)
def test_system_and_session_processes_are_protected(game, pid, what):
    assert check(game[pid]), what


@pytest.mark.parametrize("pid", [42443, 42266, 41605, 10882, 45051])
def test_app_processes_are_not(game, pid):
    # The game exe, its reaper, Steam, Nautilus, the foot terminal.
    assert not check(game[pid])


def test_every_grouped_process_is_unprotected(game):
    for app in group(game.values()):
        for pid in app.pids:
            assert not check(game[pid]), game[pid]


def test_another_users_process_is_protected(game):
    assert check(game[42443].model_copy(update={"uid": 1001}))
    assert check(game[42443], uid=1001)


def test_pid_1_and_warden_itself_are_protected(game):
    assert check(game[42443].model_copy(update={"pid": 1}))
    assert check(game[42443], self_pids={42443})


def test_warden_is_protected_by_default(game):
    import os

    me = game[42443].model_copy(update={"pid": os.getpid()})
    assert is_protected(me, uid=ME)


def test_unknown_cgroup_and_system_slice_are_protected(game):
    assert check(game[42443].model_copy(update={"cgroup": None}))
    assert check(game[42443].model_copy(update={"cgroup": "/system.slice/sshd.service"}))
    assert check(game[42443].model_copy(update={"cgroup": "/"}))


def test_a_scope_in_another_users_manager_is_protected(game):
    other = APP_SCOPE.replace("1000", "1001")
    assert check(game[42443].model_copy(update={"cgroup": other}))


def test_a_compositor_named_process_in_a_login_session_is_protected(game):
    session = "/user.slice/user-1000.slice/session-2.scope"
    assert check(game[42443].model_copy(update={"cgroup": session, "name": "Xorg"}))
    assert not check(game[42443].model_copy(update={"cgroup": session, "name": "firefox"}))


@pytest.mark.parametrize("name", ["picom", "compton", "xcompmgr"])
def test_an_x11_compositor_in_a_login_session_is_protected(game, name):
    # On X11 the compositor is a process of its own beside the window manager (AGENTS.md
    # rule 2: never the compositor).
    session = "/user.slice/user-1000.slice/session-2.scope"
    assert check(game[42443].model_copy(update={"cgroup": session, "name": name}))


def test_a_compositor_name_inside_an_app_scope_buys_no_protection(game):
    # Names are untrusted: a game calling itself "Hyprland" is still a game.
    assert not check(game[42443].model_copy(update={"name": "Hyprland"}))


# --- Apps: checked live -------------------------------------------------------------------


def fake_proc(root: Path, pid: int, cgroup: str, *, comm: str = "x", ppid: int = 1) -> None:
    folder = root / str(pid)
    folder.mkdir(parents=True)
    (folder / "cgroup").write_text(f"0::{cgroup}\n")
    (folder / "comm").write_text(f"{comm}\n")
    (folder / "stat").write_text(f"{pid} ({comm}) S {ppid} 0 0\n")


def make_app(pids: list[int]) -> App:
    return App(
        app_id="app-steam-app322170-42266.scope",
        name="Geometry Dash",
        pids=pids,
        cpu_pct=0.0,
        rss_mb=0.0,
        gpu_pct=None,
        is_game_likely=True,
        game_markers=[],
        first_seen=0.0,
        own_scope=True,
    )


def test_an_app_whose_processes_are_all_in_app_scopes_is_not_protected(tmp_path):
    fake_proc(tmp_path, 42266, APP_SCOPE)
    fake_proc(tmp_path, 42443, APP_SCOPE)
    assert not check(make_app([42266, 42443]), proc_root=tmp_path, owner=lambda _: ME)


def test_an_app_with_one_reused_pid_in_a_system_unit_is_protected(tmp_path):
    fake_proc(tmp_path, 42266, APP_SCOPE)
    fake_proc(tmp_path, 42443, "/system.slice/cups.service")
    assert check(make_app([42266, 42443]), proc_root=tmp_path, owner=lambda _: ME)


def test_an_app_owned_by_someone_else_is_protected(tmp_path):
    fake_proc(tmp_path, 42266, APP_SCOPE)
    assert check(make_app([42266]), proc_root=tmp_path, owner=lambda _: 0)


def test_exited_pids_are_skipped_but_an_app_with_none_left_is_protected(tmp_path):
    fake_proc(tmp_path, 42266, APP_SCOPE)
    assert not check(make_app([42266, 42443]), proc_root=tmp_path, owner=lambda _: ME)
    assert check(make_app([42443]), proc_root=tmp_path, owner=lambda _: ME)
    assert check(make_app([]), proc_root=tmp_path, owner=lambda _: ME)


def test_an_app_holding_warden_or_its_ancestor_is_protected(tmp_path):
    fake_proc(tmp_path, 42266, APP_SCOPE)
    assert check(make_app([42266]), proc_root=tmp_path, owner=lambda _: ME, self_pids={42266, 77})


def test_by_default_warden_protects_its_own_ancestors(tmp_path):
    import os

    # The real /proc: this test process's parent (pytest's launcher) counts as Warden's.
    parent = os.getppid()
    probe = make_app([parent])
    assert is_protected(probe)
