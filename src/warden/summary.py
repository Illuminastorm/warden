"""``warden summary``: a day's sessions at a glance (Chunk 18).

    warden summary                       today's sessions
    warden summary --date 2026-12-03
    warden summary --session 1a2b        one session
    warden summary --json

Per session, and in total: the task; planned and actual length, and whether it ended early
(with the reason given to ``warden end``); time on task, off task and unknown; the top
distractions, by time off task and by episodes; the actions taken, by kind, with dry run
noted; the overrides (asked, granted, denied, their reasons and minutes, and how much of
the session's allowance went); the agent's wakes and failures, and their median latency.

Time on task
------------
Warden keeps no "on task" clock, so the summary rebuilds one from what the store holds
(``segments``):

- **What the user looked at**, at each moment: the focused app in the app table in force.
  The daemon logs a table at every change of apps or focus, and at least every
  ``snapshot_every_s`` (10 s) while it senses, so a table older than ``STALE_S`` means it
  wasn't watching. For a browser whose focused window shows a site (the extension's last
  tab report), it is that site, which has its own verdict.
- **The verdict in force** for that app or site: the newest logged at or before that
  moment, as ``policy.step`` merges them. "on" is on task. "off" is off task; the part
  under an override pass is reported apart, but still counts as off task. Anything else is
  unknown: no verdict yet, "unsure", nothing in focus, or no recent table. Unknown is
  never counted as on or off.

Without a focus adapter (no focus events in the session), Warden can't tell what the user
looked at, so the summary counts the way the ladder does: off task while an app or site
judged off is running (a focused tab's site counts as running); unknown while something
running has no verdict or is unsure; else on task.

A session still running counts up to ``now``; one never closed (the daemon stopped and
didn't resume it) up to its planned end. An episode is an unbroken stretch off task on one
app or site. Distractions add up by name, so an app relaunched under a new id counts once.

The core is pure (``summarize(logs, now=)``, ``segments(log, now=)``); ``format_summary``
turns the result into text and cleans every string from the log (``explain.clean``).
"""

import re
import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, time, timedelta, tzinfo
from itertools import pairwise
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

from warden.explain import (
    EARLY_S,
    STALE_S,
    TEXT_CHARS,
    by_key,
    clean,
    clock_text,
    day_text,
    end_reason,
    focus_key,
    minutes_number,
    names,
    quoted,
    running,
    session_end,
    short_id,
    span_text,
    tab_at,
    tab_site,
    table_at,
    timestamp,
    verdict_at,
)
from warden.store import SessionLog, SessionRecord, Trace

TOP: Final = 3  # distractions listed in the text, per ranking
UNKNOWN_NOTE_S: Final = 30.0  # unknown time worth a line saying what unknown means
MAX_ERRORS: Final = 5  # distinct wake errors kept

type State = Literal["on", "off", "unknown"]

_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_ACTION_ORDER: Final = ("notify", "warn", "freeze", "close", "redirect_tab", "ask_user", "thaw")
_ACTION_NAMES: Final = {
    "notify": ("nudge", "nudges"),
    "warn": ("warning", "warnings"),
    "freeze": ("freeze", "freezes"),
    "close": ("close", "closes"),
    "redirect_tab": ("tab redirect", "tab redirects"),
    "ask_user": ("question", "questions"),
    "thaw": ("thaw", "thaws"),
}


# --- choosing sessions ----------------------------------------------------------------------


def parse_date(text: str) -> date:
    """The day in ``YYYY-MM-DD``. Raises ValueError."""
    stripped = text.strip()
    try:
        if not _DATE.fullmatch(stripped):
            raise ValueError("use YYYY-MM-DD")
        return date.fromisoformat(stripped)
    except ValueError as e:
        raise ValueError(f"not a date: {clean(text, 20)!r} (try 2026-12-03; {e})") from e


def sessions_on(
    records: Sequence[SessionRecord], day: date, *, now: float, tz: tzinfo | None = None
) -> list[SessionRecord]:
    """The sessions that ran on ``day`` (local time in ``tz``), oldest first. One that ran
    across midnight belongs to both days."""
    start = timestamp(day, time(0), tz)
    stop = timestamp(day + timedelta(days=1), time(0), tz)
    return sorted(
        (
            r
            for r in records
            if start <= r.state.started_at < stop
            or (r.state.started_at < stop and session_end(r, now) > start)
        ),
        key=lambda r: r.state.started_at,
    )


