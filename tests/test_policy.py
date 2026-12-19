"""policy.step: the escalation ladder, driven by a fake clock.

Each case plays a script: step() runs once per tick (seconds after the session starts),
fed the state the previous tick returned, the way the daemon calls it. A case lists every
action the whole session produced as (tick, kind, key), so an action sent twice, early, late
or to the wrong app fails it; it also gives the strikes and frozen set the session ends with.
Every single step is also checked against the safety invariants in `check_step`.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import pytest

from warden.config import EscalationConfig
from warden.models import Action, Pass, SessionState, TaskProfile, Trigger, Verdict
from warden.policy import step

T0 = 1_796_169_600.0  # the session starts: 2026-12-02T00:00:00Z
TASK = "physics worksheet"
CHAT = "app-discord-7.scope"
GAME = "app-steam-1245620.scope"
EDITOR = "app-obsidian-3.scope"
VIDEO = "www.youtube.com"
ESCALATIONS = {"notify", "warn", "freeze", "close", "redirect_tab"}


def session(length_s: float = 45 * 60, **fields: object) -> SessionState:
    profile = TaskProfile(
        task=TASK,
        minutes=int(length_s // 60),
        allowed_apps=["obsidian"],
        allowed_domains=["wikipedia.org"],
        keywords=["physics"],
        forbidden=["steam"],
    )
    return SessionState(
        session_id="test", task=profile, started_at=T0, ends_at=T0 + length_s, **fields
    )


def judged(key: str, verdict: str, at: float, scope: str) -> Verdict:
    return Verdict(
        app_id=key, ts=T0 + at, verdict=verdict, reason="test", source="agent", scope=scope
    )


def off(key: str = CHAT, at: float = 0, scope: str = "app") -> Verdict:
    return judged(key, "off", at, scope)


def on(key: str = CHAT, at: float = 0) -> Verdict:
    return judged(key, "on", at, "app")


def unsure(key: str = CHAT, at: float = 0) -> Verdict:
    return judged(key, "unsure", at, "app")


def pass_for(key: str, until: float) -> Pass:
    return Pass(app_id=key, until=T0 + until, reason="test")


@dataclass(frozen=True)
class Script:
    verdicts: Mapping[float, Sequence[Verdict]]  # tick -> verdicts handed to that step
    ticks: Sequence[float] = field(default_factory=lambda: range(301))
    away: Mapping[str, Sequence[tuple[float, float]]] = field(default_factory=dict)  # [from, to)
    grants: Mapping[float, Pass] = field(default_factory=dict)  # tick -> pass added before it
    games: frozenset[str] = frozenset()
    config: EscalationConfig = field(default_factory=EscalationConfig)
    length_s: float = 45 * 60


def play(script: Script) -> tuple[SessionState, list[tuple[float, Action]]]:
    """Run the script; with no `away` entries, presence is unknown (present=None)."""
    state = session(script.length_s)
    keys = {v.app_id for batch in script.verdicts.values() for v in batch}
    log: list[tuple[float, Action]] = []
    for tick in script.ticks:
        if tick in script.grants:
            state = state.model_copy(update={"passes": [*state.passes, script.grants[tick]]})
        present = None
        if script.away:
            present = {
                key
                for key in keys
                if not any(start <= tick < end for start, end in script.away.get(key, ()))
            }
        now = T0 + tick
        after, actions = step(
            state,
            script.verdicts.get(tick, ()),
            (),
            now,
            config=script.config,
            games=script.games,
            present=present,
        )
        check_step(state, after, actions, now, present)
        log += [(tick, action) for action in actions]
        state = after
    return state, log


def check_step(
    before: SessionState,
    after: SessionState,
    actions: list[Action],
    now: float,
    present: set[str] | None,
) -> None:
    """Invariants every step must keep, whatever the script."""
    passed = {p.app_id for p in before.passes if now < p.until}
    escalated = [a.app_id for a in actions if a.kind in ESCALATIONS]
    assert len(escalated) == len(set(escalated)), "at most one escalation per key per step"
    for action in actions:
        verdict = after.verdicts.get(action.app_id or "")
        if action.kind in ESCALATIONS:  # only off-task apps, present, unexcused, in session
            assert verdict is not None and verdict.verdict == "off"
            assert action.app_id not in passed
            assert present is None or action.app_id in present
            assert before.started_at <= now < before.ends_at
        elif action.kind == "ask_user":
            assert verdict is not None and verdict.verdict == "unsure"
        else:
            assert action.kind == "thaw" and action.app_id in before.frozen


A = Script  # keeps the table below readable

CASES = [
    # (script, every action as (tick, kind, key), final strikes, final frozen)
    pytest.param(
        A({0: [off()]}, away={CHAT: [(19, 1000)]}),
        [],
        {},
        set(),
        id="grace-leaving-within-20s-costs-nothing",
    ),
    pytest.param(
        A({0: [off()]}, ticks=range(60)),
        [(20, "notify", CHAT)],
        {CHAT: 1},
        set(),
        id="notify-at-20s",
    ),
    pytest.param(
        A({0: [off()]}, ticks=range(120)),
        [(20, "notify", CHAT), (60, "warn", CHAT)],
        {CHAT: 1},
        set(),
        id="warn-at-60s",
    ),
    pytest.param(
        A({0: [off()]}),
        [(20, "notify", CHAT), (60, "warn", CHAT), (120, "freeze", CHAT)],
        {CHAT: 1},
        {CHAT},
        id="freeze-at-2min",
    ),
    pytest.param(
        A({0: [off()]}, ticks=range(181), away={CHAT: [(30, 50)]}),
        [(20, "notify", CHAT), (70, "warn", CHAT), (170, "freeze", CHAT)],
        {CHAT: 2},
        {CHAT},
        id="warn-on-2nd-offence",
    ),
    pytest.param(
        A({0: [off()]}, ticks=range(201), away={CHAT: [(30, 50), (80, 105)]}),
        [(20, "notify", CHAT), (70, "warn", CHAT), (125, "freeze", CHAT)],
        {CHAT: 3},
        {CHAT},
        id="freeze-on-3rd-offence",
    ),
    pytest.param(
        A(
            {0: [off()]},
            ticks=range(201),
            away={CHAT: [(30, 50), (80, 105)]},
            grants={130: pass_for(CHAT, until=150)},
        ),
        [
            (20, "notify", CHAT),
            (70, "warn", CHAT),
            (125, "freeze", CHAT),
            (130, "thaw", CHAT),
            (170, "close", CHAT),
        ],
        {CHAT: 4},
        set(),
        id="close-on-4th-offence-a-repeated-freeze",
    ),
    pytest.param(
        A({0: [off()]}, ticks=range(331), grants={130: pass_for(CHAT, until=200)}),
        [
            (20, "notify", CHAT),
            (60, "warn", CHAT),
            (120, "freeze", CHAT),
            (130, "thaw", CHAT),
            (220, "warn", CHAT),
            (320, "freeze", CHAT),
        ],
        {CHAT: 2},
        {CHAT},
        id="pass-thaws-then-expiry-is-a-new-offence-after-grace",
    ),
    pytest.param(
        A({0: [off()]}, ticks=range(231), grants={0: pass_for(CHAT, until=100)}),
        [(120, "notify", CHAT), (160, "warn", CHAT), (220, "freeze", CHAT)],
        {CHAT: 1},
        {CHAT},
        id="pass-suppresses-actions-until-expiry",
    ),
    pytest.param(
        A({0: [off(GAME)]}, games=frozenset({GAME})),
        [(20, "notify", GAME), (60, "warn", GAME), (120, "close", GAME)],
        {GAME: 1},
        set(),
        id="confirmed-game-closed-where-others-freeze",
    ),
    pytest.param(
        A(
            {0: [off(GAME)]},
            games=frozenset({GAME}),
            config=EscalationConfig(close_games=False),
        ),
        [(20, "notify", GAME), (60, "warn", GAME), (120, "freeze", GAME)],
        {GAME: 1},
        {GAME},
        id="confirmed-game-frozen-when-close-games-is-off",
    ),
    pytest.param(
        A(
            {0: [off(GAME)]},
            ticks=range(201),
            away={GAME: [(30, 50), (80, 105)]},
            games=frozenset({GAME}),
        ),
        [(20, "notify", GAME), (70, "warn", GAME), (125, "close", GAME)],
        {GAME: 3},
        set(),
        id="confirmed-game-closed-on-3rd-offence",
    ),
    pytest.param(
        A({0: [off(GAME)]}),
        [(20, "notify", GAME), (60, "warn", GAME), (120, "freeze", GAME)],
        {GAME: 1},
        {GAME},
        id="unconfirmed-game-only-frozen",
    ),
    pytest.param(
        A({0: [unsure()]}, ticks=range(601)),
        [(0, "ask_user", CHAT)],
        {},
        set(),
        id="unsure-asks-once-and-never-punishes",
    ),
    pytest.param(
        A({0: [unsure()], 30: [unsure(at=30)], 31: [unsure(at=30)]}),
        [(0, "ask_user", CHAT)],
        {},
        set(),
        id="unsure-rejudged-does-not-ask-again",
    ),
    pytest.param(
        A({0: [off()], 150: [unsure(at=150)]}, ticks=range(401)),
        [
            (20, "notify", CHAT),
            (60, "warn", CHAT),
            (120, "freeze", CHAT),
            (150, "thaw", CHAT),
            (150, "ask_user", CHAT),
        ],
        {CHAT: 1},
        set(),
        id="unsure-thaws-a-frozen-app-and-asks",
    ),
    pytest.param(
        A({0: [unsure()]}, grants={0: pass_for(CHAT, until=100)}),
        [],
        {},
        set(),
        id="unsure-under-a-pass-is-not-asked",
    ),
    pytest.param(
        A({0: [unsure()]}, away={CHAT: [(0, 1000)]}),
        [],
        {},
        set(),
        id="unsure-while-absent-is-not-asked",
    ),
    pytest.param(
        A({0: [on(EDITOR)]}, ticks=range(601)),
        [],
        {},
        set(),
        id="on-task-app-never-gets-an-action",
    ),
    pytest.param(
        A({0: [on(EDITOR), off(CHAT)]}),
        [(20, "notify", CHAT), (60, "warn", CHAT), (120, "freeze", CHAT)],
        {CHAT: 1},
        {CHAT},
        id="only-the-off-task-app-is-escalated",
    ),
    pytest.param(
        A({0: [off()], 150: [on(at=150)]}, ticks=range(401)),
        [(20, "notify", CHAT), (60, "warn", CHAT), (120, "freeze", CHAT), (150, "thaw", CHAT)],
        {CHAT: 1},
        set(),
        id="judged-on-task-after-freeze-is-only-thawed",
    ),
    pytest.param(
        A({0: [off()], 10: [on(at=5)], 11: [off(at=1)]}),
        [],
        {},
        set(),
        id="older-verdict-never-replaces-a-newer-one",
    ),
    pytest.param(
        A({0: [on(at=0.5), off(at=0.25)]}),
        [],
        {},
        set(),
        id="newest-verdict-wins-within-one-step",
    ),
    pytest.param(
        A({0: [off()], 30: [off(at=30)], 90: [off(at=90)]}),
        [(20, "notify", CHAT), (60, "warn", CHAT), (120, "freeze", CHAT)],
        {CHAT: 1},
        {CHAT},
        id="rejudged-off-keeps-the-clock",
    ),
    pytest.param(
        A({0: [off()]}, ticks=range(261), length_s=200),
        [(20, "notify", CHAT), (60, "warn", CHAT), (120, "freeze", CHAT), (200, "thaw", CHAT)],
        {CHAT: 1},
        set(),
        id="session-end-thaws-and-stops",
    ),
    pytest.param(
        A({-30: [off(at=-30)]}, ticks=range(-30, 26)),
        [(20, "notify", CHAT)],
        {CHAT: 1},
        set(),
        id="clock-starts-with-the-session",
    ),
    pytest.param(
        A({0: [off(VIDEO, scope="domain")]}),
        [(20, "notify", VIDEO), (60, "warn", VIDEO), (120, "redirect_tab", VIDEO)],
        {VIDEO: 1},
        set(),
        id="web-key-redirected-not-frozen",
    ),
    pytest.param(
        # Each redirect takes the page off screen, as the extension does.
        A(
            {0: [off(VIDEO, scope="domain")]},
            ticks=range(201),
            away={VIDEO: [(121, 150), (151, 201)]},
        ),
        [
            (20, "notify", VIDEO),
            (60, "warn", VIDEO),
            (120, "redirect_tab", VIDEO),
            (150, "redirect_tab", VIDEO),
        ],
        {VIDEO: 1},
        set(),
        id="web-key-redirected-is-held-and-redirected-again-on-return",
    ),
    pytest.param(
        # Back pressed before any step saw the blocked page: still on screen, so sent again
        # at every step until it's gone (presence known: an `away` entry, here after the end).
        A({0: [off(VIDEO, scope="domain")]}, ticks=range(0, 141, 4), away={VIDEO: [(900, 901)]}),
        [
            (20, "notify", VIDEO),
            (60, "warn", VIDEO),
            (120, "redirect_tab", VIDEO),
            (124, "redirect_tab", VIDEO),
            (128, "redirect_tab", VIDEO),
            (132, "redirect_tab", VIDEO),
            (136, "redirect_tab", VIDEO),
            (140, "redirect_tab", VIDEO),
        ],
        {VIDEO: 1},
        set(),
        id="a-blocked-site-still-on-screen-is-redirected-again",
    ),
    pytest.param(
        A(
            {0: [off(VIDEO, scope="domain")]},
            ticks=range(201),
            away={VIDEO: [(121, 150)]},
            grants={140: pass_for(VIDEO, 400)},
        ),
        [(20, "notify", VIDEO), (60, "warn", VIDEO), (120, "redirect_tab", VIDEO)],
        {VIDEO: 1},
        set(),
        id="a-pass-releases-a-redirected-web-key",
    ),
    pytest.param(
        A({0: [off()]}, ticks=range(401), away={CHAT: [(150, 160)]}),
        [(20, "notify", CHAT), (60, "warn", CHAT), (120, "freeze", CHAT)],
        {CHAT: 1},
        {CHAT},
        id="frozen-app-out-of-sight-stays-frozen-and-held",
    ),
    pytest.param(
        A({0: [off()]}, ticks=[0, 10, 130, 140]),
        [(130, "freeze", CHAT)],
        {CHAT: 1},
        {CHAT},
        id="late-step-sends-only-the-highest-rung",
    ),
    pytest.param(
        A({0: [off()]}, ticks=range(131), config=EscalationConfig(notify_after_s=0)),
        [(0, "notify", CHAT), (60, "warn", CHAT), (120, "freeze", CHAT)],
        {CHAT: 1},
        {CHAT},
        id="no-grace-notifies-at-once",
    ),
]


@pytest.mark.parametrize(("script", "expected", "strikes", "frozen"), CASES)
def test_ladder(
    script: Script,
    expected: list[tuple[float, str, str]],
    strikes: dict[str, int],
    frozen: set[str],
) -> None:
    state, log = play(script)
    assert [(tick, a.kind, a.app_id) for tick, a in log] == expected
    assert state.strikes == strikes
    assert state.frozen == frozen


def test_offtask_since_holds_the_open_episodes_start() -> None:
    state, _ = play(A({0: [off()]}, ticks=range(61), away={CHAT: [(30, 50)]}))
    assert state.offtask_since == {CHAT: T0 + 50}
    # Back in sight while frozen: held, so no new episode opens.
    state, _ = play(A({0: [off()]}, ticks=range(201), away={CHAT: [(150, 160)]}))
    assert (state.offtask_since, state.frozen) == ({}, {CHAT})


def test_a_restarted_daemon_repeats_nothing() -> None:
    # 65 s into a counted offence: notify and warn went out before the restart.
    state = session(
        verdicts={CHAT: off()}, offtask_since={CHAT: T0}, strikes={CHAT: 1}, ladder={CHAT: "warn"}
    )
    after, actions = step(state, [], [], T0 + 65)
    assert (after, actions) == (state, [])
    after, actions = step(after, [], [], T0 + 120)
    assert [(a.kind, a.app_id) for a in actions] == [("freeze", CHAT)]
    assert after.ladder == {CHAT: "freeze"}


def test_ladder_holds_the_rung_sent_until_the_episode_ends() -> None:
    state, _ = play(A({0: [off()]}, ticks=range(61)))
    assert state.ladder == {CHAT: "warn"}
    state, _ = play(A({0: [off()], 70: [on(at=70)]}, ticks=range(71)))
    assert state.ladder == {}
    # A web key records the rung its redirect stood for.
    state, _ = play(A({0: [off(VIDEO, scope="domain")]}, ticks=range(121)))
    assert state.ladder == {VIDEO: "freeze"}


def test_triggers_do_not_change_the_result() -> None:
    kinds = (
        "session_start",
        "new_app",
        "focus_change",
        "spike",
        "tab_change",
        "pass_expired",
        "periodic",
    )
    triggers = [Trigger(kind=kind, app_id=CHAT, ts=T0 + 20) for kind in kinds]
    state = session(verdicts={CHAT: off()}, offtask_since={CHAT: T0})
    rejudged = [off(at=20)]
    with_triggers = step(state, rejudged, triggers, T0 + 20)
    assert with_triggers == step(state, rejudged, [], T0 + 20)
    assert [(a.kind, a.app_id) for a in with_triggers[1]] == [("notify", CHAT)]
    assert step(session(), [], triggers, T0) == (session(), [])


def test_step_never_mutates_its_input() -> None:
    state = session(
        verdicts={CHAT: off(), GAME: off(GAME), VIDEO: unsure(VIDEO), EDITOR: off(EDITOR)},
        offtask_since={CHAT: T0, GAME: T0 + 100},
        strikes={CHAT: 2, GAME: 1},
        ladder={CHAT: "warn"},
        frozen={EDITOR},
        passes=[pass_for(EDITOR, until=1000)],
    )
    before = state.model_dump()
    fresh = [off(VIDEO, at=130, scope="domain"), unsure(CHAT, at=130)]
    after, actions = step(state, fresh, [], T0 + 125, games={GAME})
    # It did change things: GAME's grace ends on its 2nd strike, VIDEO's episode opens.
    assert [(a.kind, a.app_id) for a in actions] == [
        ("ask_user", CHAT),
        ("thaw", EDITOR),
        ("warn", GAME),
    ]
    assert (after.offtask_since, after.strikes, after.ladder) == (
        {GAME: T0 + 100, VIDEO: T0 + 125},
        {CHAT: 2, GAME: 2},
        {GAME: "warn"},
    )
    assert state.model_dump() == before
    # Nor does the result share anything mutable with the input.
    for verdict in after.verdicts.values():
        verdict.reason = "changed"
    after.verdicts.clear()
    after.offtask_since.clear()
    after.strikes.clear()
    after.ladder.clear()
    after.frozen.clear()
    after.passes[0].reason = "changed"
    after.passes.clear()
    after.task.keywords.clear()
    assert state.model_dump() == before


def test_messages_name_the_task() -> None:
    _, log = play(
        A(
            {0: [off(), off(GAME), off(VIDEO, scope="domain")], 150: [unsure(at=150)]},
            ticks=range(151),
            games=frozenset({GAME}),
        )
    )
    kinds = {a.kind for _, a in log}
    assert kinds == {"notify", "warn", "freeze", "close", "redirect_tab", "thaw", "ask_user"}
    for _, action in log:
        assert action.tab_id is None  # the caller knows the tabs; it fills in redirect_tab's
        if action.kind == "thaw":
            assert action.message is None
        else:
            assert action.message is not None and f'"{TASK}"' in action.message
