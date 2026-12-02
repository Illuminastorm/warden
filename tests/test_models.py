"""The shared models survive a trip through JSON unchanged, reject unknown fields, and
serialize the same way on every run.

Fixtures, the store and replay sessions keep these types as JSON, so a model that can't
round-trip would corrupt recorded data. Each model has a "full" sample (every optional set,
non-default values) and, where it has optional fields, a "bare" one (None and defaults).
"""

import inspect
import json
import os
import subprocess
import sys

import pytest
from pydantic import BaseModel, ValidationError

from warden import models
from warden.models import (
    Action,
    App,
    AppTable,
    BrowserTab,
    Pass,
    ProcInfo,
    SessionState,
    TaskProfile,
    Trigger,
    Verdict,
    WardenModel,
)

NOW = 1_796_169_600.25  # 2026-12-02T00:00:00.25Z
GAME_SCOPE = "app-steam-1234.scope"

GAME_PROC = ProcInfo(
    pid=4242,
    ppid=4200,
    uid=1000,
    name="eldenring.exe",
    exe="/home/user/.local/share/Steam/steamapps/common/ELDEN RING/Game/eldenring.exe",
    cmdline=["Z:\\Game\\eldenring.exe", "-windowed"],
    cgroup=f"/user.slice/user-1000.slice/user@1000.service/app.slice/{GAME_SCOPE}",
    cpu_pct=87.5,
    rss_mb=6144.0,
    gpu_pct=93.25,
    started_at=NOW - 60,
    steam_app_id=1245620,
)
BARE_PROC = ProcInfo(
    pid=1234,
    ppid=1,
    uid=1000,
    name="sleep",
    exe=None,
    cmdline=[],
    cgroup=None,
    cpu_pct=0.0,
    rss_mb=0.5,
    gpu_pct=None,
    started_at=NOW,
    steam_app_id=None,
)
GAME_APP = App(
    app_id=GAME_SCOPE,
    name="Elden Ring",
    pids=[4242, 4243],
    cpu_pct=87.5,
    rss_mb=6144.0,
    gpu_pct=93.25,
    is_game_likely=True,
    game_markers=["steam_app_id=1245620", "proton"],
    first_seen=NOW - 60,
    focused=True,
    title="ELDEN RING™",
    own_scope=True,
)
TERMINAL_APP = App(  # launched from a terminal, so it shares the terminal's scope
    app_id="pid-5678",
    name="xeyes",
    pids=[5678],
    cpu_pct=0.1,
    rss_mb=12.0,
    gpu_pct=None,
    is_game_likely=False,
    game_markers=[],
    first_seen=NOW,
    own_scope=False,
)
OFF_VERDICT = Verdict(app_id=GAME_SCOPE, ts=NOW + 21, verdict="off", reason="game", source="rule")
UNSURE_VERDICT = Verdict(
    app_id="www.youtube.com",
    ts=NOW + 42.5,
    verdict="unsure",
    reason="a lecture, or a distraction?",
    source="agent",
    scope="domain",
)
PASS = Pass(app_id="app-discord-7.scope", until=NOW + 600, reason="group project call")
PROFILE = TaskProfile(
    task="physics worksheet",
    minutes=45,
    allowed_apps=["okular", "obsidian"],
    allowed_domains=["wikipedia.org"],
    keywords=["physics", "kinematics"],
    forbidden=["steam", "youtube shorts"],
)

SAMPLES: dict[str, WardenModel] = {
    "ProcInfo-full": GAME_PROC,
    "ProcInfo-bare": BARE_PROC,
    "App-full": GAME_APP,
    "App-bare": TERMINAL_APP,
    "AppTable-full": AppTable(ts=NOW, apps=[GAME_APP, TERMINAL_APP]),
    "AppTable-bare": AppTable(ts=NOW, apps=[]),
    "BrowserTab": BrowserTab(
        ts=NOW,
        domain="www.youtube.com",
        path="/watch",
        title="MIT 18.06 — Lecture 1: The Geometry of Linear Equations",
        tab_id=17,
        focused=True,
    ),
    "Trigger-full": Trigger(
        kind="spike",
        app_id=GAME_SCOPE,
        ts=NOW,
        detail={"gpu_pct": 93.25, "window_s": 5, "markers": ["proton"], "previous": None},
    ),
    "Trigger-bare": Trigger(kind="session_start", app_id=None, ts=NOW),
    "Verdict-full": UNSURE_VERDICT,
    "Verdict-bare": OFF_VERDICT,
    "Action-full": Action(
        kind="redirect_tab",
        app_id="app-chromium-99.scope",
        message="Back to the physics worksheet",
        tab_id=17,
    ),
    "Action-bare": Action(kind="ask_user", app_id=None),
    "Pass": PASS,
    "TaskProfile": PROFILE,
    "SessionState-full": SessionState(
        session_id="2026-12-02-physics",
        task=PROFILE,
        started_at=NOW,
        ends_at=NOW + 45 * 60,
        verdicts={GAME_SCOPE: OFF_VERDICT, "www.youtube.com": UNSURE_VERDICT},
        offtask_since={GAME_SCOPE: NOW + 30.5},
        strikes={GAME_SCOPE: 2},
        frozen={GAME_SCOPE, "app-discord-7.scope"},
        passes=[PASS],
        overrides_used=1,
        overrides_max=5,
    ),
    "SessionState-bare": SessionState(
        session_id="s",
        task=TaskProfile(
            task="x", minutes=1, allowed_apps=[], allowed_domains=[], keywords=[], forbidden=[]
        ),
        started_at=NOW,
        ends_at=NOW,
    ),
}