# --- time on task ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Segment:
    """A stretch of a session with one state."""

    start: float
    end: float
    state: State
    keys: tuple[str, ...]  # with focus: what was looked at; without: what was off task
    on_pass: bool = False  # off task, under an override pass


def segments(log: SessionLog, *, now: float, stale_s: float = STALE_S) -> list[Segment]:
    """The session from start to end (or ``now``), cut where its state changes."""
    record = log.session
    start, end = record.state.started_at, session_end(record, now)
    tables = log.snapshots
    tabs = [e for e in log.events if e.kind == "browser_tab"]
    focus = any(e.kind == "focus" for e in log.events)
    verdicts = by_key(log.verdicts)
    passes = [
        (o.app_id, o.ts, o.ts + o.minutes * 60)
        for o in log.overrides
        if o.action == "grant" and o.app_id is not None and o.minutes
    ]

    def held(key: str, t: float) -> str | None:
        verdict = verdict_at(verdicts.get(key, []), t)
        return None if verdict is None else verdict.verdict

    def passed(key: str, t: float) -> bool:
        return any(k == key and since <= t < until for k, since, until in passes)

    def state_at(t: float) -> tuple[State, tuple[str, ...], bool]:
        table = table_at(tables, t, stale_s)
        if table is None:
            return "unknown", (), False
        tab = tab_at(tabs, t)
        if focus:
            app = next((a for a in table.apps if a.focused), None)
            if app is None:
                return "unknown", (), False
            key = focus_key(app, tab)
            verdict = held(key, t)
            if verdict == "on":
                return "on", (key,), False
            if verdict == "off":
                return "off", (key,), passed(key, t)
            return "unknown", (key,), False
        present = [a.app_id for a in table.apps]
        site = tab_site(tab)
        if site is not None and site not in present:
            present.append(site)
        found = {key: held(key, t) for key in present}
        offs = tuple(key for key in present if found[key] == "off")
        if offs:
            return "off", offs, all(passed(key, t) for key in offs)
        if any(v not in ("on", "off") for v in found.values()):
            return "unknown", (), False
        return "on", (), False

    cuts = {start, end}
    cuts.update(table.ts for table in tables)
    cuts.update(table.ts + stale_s for table in tables)
    cuts.update(tab.ts for tab in tabs)
    cuts.update(verdict.ts for verdict in log.verdicts)
    for _, since, until in passes:
        cuts.update((since, until))
    out: list[Segment] = []
    for a, b in pairwise(sorted(c for c in cuts if start <= c <= end)):
        state, keys, on_pass = state_at(a)
        last = out[-1] if out else None
        if last is not None and (last.state, last.keys, last.on_pass) == (state, keys, on_pass):
            out[-1] = replace(last, end=b)
        else:
            out.append(Segment(a, b, state, keys, on_pass))
    return out


# --- the result -----------------------------------------------------------------------------


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TimeSplit(_Out):
    on_s: float = 0.0
    off_s: float = 0.0  # includes pass_s
    pass_s: float = 0.0  # off task under an override pass
    unknown_s: float = 0.0


class Distraction(_Out):
    name: str
    keys: list[str]  # the app ids or domains under that name
    off_s: float
    episodes: int


class ActionCount(_Out):
    kind: str
    count: int
    dry_run: int  # how many of them were only logged


class OverrideItem(_Out):
    ts: float
    session_id: str
    key: str | None
    name: str | None
    decision: str  # "grant" or "deny"
    minutes: float | None
    reason: str


class Overrides(_Out):
    asked: int = 0  # decisions: granted + denied
    granted: int = 0
    denied: int = 0
    minutes: float = 0.0  # passes granted, in all
    used: int = 0  # of the allowance, as the session counted
    allowed: int = 0
    items: list[OverrideItem] = []


class Wakes(_Out):
    count: int = 0
    failed: int = 0
    p50_s: float | None = None  # median latency, over every wake
    errors: list[str] = []  # distinct reasons wakes stopped early


class SessionSummary(_Out):
    session_id: str
    task: str
    started_at: float
    ends_at: float  # planned
    ended_at: float | None
    end: float  # what the summary counts up to
    running: bool
    planned_s: float
    actual_s: float
    ended_early: bool
    early_s: float
    end_reason: str | None
    method: Literal["focus", "running"]  # what time on task follows (module docstring)
    time: TimeSplit
    distractions: list[Distraction]
    actions: list[ActionCount]
    overrides: Overrides
    wakes: Wakes


