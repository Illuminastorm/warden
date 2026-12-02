"""Pure escalation policy (BUILD_PLAN Chunk 7): turn verdicts and time into actions.

``step(state, verdicts, triggers, now)`` is the whole interface. It does no I/O and reads no
clock (``now`` comes in). It never mutates its input: it returns a new ``SessionState`` and
the actions due at ``now``. Thresholds come from ``warden.config.EscalationConfig``.

Keys
    Everything is keyed by ``Verdict.app_id``: an app id, or a domain when the verdict's
    scope is ``"domain"`` (a *web key*).

Episodes
    A key is off-task while all four hold: the session is running
    (``started_at <= now < ends_at``), its newest verdict is ``"off"``, it is present, and no
    pass covers it. An unbroken off-task stretch is an *episode*. It opens at the first step
    that sees the key off-task (``offtask_since[key] = now``) and ends as soon as one of the
    four stops holding; the next stretch is a new episode with a new grace period. Judging a
    key ``"off"`` again does not restart its clock.

Offences (strikes)
    An offence is an episode that outlasts the grace period (``notify_after_s``). Its strike
    is recorded once, by the step at which the grace period ends, which is also the step that
    sends the episode's first action. Leaving within the grace period costs nothing.

The ladder
    Once its grace period is over, an episode stands on the higher of two rungs:

    - by time off-task: notify (``notify_after_s``), warn (``warn_after_s``), freeze
      (``freeze_after_s``);
    - by its strike: notify (1st), warn (``warn_at_strike``), freeze (``freeze_at_strike``),
      close (``close_at_strike``, the config's "repeated freeze").

    With ``close_games``, a confirmed game (``games``) is closed where another app would be
    frozen. Time alone never closes anything else. A web key gets ``redirect_tab`` where an
    app would be frozen or closed, and never enters ``frozen``. A step sends at most one
    escalation per key: the rung reached, if it is above the rung reached at the previous
    step (``since``), so a late step goes straight to the highest rung due.

Never punishment
    - ``"on"``: no action, ever; an app frozen under an earlier ``"off"`` is thawed.
    - ``"unsure"``: one ``ask_user`` when a key becomes unsure while present, not covered by a
      pass and in a running session; never escalated; thawed if frozen.
    - A pass suppresses every action but ``thaw`` until ``Pass.until``. If the key is still
      off-task then, a new episode opens, with a new grace period.
    - A freeze needs a standing reason. A frozen key is thawed as soon as the session isn't
      running, its verdict isn't ``"off"``, or a pass covers it. Absence alone keeps it
      frozen (Warden never loses track of an app it froze), and a frozen key opens no new
      episode: it is held, not escalated again.

The returned state assumes each action is carried out: ``freeze`` adds the key to
``frozen``; ``thaw`` and ``close`` remove it. Verdicts are merged by ``Verdict.ts``, so an
older verdict never replaces a newer one.
"""

from collections.abc import Collection, Iterable
from enum import IntEnum
from typing import Literal

from warden.config import EscalationConfig
from warden.models import Action, SessionState, Trigger, Verdict

type _Kind = Literal["notify", "warn", "freeze", "thaw", "close", "redirect_tab", "ask_user"]

DEFAULT_ESCALATION = EscalationConfig()


class _Rung(IntEnum):
    NONE = 0
    NOTIFY = 1
    WARN = 2
    FREEZE = 3
    CLOSE = 4


_RUNG_KINDS: dict[_Rung, _Kind] = {
    _Rung.NOTIFY: "notify",
    _Rung.WARN: "warn",
    _Rung.FREEZE: "freeze",
    _Rung.CLOSE: "close",
}

# The task text is the user's own; it fills a fixed template and is never a template itself.
_MESSAGES: dict[_Kind, str] = {
    "notify": 'Is this part of "{task}"?',
    "warn": 'Still off-task: this is not part of "{task}".',
    "freeze": 'Frozen: this is not part of "{task}". Ask for an override if you need it.',
    "close": 'Closed: this is not part of "{task}".',
    "redirect_tab": 'Blocked for now: this site is not part of "{task}".',
    "ask_user": 'Not sure: is this part of "{task}"?',
}