def _shared_models() -> set[type[BaseModel]]:
    """Every pydantic model defined in warden.models, apart from the WardenModel base."""
    return {
        cls
        for _, cls in inspect.getmembers(models, inspect.isclass)
        if issubclass(cls, BaseModel)
        and cls.__module__ == models.__name__
        and cls is not WardenModel
    }


def test_every_shared_model_inherits_warden_model() -> None:
    strays = sorted(cls.__name__ for cls in _shared_models() if not issubclass(cls, WardenModel))
    assert not strays, f"inherit WardenModel rather than BaseModel: {strays}"


def test_every_shared_model_has_a_sample() -> None:
    shared = {cls.__name__ for cls in _shared_models()}
    sampled = {type(sample).__name__ for sample in SAMPLES.values()}
    assert shared == sampled, f"add JSON round-trip samples for: {sorted(shared - sampled)}"


@pytest.mark.parametrize("sample", SAMPLES.values(), ids=list(SAMPLES))
def test_round_trips_through_json(sample: WardenModel) -> None:
    assert type(sample).model_validate_json(sample.model_dump_json()) == sample


@pytest.mark.parametrize("sample", SAMPLES.values(), ids=list(SAMPLES))
def test_round_trips_through_stdlib_json(sample: WardenModel) -> None:
    # The path a fixture file takes: json.dumps to disk, json.loads back.
    text = json.dumps(sample.model_dump(mode="json"))
    assert type(sample).model_validate(json.loads(text)) == sample


@pytest.mark.parametrize("sample", SAMPLES.values(), ids=list(SAMPLES))
def test_unknown_field_is_rejected(sample: WardenModel) -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        type(sample).model_validate({**sample.model_dump(), "surprise": 1})


def test_new_session_state_starts_empty() -> None:
    first = SessionState(session_id="a", task=PROFILE, started_at=NOW, ends_at=NOW + 60)
    second = SessionState(session_id="b", task=PROFILE, started_at=NOW, ends_at=NOW + 60)
    assert (first.overrides_used, first.overrides_max) == (0, 3)
    assert (first.verdicts, first.offtask_since, first.strikes, first.frozen, first.passes) == (
        {},
        {},
        {},
        set(),
        [],
    )
    first.frozen.add(GAME_SCOPE)
    first.strikes[GAME_SCOPE] = 1
    assert (second.frozen, second.strikes) == (set(), {})  # no container shared between states


def test_trigger_detail_keys_must_be_strings() -> None:
    with pytest.raises(ValidationError, match="valid string"):
        Trigger(kind="periodic", app_id=None, ts=NOW, detail={1: "one"})


# Prints the set's raw iteration order, then the model's JSON.
FROZEN_SET_SCRIPT = """
import json
from warden.models import SessionState, TaskProfile

state = SessionState(
    session_id="s",
    task=TaskProfile(
        task="t", minutes=1, allowed_apps=[], allowed_domains=[], keywords=[], forbidden=[]
    ),
    started_at=0.0,
    ends_at=60.0,
    frozen={
        "app-steam-1.scope", "app-discord-2.scope", "app-chromium-3.scope", "app-obs-4.scope", "pid-5"
    },
)
print(json.dumps(list(state.frozen)))
print(state.model_dump_json())
"""


def test_frozen_set_serializes_identically_under_any_hash_seed() -> None:
    raw_orders: set[str] = set()
    outputs: set[str] = set()
    for seed in ("1", "2", "3"):
        run = subprocess.run(
            [sys.executable, "-c", FROZEN_SET_SCRIPT],
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        )
        raw_order, output = run.stdout.splitlines()
        raw_orders.add(raw_order)
        outputs.add(output)
    assert len(raw_orders) > 1, "these seeds gave the set one order, so this test proves nothing"
    assert len(outputs) == 1, f"JSON differed between runs: {sorted(outputs)}"
    frozen = json.loads(outputs.pop())["frozen"]
    assert frozen == sorted(frozen)