class Totals(_Out):
    sessions: int = 0
    planned_s: float = 0.0
    actual_s: float = 0.0
    time: TimeSplit = TimeSplit()
    distractions: list[Distraction] = []
    actions: list[ActionCount] = []
    overrides: Overrides = Overrides()
    wakes: Wakes = Wakes()


class DaySummary(_Out):
    date: str | None  # the day (ISO), or None for one session asked by id
    sessions: list[SessionSummary]
    total: Totals


# --- the core -------------------------------------------------------------------------------


def summarize(
    logs: Sequence[SessionLog],
    *,
    now: float,
    day: date | None = None,
    stale_s: float = STALE_S,
) -> DaySummary:
    """Each session in ``logs``, and all of them together."""
    ordered = sorted(logs, key=lambda log: log.session.state.started_at)
    sessions = [summarize_session(log, now=now, stale_s=stale_s) for log in ordered]
    total = Totals(
        sessions=len(sessions),
        planned_s=sum(s.planned_s for s in sessions),
        actual_s=sum(s.actual_s for s in sessions),
        time=TimeSplit(
            on_s=_round(sum(s.time.on_s for s in sessions)),
            off_s=_round(sum(s.time.off_s for s in sessions)),
            pass_s=_round(sum(s.time.pass_s for s in sessions)),
            unknown_s=_round(sum(s.time.unknown_s for s in sessions)),
        ),
        distractions=_merge([d for s in sessions for d in s.distractions]),
        actions=_count_actions((a.kind, a.count, a.dry_run) for s in sessions for a in s.actions),
        overrides=Overrides(
            asked=sum(s.overrides.asked for s in sessions),
            granted=sum(s.overrides.granted for s in sessions),
            denied=sum(s.overrides.denied for s in sessions),
            minutes=sum(s.overrides.minutes for s in sessions),
            used=sum(s.overrides.used for s in sessions),
            allowed=sum(s.overrides.allowed for s in sessions),
        ),
        wakes=_wakes([t for log in ordered for t in log.traces]),
    )
    return DaySummary(date=None if day is None else day.isoformat(), sessions=sessions, total=total)


def summarize_session(log: SessionLog, *, now: float, stale_s: float = STALE_S) -> SessionSummary:
    record = log.session
    state = record.state
    end = session_end(record, now)
    early = record.ended_at is not None and record.ended_at < state.ends_at - EARLY_S
    pieces = segments(log, now=now, stale_s=stale_s)
    named = names(log)

    def total(*states: State, on_pass: bool | None = None) -> float:
        return _round(
            sum(
                s.end - s.start
                for s in pieces
                if s.state in states and (on_pass is None or s.on_pass == on_pass)
            )
        )

    items = [
        OverrideItem(
            ts=o.ts,
            session_id=state.session_id,
            key=o.app_id,
            name=None if o.app_id is None else named.get(o.app_id, o.app_id),
            decision=o.action,
            minutes=o.minutes,
            reason=o.reason,
        )
        for o in log.overrides
        if o.action in ("grant", "deny")
    ]
    granted = [i for i in items if i.decision == "grant"]
    return SessionSummary(
        session_id=state.session_id,
        task=state.task.task,
        started_at=state.started_at,
        ends_at=state.ends_at,
        ended_at=record.ended_at,
        end=end,
        running=running(record, now),
        planned_s=_round(state.ends_at - state.started_at),
        actual_s=_round(end - state.started_at),
        ended_early=early,
        early_s=_round(state.ends_at - end) if early else 0.0,
        end_reason=end_reason(log) if early else None,
        method="focus" if any(e.kind == "focus" for e in log.events) else "running",
        time=TimeSplit(
            on_s=total("on"),
            off_s=total("off"),
            pass_s=total("off", on_pass=True),
            unknown_s=total("unknown"),
        ),
        distractions=_distractions(pieces, named),
        actions=_count_actions((r.action.kind, 1, int(r.dry_run)) for r in log.actions),
        overrides=Overrides(
            asked=len(items),
            granted=len(granted),
            denied=sum(i.decision == "deny" for i in items),
            minutes=sum(i.minutes or 0.0 for i in granted),
            used=state.overrides_used,
            allowed=state.overrides_max,
            items=items,
        ),
        wakes=_wakes(log.traces),
    )


def _round(seconds: float) -> float:
    return round(seconds, 3)