def step(
    state: SessionState,
    verdicts: Iterable[Verdict],
    triggers: Iterable[Trigger],
    now: float,
    *,
    config: EscalationConfig = DEFAULT_ESCALATION,
    games: Collection[str] = frozenset(),
    present: Collection[str] | None = None,
    since: float | None = None,
) -> tuple[SessionState, list[Action]]:
    """Advance every key's ladder to ``now``; return the new state and the actions due.

    Args:
        state: the session so far. Not modified.
        verdicts: verdicts decided since the previous step, in any order.
        triggers: this tick's triggers. The ladder runs on verdicts and time alone, so no
            trigger changes the result (a pass's expiry, for one, is read from
            ``Pass.until``); the parameter keeps the §2 interface.
        now: the current time, on the clock ``state``, ``verdicts`` and passes use.
        config: the escalation thresholds.
        games: keys confirmed to be games, which ``close_games`` lets the ladder close.
        present: keys present now (running apps, open tabs); a key not in it is out of sight
            and gets no action but ``thaw``. ``None``: unknown, so every key counts as present.
        since: the ``now`` of the previous step in this session; ``None`` on the first step
            and after a restart. A threshold is crossed when it falls in ``(since, now]``.
            With ``None``, only episodes this step opens can cross one, so a restarted daemon
            repeats nothing (a rung that came due while it was down is skipped).

    Returns:
        The new state, and the actions in key order: per key, a ``thaw`` comes before an
        ``ask_user``, and a key gets at most one escalation.
    """
    task = state.task.task
    remembered = dict(state.verdicts)
    for verdict in verdicts:
        held = remembered.get(verdict.app_id)
        if held is None or verdict.ts >= held.ts:
            remembered[verdict.app_id] = verdict

    running = state.started_at <= now < state.ends_at
    excused = {p.app_id for p in state.passes if now < p.until}
    offtask = dict(state.offtask_since)
    strikes = dict(state.strikes)
    frozen = set(state.frozen)
    actions: list[Action] = []

    for key in sorted(remembered.keys() | offtask.keys() | frozen):
        verdict = remembered.get(key)
        kind = None if verdict is None else verdict.verdict
        earlier = state.verdicts.get(key)
        here = present is None or key in present
        justified = running and kind == "off" and key not in excused  # grounds for a freeze

        if key in frozen and not justified:
            frozen.discard(key)
            actions.append(_action("thaw", key, task))
        became_unsure = kind == "unsure" and (earlier is None or earlier.verdict != "unsure")
        if became_unsure and running and here and key not in excused:
            actions.append(_action("ask_user", key, task))

        if not (justified and here):
            offtask.pop(key, None)  # not off-task now: any episode is over
            continue
        if key in offtask:
            lower = now if since is None else since
        elif key in frozen:
            continue  # held: a frozen key is not escalated again
        else:
            offtask[key] = float(now)  # a new episode
            lower = None

        start = offtask[key]
        grace_end = start + config.notify_after_s
        if now < grace_end:
            continue
        game = key in games
        if lower is None or lower < grace_end:
            strikes[key] = strikes.get(key, 0) + 1  # the offence, counted once
            reached = _Rung.NONE
        else:
            reached = _rung(lower - start, strikes.get(key, 0), game, config)
        due = _rung(now - start, strikes.get(key, 0), game, config)
        if due <= reached:
            continue

        web = verdict is not None and verdict.scope == "domain"
        if web and due >= _Rung.FREEZE:
            actions.append(_action("redirect_tab", key, task))
            continue
        actions.append(_action(_RUNG_KINDS[due], key, task))
        if due == _Rung.FREEZE:
            frozen.add(key)
        elif due == _Rung.CLOSE:
            frozen.discard(key)

    after = state.model_copy(
        update={
            "verdicts": remembered,
            "offtask_since": offtask,
            "strikes": strikes,
            "frozen": frozen,
        }
    )
    return after.model_copy(deep=True), actions  # deep: shares nothing mutable with `state`


def _rung(elapsed: float, strike: int, game: bool, config: EscalationConfig) -> _Rung:
    """The rung an episode stands on ``elapsed`` seconds in (past its grace period), as
    offence number ``strike``."""
    # Each ladder only climbs (EscalationConfig checks), so the count of thresholds met is
    # the rung.
    by_time = _Rung.NOTIFY + sum(elapsed >= s for s in (config.warn_after_s, config.freeze_after_s))
    by_strike = _Rung.NOTIFY + sum(
        strike >= n
        for n in (config.warn_at_strike, config.freeze_at_strike, config.close_at_strike)
    )
    rung = _Rung(max(by_time, by_strike))
    if rung == _Rung.FREEZE and game and config.close_games:
        return _Rung.CLOSE
    return rung


def _action(kind: _Kind, key: str, task: str) -> Action:
    template = _MESSAGES.get(kind)
    message = None if template is None else template.format(task=task)
    return Action(kind=kind, app_id=key, message=message)