def _distractions(pieces: Sequence[Segment], named: dict[str, str]) -> list[Distraction]:
    off_s: dict[str, float] = {}
    episodes: dict[str, int] = {}
    previous: set[str] = set()
    last_end: float | None = None
    for piece in pieces:
        if last_end is None or piece.start != last_end:
            previous = set()
        offs = piece.keys if piece.state == "off" else ()
        for key in offs:
            off_s[key] = off_s.get(key, 0.0) + piece.end - piece.start
            if key not in previous:
                episodes[key] = episodes.get(key, 0) + 1
        previous, last_end = set(offs), piece.end
    return _merge(
        Distraction(
            name=named.get(key, key), keys=[key], off_s=_round(seconds), episodes=episodes[key]
        )
        for key, seconds in off_s.items()
    )


def _merge(found: Iterable[Distraction]) -> list[Distraction]:
    """Distractions added up by name (case ignored), the most time off task first."""
    merged: dict[str, Distraction] = {}
    for d in found:
        fold = d.name.casefold()
        have = merged.get(fold)
        if have is None:
            merged[fold] = d
        else:
            merged[fold] = have.model_copy(
                update={
                    "keys": have.keys + [k for k in d.keys if k not in have.keys],
                    "off_s": _round(have.off_s + d.off_s),
                    "episodes": have.episodes + d.episodes,
                }
            )
    return sorted(merged.values(), key=lambda d: (-d.off_s, -d.episodes, d.name.casefold()))


def _count_actions(rows: Iterable[tuple[str, int, int]]) -> list[ActionCount]:
    counts: dict[str, list[int]] = {}
    for kind, count, dry in rows:
        have = counts.setdefault(kind, [0, 0])
        have[0] += count
        have[1] += dry
    order = {kind: i for i, kind in enumerate(_ACTION_ORDER)}
    return [
        ActionCount(kind=kind, count=count, dry_run=dry)
        for kind, (count, dry) in sorted(
            counts.items(), key=lambda kv: (order.get(kv[0], 99), kv[0])
        )
    ]


def _wakes(traces: Sequence[Trace]) -> Wakes:
    latencies = [t.latency_s for t in traces]
    errors: list[str] = []
    for trace in traces:
        error = trace.error
        if error is not None and error not in errors and len(errors) < MAX_ERRORS:
            errors.append(error)
    return Wakes(
        count=len(latencies),
        failed=sum(t.error is not None for t in traces),
        p50_s=statistics.median(latencies) if latencies else None,
        errors=errors,
    )


# --- text -----------------------------------------------------------------------------------


def format_summary(result: DaySummary, *, tz: tzinfo | None = None) -> str:
    """``result`` as text for the terminal. Every string from the log goes through
    ``clean``."""
    count = len(result.sessions)
    if result.date is not None:
        day = date.fromisoformat(result.date)
        when = f"{day:%a} {day.day} {day:%b %Y}"
        if not count:
            return f"No sessions on {when}."
        lines = [f"Warden summary for {when}: {count} session{'s' if count != 1 else ''}."]
    else:
        lines = ["Warden summary for one session."]
    for session in result.sessions:
        lines += ["", *_session_lines(session, tz, with_day=result.date is None)]
    if count > 1:
        lines += ["", *_total_lines(result.total)]
    if result.total.time.unknown_s >= UNKNOWN_NOTE_S:
        lines += [
            "",
            "Unknown is time Warden can't count: nothing judged yet, unsure, or not watching.",
        ]
    return "\n".join(lines)


def _session_lines(s: SessionSummary, tz: tzinfo | None, *, with_day: bool) -> list[str]:
    start = clock_text(s.started_at, tz, seconds=False)
    day = f"{day_text(s.started_at, tz)}, " if with_day else ""
    if s.running:
        head = f"{quoted(s.task)} ({short_id(s.session_id)}), {day}from {start}, still running"
        length = (
            f"Length: planned {span_text(s.planned_s)}, {span_text(s.actual_s)} so far, "
            f"{span_text(s.ends_at - s.end)} left."
        )
    else:
        end = clock_text(s.end, tz, seconds=False)
        head = f"{quoted(s.task)} ({short_id(s.session_id)}), {day}{start} to {end}"
        length = f"Length: planned {span_text(s.planned_s)}, took {span_text(s.actual_s)}."
        if s.ended_early:
            why = f"Reason: {quoted(s.end_reason)}" if s.end_reason else "No reason given."
            length += f" Ended {span_text(s.early_s)} early. {why}"
    lines = [head, f"  {length}"]
    lines += [f"  {line}" for line in _time_lines(s.time, s.actual_s)]
    if s.method == "running":
        lines.append("  No focus adapter: time is counted by what was running.")
    lines += [f"  {line}" for line in _distraction_lines(s.distractions)]
    lines.append(f"  {_actions_text(s.actions)}")
    lines.append(f"  {_overrides_text(s.overrides)}")
    for item in s.overrides.items:
        name = clean(item.name or item.key or "an app")
        if item.decision == "grant":
            length_text = "" if item.minutes is None else f" for {minutes_number(item.minutes)} min"
            what = f"granted {name}{length_text}"
        else:
            what = f"denied {name}"
        lines.append(f"    {clock_text(item.ts, tz)} {what}: {quoted(item.reason)}")
    lines.append(f"  {_wakes_text(s.wakes)}")
    return lines


def _total_lines(total: Totals) -> list[str]:
    lines = [
        f"Total: {total.sessions} sessions",
        f"  Length: planned {span_text(total.planned_s)}, took {span_text(total.actual_s)}.",
    ]
    lines += [f"  {line}" for line in _time_lines(total.time, total.actual_s)]
    lines += [f"  {line}" for line in _distraction_lines(total.distractions)]
    lines.append(f"  {_actions_text(total.actions)}")
    lines.append(f"  {_overrides_text(total.overrides)}")
    lines.append(f"  {_wakes_text(total.wakes)}")
    return lines


def _time_lines(split: TimeSplit, length: float) -> list[str]:
    def part(seconds: float) -> str:
        share = round(100 * seconds / length) if length > 0 else 0
        return f"{span_text(seconds)} ({share}%)"

    lines = [
        f"Time: on task {part(split.on_s)}, off task {part(split.off_s)}, "
        f"unknown {part(split.unknown_s)}."
    ]
    if split.pass_s >= 0.5:
        lines.append(f"Of the time off task, {span_text(split.pass_s)} was on an override pass.")
    return lines


def _distraction_lines(found: Sequence[Distraction]) -> list[str]:
    if not found:
        return ["No distractions."]
    lines = []
    top = list(found[:TOP])
    listed = ", ".join(
        f"{clean(d.name)} {span_text(d.off_s)} ({_count(d.episodes, 'episode')})" for d in top
    )
    lines.append(f"Top distractions: {listed}.")
    often = sorted(found, key=lambda d: (-d.episodes, -d.off_s, d.name.casefold()))[:TOP]
    if [d.name for d in often] != [d.name for d in top]:
        counted = ", ".join(f"{clean(d.name)} {d.episodes}" for d in often)
        lines.append(f"Most episodes: {counted}.")
    return lines


def _count(n: int, thing: str) -> str:
    return f"{n} {thing}{'' if n == 1 else 's'}"


def _actions_text(actions: Sequence[ActionCount]) -> str:
    if not actions:
        return "Actions: none."
    parts = []
    for a in actions:
        one, many = _ACTION_NAMES.get(a.kind, (clean(a.kind, 20), clean(a.kind, 20)))
        parts.append(f"{a.count} {one if a.count == 1 else many}")
    count = sum(a.count for a in actions)
    dry = sum(a.dry_run for a in actions)
    if not dry:
        note = ""
    elif dry == count:
        note = " (dry run)" if count == 1 else " (all dry run)"
    else:
        note = f" ({dry} in dry run)"
    return f"Actions: {', '.join(parts)}{note}."


def _overrides_text(o: Overrides) -> str:
    allowance = f"{o.used} of {o.allowed} used"
    if not o.asked:
        return f"Overrides: none asked; {allowance}."
    granted = f"{o.granted} granted"
    if o.granted:
        granted += f" ({minutes_number(o.minutes)} min)"
    return f"Overrides: {o.asked} asked, {granted}, {o.denied} denied; {allowance}."


def _wakes_text(w: Wakes) -> str:
    if not w.count:
        return "Agent: no wakes."
    text = f"Agent: {w.count} wake{'s' if w.count != 1 else ''}, "
    if not w.failed:
        text += "none failed"
    else:
        first = f" ({clean(w.errors[0], TEXT_CHARS)})" if w.errors else ""
        text += f"{w.failed} failed{first}"
    if w.p50_s is not None:
        text += f", median {w.p50_s:.1f} s"
    return f"{text}."
