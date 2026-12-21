"""``warden explain``: what Warden did around a moment, and why (Chunk 18).

    warden explain 10:42                    60 s either side of 10:42 today
    warden explain 10:42:05 --window 30s    30 s either side
    warden explain 2026-12-03 10:42         on a given day
    warden explain --session 1a2b           a whole session (with a time: on its days)
    warden explain 10:42 --app steam        only what concerns one app or site
    warden explain 10:42 --json

``HH:MM`` and ``HH:MM:SS`` mean today, local time. When no session ran around that time
today, they mean the same time of day in the most recent session that did.

What it shows, in time order:

- the triggers, each with the agent wake it caused: the tool calls (name, arguments, a
  short result), what the wake decided, and the error that stopped it, if any;
- the verdicts, with their source (a rule, the task profile, memory, the agent, or you)
  and reason;
- the ladder's actions, marked dry run when nothing was done;
- override decisions, and sessions starting and ending.

Then, for each app or site in the window: the verdict it already held when the window
opened (when, and from which source), and its ladder so far. Before all that, what was in
focus at that moment. With nothing in the window, it names the nearest thing before and
after.

The core is pure. ``explain(logs, since=, until=, at=, app=, now=)`` takes sessions' logs
(``Store.session_log``) and returns an ``Explanation``; ``format_explanation`` turns that
into text. The CLI does the reading, from the store opened read-only, so it works whether
the daemon runs or not. No model is asked.

The log holds untrusted text: window titles, app names, reasons and the model's wording.
``clean`` makes each string one capped line with no control or format characters, so none
can move the cursor, colour the terminal or fake a line of output.

``warden summary`` shares the helpers for reading a log: ``clean``, ``session_end``,
``match_session``, ``names``, ``table_at``, ``tab_at``, ``focus_key``, ``verdict_at``.
"""

import bisect
import json
import re
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from warden.apptable import is_browser
from warden.models import App, AppTable, Trigger, Verdict
from warden.store import (
    ActionRecord,
    AdapterEvent,
    OverrideRecord,
    SessionLog,
    SessionRecord,
    Trace,
)

STALE_S: Final = 60.0  # a snapshot vouches for what was running this long, at most
DEFAULT_WINDOW_S: Final = 60.0  # explain looks this far either side of the time asked
EARLY_S: Final = 1.0  # a session that ended more than this before its planned end ended early

NAME_CHARS: Final = 40  # an app's or site's name
TEXT_CHARS: Final = 160  # a task, reason, message, title or error
ARG_CHARS: Final = 60  # one tool-call argument
RESULT_CHARS: Final = 100  # a tool call's result

_UNSAFE = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})  # control, format (bidi), surrogates, breaks

type _Namer = Callable[[str | None], str | None]


def clean(text: object, limit: int = NAME_CHARS) -> str:
    """``text`` fit for the terminal: control and format characters (escape sequences, bidi
    overrides, line breaks) replaced by spaces, whitespace collapsed to one line, and at
    most ``limit`` characters."""
    safe = "".join(" " if unicodedata.category(c) in _UNSAFE else c for c in str(text))
    one_line = " ".join(safe.split())
    if len(one_line) <= limit:
        return one_line
    return one_line[: max(0, limit - 1)].rstrip() + "…"


# --- times, windows and sessions ------------------------------------------------------------

_WHEN = re.compile(
    r"(?:(?P<date>\d{4}-\d{2}-\d{2})[ T]+)?(?P<h>\d{1,2}):(?P<m>\d{2})(?::(?P<s>\d{2}))?"
)
_WINDOW = re.compile(r"(?:(?P<h>\d+)h)?(?:(?P<m>\d+)m)?(?:(?P<s>\d+)s?)?")


def parse_window(text: str) -> float:
    """Seconds in ``60s``, ``90``, ``2m``, ``1m30s`` or ``1h``. Raises ValueError."""
    match = _WINDOW.fullmatch(text.strip().lower())
    if not match or not any(match.groupdict().values()):
        raise ValueError(f"not a window: {clean(text, 20)!r} (try 60s, 2m or 1m30s)")
    seconds = int(match["h"] or 0) * 3600 + int(match["m"] or 0) * 60 + int(match["s"] or 0)
    if seconds <= 0:
        raise ValueError("the window must be at least a second")
    return float(seconds)


def parse_when(text: str) -> tuple[date | None, time]:
    """The day (None: not given) and time of day in ``HH:MM``, ``HH:MM:SS`` or
    ``YYYY-MM-DD HH:MM[:SS]``. Raises ValueError."""
    match = _WHEN.fullmatch(text.strip())
    if match is None:
        hint = "try 10:42, 10:42:05 or 2026-12-03 10:42"
        raise ValueError(f"not a time: {clean(text, 30)!r} ({hint})")
    try:
        day = date.fromisoformat(match["date"]) if match["date"] else None
        clock = time(int(match["h"]), int(match["m"]), int(match["s"] or 0))
    except ValueError as e:
        raise ValueError(f"not a time: {clean(text, 30)!r} ({e})") from e
    return day, clock


def timestamp(day: date, clock: time, tz: tzinfo | None) -> float:
    """``day`` at ``clock`` in ``tz`` (None: the system's local time) as Unix seconds."""
    return datetime.combine(day, clock, tzinfo=tz).timestamp()


def local_date(ts: float, tz: tzinfo | None) -> date:
    return datetime.fromtimestamp(ts, tz).date()


def session_end(record: SessionRecord, now: float) -> float:
    """When a session ended; for one still running, ``now``. One left unfinished (the daemon
    stopped and never resumed it) counts as ending at its planned end, where it will be
    closed."""
    if record.ended_at is not None:
        return record.ended_at
    state = record.state
    return max(state.started_at, min(state.ends_at, now))


def running(record: SessionRecord, now: float) -> bool:
    return record.ended_at is None and now < record.state.ends_at


def overlaps(record: SessionRecord, since: float, until: float, now: float) -> bool:
    return record.state.started_at <= until and session_end(record, now) >= since


def resolve_time(
    text: str,
    sessions: Sequence[SessionRecord],
    *,
    now: float,
    tz: tzinfo | None = None,
    window_s: float = DEFAULT_WINDOW_S,
) -> float:
    """The moment ``text`` names (``parse_when``). A time without a day is today's, unless no
    session ran within ``window_s`` of it today: then the same time of day in the most
    recent session that ran around it; with none, today's still. Raises ValueError."""
    day, clock = parse_when(text)
    if day is not None:
        return timestamp(day, clock, tz)
    today = timestamp(local_date(now, tz), clock, tz)

    def near(ts: float, record: SessionRecord) -> bool:
        return overlaps(record, ts - window_s, ts + window_s, now)

    if any(near(today, record) for record in sessions):
        return today
    for record in sorted(sessions, key=lambda r: r.state.started_at, reverse=True):
        first = local_date(record.state.started_at - window_s, tz)
        candidate = local_date(session_end(record, now) + window_s, tz)
        while candidate >= first:
            ts = timestamp(candidate, clock, tz)
            if near(ts, record):
                return ts
            candidate -= timedelta(days=1)
    return today


def match_session(records: Sequence[SessionRecord], prefix: str) -> SessionRecord:
    """The one session whose id starts with ``prefix``. Raises LookupError, saying why."""
    found = [r for r in records if r.state.session_id.startswith(prefix.strip())]
    if len(found) == 1:
        return found[0]
    shown = clean(prefix, 40)
    if not found:
        raise LookupError(f"no session matches {shown!r}")
    raise LookupError(f"{len(found)} sessions match {shown!r}: give more of the id")


def sessions_near(
    records: Sequence[SessionRecord], since: float, until: float, *, now: float
) -> list[SessionRecord]:
    """The sessions to read for a window: those it overlaps, and the nearest one ending
    before it and starting after it (where the nearest thing that happened may be)."""
    chosen = [r for r in records if overlaps(r, since, until, now)]
    before = [r for r in records if session_end(r, now) < since]
    after = [r for r in records if r.state.started_at > until]
    if before:
        chosen.append(max(before, key=lambda r: session_end(r, now)))
    if after:
        chosen.append(min(after, key=lambda r: r.state.started_at))
    unique = {r.state.session_id: r for r in chosen}
    return sorted(unique.values(), key=lambda r: (r.state.started_at, r.state.session_id))


# --- reading a session's log ----------------------------------------------------------------


def names(log: SessionLog) -> dict[str, str]:
    """Display names for a session's app ids, as last seen. A site's domain is its own
    name, so it isn't listed."""
    out: dict[str, str] = {}
    for trigger in log.triggers:
        name = trigger.detail.get("name")
        if trigger.kind == "new_app" and trigger.app_id and isinstance(name, str):
            out[trigger.app_id] = name
    for table in log.snapshots:
        for app in table.apps:
            out[app.app_id] = app.name
    return out


def table_at(tables: Sequence[AppTable], t: float, stale_s: float = STALE_S) -> AppTable | None:
    """The app table in force at ``t``: the last one logged at or before it, if it is less
    than ``stale_s`` old. (The daemon logs one at every change, and at least every
    ``snapshot_every_s`` while it senses, so an older one means it wasn't watching.)"""
    i = bisect.bisect_right(tables, t, key=lambda table: table.ts)
    if i == 0:
        return None
    table = tables[i - 1]
    return table if t < table.ts + stale_s else None


def tab_at(tabs: Sequence[AdapterEvent], t: float) -> AdapterEvent | None:
    """The last browser tab report at or before ``t``; ``tabs`` holds only those."""
    i = bisect.bisect_right(tabs, t, key=lambda event: event.ts)
    return tabs[i - 1] if i else None


def tab_site(tab: AdapterEvent | None) -> str | None:
    """The site a tab report shows in a focused browser window, else None."""
    if tab is None or tab.data.get("focused") is not True:
        return None
    domain = tab.data.get("domain")
    return domain if isinstance(domain, str) and domain else None


def focus_key(app: App, tab: AdapterEvent | None) -> str:
    """What the user looks at in the focused ``app``: for a browser whose focused window
    shows a site, that site (it has its own verdict); else the app."""
    site = tab_site(tab)
    return site if site is not None and is_browser(app) else app.app_id


def by_key(verdicts: Iterable[Verdict]) -> dict[str, list[Verdict]]:
    """Each key's verdicts in time order (of two at one moment, the one logged later last)."""
    out: dict[str, list[Verdict]] = {}
    for verdict in sorted(verdicts, key=lambda v: v.ts):
        out.setdefault(verdict.app_id, []).append(verdict)
    return out


def verdict_at(verdicts: Sequence[Verdict], t: float) -> Verdict | None:
    """The verdict in force at ``t`` among one key's ``verdicts`` (``by_key``): the newest
    decided at or before ``t``, as ``policy.step`` merges them."""
    i = bisect.bisect_right(verdicts, t, key=lambda verdict: verdict.ts)
    return verdicts[i - 1] if i else None


def end_reason(log: SessionLog) -> str | None:
    """The reason the user gave for ending the session early (``warden end``), if any."""
    reasons = [o.reason for o in log.overrides if o.action == "end_session"]
    return reasons[-1] if reasons else None


# --- the result -----------------------------------------------------------------------------


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SessionInfo(_Out):
    session_id: str
    task: str
    started_at: float
    ends_at: float  # the planned end
    ended_at: float | None  # None: not ended
    running: bool


class Call(_Out):
    """One tool call of a wake."""

    name: str
    args: dict[str, JsonValue]
    result: str  # what the harness answered, shortened to one line


class Wake(_Out):
    """The agent wake a trigger caused (its ``Trace``)."""

    ts: float
    prompt_version: str
    latency_s: float
    calls: list[Call]
    action: str | None  # the wake's own act: "notify" (it worded the nudge) or "thaw"
    action_key: str | None
    action_name: str | None
    message: str | None
    error: str | None  # why it stopped early; then nothing it decided was used


class _Entry(_Out):
    ts: float
    session_id: str


class SessionEntry(_Entry):
    kind: Literal["session_start", "session_end"]
    task: str
    minutes: int  # planned
    early_s: float | None = None  # session_end: how long before its planned end
    reason: str | None = None  # session_end: the reason given for ending early


class TriggerEntry(_Entry):
    kind: Literal["trigger"] = "trigger"
    trigger: str  # Trigger.kind
    key: str | None
    name: str | None
    detail: dict[str, JsonValue]
    wake: Wake | None = None


class VerdictEntry(_Entry):
    kind: Literal["verdict"] = "verdict"
    key: str
    name: str
    verdict: str
    source: str
    reason: str
    scope: str


class ActionEntry(_Entry):
    kind: Literal["action"] = "action"
    action: str
    key: str | None
    name: str | None
    message: str | None
    dry_run: bool
    ok: bool | None  # what the actuator reported; None if it didn't say
    detail: str | None


class OverrideEntry(_Entry):
    kind: Literal["override"] = "override"
    decision: str  # "grant", "deny" or "pause" (ending the session is its SessionEntry)
    key: str | None
    name: str | None
    minutes: float | None
    reason: str


Entry = Annotated[
    SessionEntry | TriggerEntry | VerdictEntry | ActionEntry | OverrideEntry,
    Field(discriminator="kind"),
]


class Origin(_Out):
    """Where a key's verdict came from."""

    key: str
    name: str
    session_id: str
    ts: float  # when it was decided
    verdict: str
    source: str
    reason: str


class Rung(_Out):
    ts: float
    action: str
    dry_run: bool


class Ladder(_Out):
    """A key's ladder actions in its session, up to the end of the window."""

    key: str
    name: str
    session_id: str
    steps: list[Rung]


class Focus(_Out):
    """What the user was looking at, at the moment asked about."""

    ts: float  # of the app table it comes from
    key: str  # the app, or the site its browser showed
    name: str
    app: str  # the focused app's name
    title: str | None  # its window title, or the tab's for a site, as logged (redacted)
    domain: str | None  # the site, when the app is a browser showing one
    verdict: Origin | None  # the verdict in force then


class Explanation(_Out):
    at: float | None  # the moment asked about; None for a whole session
    since: float
    until: float
    app: str | None  # the --app filter
    session: SessionInfo | None  # the session running at ``at`` (or ``since``)
    focus: Focus | None
    entries: list[Entry]  # everything in [since, until], in time order (a wake's verdicts
    # right under its trigger)
    origins: list[Origin]  # the verdicts the window's keys held when it opened
    ladders: list[Ladder]
    before: Entry | None  # with nothing in the window: the nearest thing before it
    after: Entry | None  # ... and after it


# --- the core -------------------------------------------------------------------------------

_RANK = {"session_start": 0, "trigger": 1, "verdict": 2, "action": 3, "override": 4}
_LADDER = frozenset({"notify", "warn", "freeze", "close", "redirect_tab", "thaw", "ask_user"})


def explain(
    logs: Sequence[SessionLog],
    *,
    since: float,
    until: float,
    at: float | None = None,
    app: str | None = None,
    now: float,
    stale_s: float = STALE_S,
) -> Explanation:
    """What Warden did between ``since`` and ``until`` (both included) in ``logs``, and why.
    ``at``: the moment asked about, for the session and focus then; ``app``: only entries
    about the apps or sites whose name or id holds it (case ignored)."""
    query = app.strip().casefold() if app and app.strip() else None
    point = since if at is None else at
    # One session runs at a time, so session by session, each in its own order, is time order.
    ordered = sorted(logs, key=lambda log: log.session.state.started_at)
    by_session = {log.session.state.session_id: log for log in ordered}
    named_by = {sid: names(log) for sid, log in by_session.items()}
    everything: list[Entry] = []
    covering: SessionLog | None = None
    for sid, log in by_session.items():
        named = named_by[sid]
        everything += [
            e for e in session_entries(log, named) if query is None or _concerns(e, query, named)
        ]
        if log.session.state.started_at <= point <= session_end(log.session, now):
            covering = log

    inside = [e for e in everything if since <= e.ts <= until]
    before = after = None
    if not inside:
        for entry in everything:  # the latest before, the earliest after
            if entry.ts < since and (before is None or entry.ts >= before.ts):
                before = entry
            if entry.ts > until and (after is None or entry.ts < after.ts):
                after = entry

    focus = None
    if at is not None and covering is not None:
        cid = covering.session.state.session_id
        focus = _focus(covering, at, stale_s, named_by[cid])
        if focus is not None and query is not None and not _match(focus.key, focus.name, query):
            focus = None

    mentioned: dict[tuple[str, str], None] = {}  # (session, key), in order of first mention
    for entry in inside:
        for key in _keys(entry):
            mentioned[(entry.session_id, key)] = None
    origins = []
    for sid, key in mentioned:
        if query is not None and not _match(key, named_by[sid].get(key), query):
            continue
        earlier = [v for v in by_session[sid].verdicts if v.app_id == key and v.ts < since]
        if earlier:
            origins.append(_origin(max(earlier, key=lambda v: v.ts), sid, named_by[sid]))

    acted = {(e.session_id, e.key) for e in inside if isinstance(e, ActionEntry) and e.key}
    ladders = [
        Ladder(
            key=key,
            name=named_by[sid].get(key, key),
            session_id=sid,
            steps=[
                Rung(ts=r.ts, action=r.action.kind, dry_run=r.dry_run)
                for r in by_session[sid].actions
                if r.action.app_id == key and r.action.kind in _LADDER and r.ts <= until
            ],
        )
        for sid, key in mentioned
        if (sid, key) in acted
    ]

    return Explanation(
        at=at,
        since=since,
        until=until,
        app=app,
        session=None if covering is None else _info(covering.session, now),
        focus=focus,
        entries=inside,
        origins=origins,
        ladders=ladders,
        before=before,
        after=after,
    )


def session_entries(log: SessionLog, named: dict[str, str] | None = None) -> list[Entry]:
    """Everything a session logged, as entries in time order (triggers with their wakes)."""
    named = names(log) if named is None else named
    state = log.session.state
    sid = state.session_id

    def name(key: str | None) -> str | None:
        return None if key is None else named.get(key, key)

    out: list[Entry] = [
        SessionEntry(
            kind="session_start",
            ts=state.started_at,
            session_id=sid,
            task=state.task.task,
            minutes=state.task.minutes,
        )
    ]
    wakes: dict[str, list[Trace]] = {}
    for trace in log.traces:
        wakes.setdefault(trace.trigger.model_dump_json(), []).append(trace)
    for trigger in log.triggers:
        waiting = wakes.get(trigger.model_dump_json())
        out.append(_trigger(sid, trigger, waiting.pop(0) if waiting else None, name))
    for leftover in wakes.values():  # a wake whose trigger row was lost
        out += [_trigger(sid, trace.trigger, trace, name) for trace in leftover]
    out += [
        VerdictEntry(
            ts=v.ts,
            session_id=sid,
            key=v.app_id,
            name=named.get(v.app_id, v.app_id),
            verdict=v.verdict,
            source=v.source,
            reason=v.reason,
            scope=v.scope,
        )
        for v in log.verdicts
    ]
    out += [_action(sid, record, name) for record in log.actions]
    out += [_override(sid, o, name) for o in log.overrides if o.action != "end_session"]
    ended = log.session.ended_at
    if ended is not None:
        early = ended < state.ends_at - EARLY_S
        out.append(
            SessionEntry(
                kind="session_end",
                ts=ended,
                session_id=sid,
                task=state.task.task,
                minutes=state.task.minutes,
                early_s=state.ends_at - ended if early else None,
                reason=end_reason(log) if early else None,
            )
        )
    return _with_wakes(sorted(out, key=_order))


def _with_wakes(entries: list[Entry]) -> list[Entry]:
    """``entries`` with the verdicts a wake settled right under its trigger: the agent
    loop stamps every verdict of one trigger (the cheap path's and the model's) with the
    time its wake started."""
    wakes = {e.wake.ts: e for e in reversed(entries) if isinstance(e, TriggerEntry) and e.wake}
    settled: dict[int, list[Entry]] = {}
    for entry in entries:
        if isinstance(entry, VerdictEntry) and entry.ts in wakes:
            settled.setdefault(id(wakes[entry.ts]), []).append(entry)
    moved = {id(v) for found in settled.values() for v in found}
    out: list[Entry] = []
    for entry in entries:
        if id(entry) not in moved:
            out.append(entry)
            out += settled.get(id(entry), [])
    return out


def _order(entry: Entry) -> tuple[float, int]:
    return entry.ts, _RANK.get(entry.kind, 5)  # a session's end comes last at its moment


def _trigger(sid: str, trigger: Trigger, trace: Trace | None, name: _Namer) -> TriggerEntry:
    wake = None
    if trace is not None:
        action = trace.action
        wake = Wake(
            ts=trace.ts,
            prompt_version=trace.prompt_version,
            latency_s=trace.latency_s,
            calls=[
                Call(name=call.name, args=call.args, result=_short(call.result))
                for call in trace.tool_calls
            ],
            action=None if action is None else action.kind,
            action_key=None if action is None else action.app_id,
            action_name=None if action is None else name(action.app_id),
            message=None if action is None else action.message,
            error=trace.error,
        )
    return TriggerEntry(
        ts=trigger.ts,
        session_id=sid,
        trigger=trigger.kind,
        key=trigger.app_id,
        name=name(trigger.app_id),
        detail=trigger.detail,
        wake=wake,
    )


def _action(sid: str, record: ActionRecord, name: _Namer) -> ActionEntry:
    ok: bool | None = None
    detail: str | None = None
    result = record.result
    if isinstance(result, dict):
        found_ok, found_detail = result.get("ok"), result.get("detail")
        ok = found_ok if isinstance(found_ok, bool) else None
        detail = found_detail if isinstance(found_detail, str) else None
    elif isinstance(result, str):
        detail = result
    action = record.action
    return ActionEntry(
        ts=record.ts,
        session_id=sid,
        action=action.kind,
        key=action.app_id,
        name=name(action.app_id),
        message=action.message,
        dry_run=record.dry_run,
        ok=ok,
        detail=detail,
    )


def _override(sid: str, record: OverrideRecord, name: _Namer) -> OverrideEntry:
    return OverrideEntry(
        ts=record.ts,
        session_id=sid,
        decision=record.action,
        key=record.app_id,
        name=name(record.app_id),
        minutes=record.minutes,
        reason=record.reason,
    )


def _short(value: JsonValue) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return clean(text, RESULT_CHARS)


def _keys(entry: Entry) -> list[str]:
    """The apps and sites an entry is about."""
    keys: list[str] = []
    if not isinstance(entry, SessionEntry) and entry.key is not None:
        keys.append(entry.key)
    if isinstance(entry, TriggerEntry) and entry.wake is not None:
        for call in entry.wake.calls:
            key = call.args.get("app_id")
            if isinstance(key, str) and key not in keys:
                keys.append(key)
    return keys


def _match(key: str, name: str | None, query: str) -> bool:
    return query in key.casefold() or (name is not None and query in name.casefold())


def _concerns(entry: Entry, query: str, named: dict[str, str]) -> bool:
    return any(_match(key, named.get(key), query) for key in _keys(entry))


def _origin(verdict: Verdict, sid: str, named: dict[str, str]) -> Origin:
    return Origin(
        key=verdict.app_id,
        name=named.get(verdict.app_id, verdict.app_id),
        session_id=sid,
        ts=verdict.ts,
        verdict=verdict.verdict,
        source=verdict.source,
        reason=verdict.reason,
    )


def _focus(log: SessionLog, at: float, stale_s: float, named: dict[str, str]) -> Focus | None:
    table = table_at(log.snapshots, at, stale_s)
    app = None if table is None else next((a for a in table.apps if a.focused), None)
    if table is None or app is None:
        return None
    tab = tab_at([e for e in log.events if e.kind == "browser_tab"], at)
    key = focus_key(app, tab)
    held = verdict_at(by_key(log.verdicts).get(key, []), at)
    title = app.title
    if key != app.app_id and tab is not None:  # a site: its tab's title is the current one
        tab_title = tab.data.get("title")
        title = tab_title if isinstance(tab_title, str) and tab_title else None
    return Focus(
        ts=table.ts,
        key=key,
        name=named.get(key, key),
        app=app.name,
        title=title,
        domain=None if key == app.app_id else key,
        verdict=None if held is None else _origin(held, log.session.state.session_id, named),
    )


def _info(record: SessionRecord, now: float) -> SessionInfo:
    state = record.state
    return SessionInfo(
        session_id=state.session_id,
        task=state.task.task,
        started_at=state.started_at,
        ends_at=state.ends_at,
        ended_at=record.ended_at,
        running=running(record, now),
    )


# --- text -----------------------------------------------------------------------------------

_INDENT = " " * 10  # under an entry's "HH:MM:SS  "
_VERDICTS = {"on": "on task", "off": "off task", "unsure": "unsure"}
_SOURCES = {
    "rule": "by a rule",
    "profile": "by the task profile",
    "memory": "from memory",
    "agent": "by the agent",
    "user": "by you",
}
_ACTIONS = {
    "notify": "Nudged {}",
    "warn": "Warned {}",
    "freeze": "Froze {}",
    "thaw": "Thawed {}",
    "close": "Closed {}",
    "redirect_tab": "Sent the tab away from {}",
    "ask_user": "Asked you about {}",
}
_RUNGS = {
    "notify": "nudge",
    "warn": "warning",
    "freeze": "freeze",
    "close": "close",
    "redirect_tab": "redirect",
    "thaw": "thaw",
    "ask_user": "question",
}


def clock_text(ts: float, tz: tzinfo | None = None, *, seconds: bool = True) -> str:
    """A time of day: ``09:05:22`` (or ``09:05``)."""
    return datetime.fromtimestamp(ts, tz).strftime("%H:%M:%S" if seconds else "%H:%M")


def day_text(ts: float, tz: tzinfo | None = None) -> str:
    """A day: ``Wed 2 Dec 2026``."""
    moment = datetime.fromtimestamp(ts, tz)
    return f"{moment:%a} {moment.day} {moment:%b %Y}"


def span_text(seconds: float) -> str:
    """A length of time: ``45 s``, ``12 min``, ``1h05``."""
    seconds = max(0.0, seconds)
    if seconds < 0.5:
        return "0 min"
    if seconds < 59.5:
        return f"{int(seconds + 0.5)} s"
    minutes = int(seconds / 60 + 0.5)
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60}h{minutes % 60:02d}"


def quoted(text: object, limit: int = TEXT_CHARS) -> str:
    return f'"{clean(text, limit)}"'


def short_id(session_id: str) -> str:
    """A session's id as shown: its first 8 characters (``--session`` takes any prefix)."""
    return clean(session_id[:8], 8)


def minutes_number(minutes: float) -> str:
    return f"{minutes:g}"


def verdict_text(verdict: str) -> str:
    return _VERDICTS.get(verdict, clean(verdict, 20))


def source_text(source: str) -> str:
    return _SOURCES.get(source, f"by {clean(source, 20)}")


def format_explanation(result: Explanation, *, tz: tzinfo | None = None) -> str:
    """``result`` as text for the terminal. Every string from the log goes through
    ``clean``."""

    def at_clock(ts: float) -> str:
        return clock_text(ts, tz)

    lines: list[str] = []
    if result.at is not None:
        lines.append(
            f"Around {at_clock(result.at)} on {day_text(result.at, tz)}"
            f" ({at_clock(result.since)} to {at_clock(result.until)})."
        )
    else:
        lines.append(
            f"From {at_clock(result.since)} to {at_clock(result.until)}"
            f" on {day_text(result.since, tz)}."
        )
    if result.app is not None:
        lines.append(f"Only what concerns {quoted(result.app, NAME_CHARS)}.")
    session = result.session
    if session is not None:
        lines.append(_session_line(session, tz))
    elif result.at is not None:
        lines.append("No session was running then.")
    if result.focus is not None:
        lines.append(_focus_line(result.focus, tz))
    lines.append("")

    if result.entries:
        for entry in result.entries:
            lines += _entry_lines(entry, tz)
    else:
        lines.append(
            f"Nothing happened between {at_clock(result.since)} and {at_clock(result.until)}."
        )
        for label, entry in (("Before that", result.before), ("After that", result.after)):
            if entry is None:
                lines.append(f"{label}: nothing.")
                continue
            first, *rest = _entry_lines(entry, tz, nested=False)
            when = f"{day_text(entry.ts, tz)} {at_clock(entry.ts)}"
            lines.append(f"{label}, {when}: {first}")
            lines += rest

    if result.origins:
        lines += ["", "Judged before this:"]
        for origin in result.origins:
            lines.append(
                f"  {clean(origin.name)}: {verdict_text(origin.verdict)}, "
                f"{source_text(origin.source)} at {at_clock(origin.ts)}: {quoted(origin.reason)}"
            )
    if result.ladders:
        lines += ["", "Ladder so far:"]
        for ladder in result.ladders:
            lines.append(f"  {clean(ladder.name)}: {_ladder_text(ladder, tz)}")
    return "\n".join(lines)


def _session_line(session: SessionInfo, tz: tzinfo | None) -> str:
    start = clock_text(session.started_at, tz, seconds=False)
    text = f"Session: {quoted(session.task)} ({short_id(session.session_id)}), from {start}"
    if session.running:
        return f"{text}, still running."
    end = session.ended_at if session.ended_at is not None else session.ends_at
    text += f" to {clock_text(end, tz, seconds=False)}"
    if end < session.ends_at - EARLY_S:
        return f"{text}, ended {span_text(session.ends_at - end)} early."
    return f"{text}."


def _focus_line(focus: Focus, tz: tzinfo | None) -> str:
    text = f"In focus: {clean(focus.name)}"
    if focus.domain is not None:
        text += f" in {clean(focus.app)}"
    if focus.title:
        text += f", {'tab' if focus.domain else 'window'} {quoted(focus.title, 80)}"
    held = focus.verdict
    if held is None:
        return f"{text}. No verdict yet."
    return (
        f"{text}. Judged {verdict_text(held.verdict)} {source_text(held.source)}"
        f" at {clock_text(held.ts, tz)}: {quoted(held.reason)}"
    )


def _entry_lines(entry: Entry, tz: tzinfo | None, *, nested: bool = True) -> list[str]:
    """One entry: its first line (with the time unless ``nested`` is False), then any
    indented lines under it."""
    if isinstance(entry, TriggerEntry):
        first, more = _trigger_text(entry), _wake_lines(entry, tz)
    elif isinstance(entry, VerdictEntry):
        first, more = (
            f"Verdict: {clean(entry.name)} is {verdict_text(entry.verdict)}, "
            f"{source_text(entry.source)}: {quoted(entry.reason)}",
            [],
        )
    elif isinstance(entry, ActionEntry):
        first, more = _action_text(entry), []
    elif isinstance(entry, OverrideEntry):
        first, more = _override_text(entry), []
    else:
        first, more = _session_text(entry), []
    if not nested:
        return [first, *more]
    return [f"{clock_text(entry.ts, tz)}  {first}", *more]


def _name(name: str | None, key: str | None) -> str:
    return clean(name or key or "an app")


def _trigger_text(entry: TriggerEntry) -> str:
    name = _name(entry.name, entry.key)
    detail = entry.detail
    match entry.trigger:
        case "session_start":
            apps = detail.get("apps")
            running_now = f": {apps} apps running" if isinstance(apps, int) else ""
            return f"First look at the session{running_now}."
        case "new_app":
            text = f"New app: {name}"
            markers = detail.get("markers")
            listed = (
                [clean(m, 30) for m in markers if isinstance(m, str)]
                if isinstance(markers, list)
                else []
            )
            if detail.get("game_likely") is True:
                text += f" (looks like a game{': ' + ', '.join(listed) if listed else ''})"
            return f"{text}."
        case "focus_change":
            return f"Focus moved to {name}." if entry.key else "Focus moved to no app."
        case "spike":
            resource = detail.get("resource")
            busy = f" ({clean(resource, 10)})" if isinstance(resource, str) else ""
            return f"{name} got busy{busy}."
        case "tab_change":
            return f"Tab moved to {name}."
        case "pass_expired":
            return f"The pass for {name} ran out."
        case "periodic":
            return "Periodic check."
        case other:
            return f"Trigger {clean(other, 20)}: {name}."


def _wake_lines(entry: TriggerEntry, tz: tzinfo | None) -> list[str]:
    wake = entry.wake
    if wake is None:
        return []
    count = len(wake.calls)
    made = "no tool calls" if not count else f"{count} tool call{'s' if count != 1 else ''}"
    lines = [
        f"{_INDENT}The agent woke (prompt {clean(wake.prompt_version, 20)}, "
        f"{wake.latency_s:.1f} s) and made {made}{':' if count else '.'}"
    ]
    for i, call in enumerate(wake.calls, 1):
        args = ", ".join(
            f"{clean(k, 20)}={clean(json.dumps(v, ensure_ascii=False), ARG_CHARS)}"
            for k, v in call.args.items()
        )
        lines.append(
            f"{_INDENT}  {i}. {clean(call.name, 30)}({args}) -> {clean(call.result, RESULT_CHARS)}"
        )
    if wake.error is not None:
        lines.append(
            f"{_INDENT}It stopped early: {clean(wake.error, TEXT_CHARS)}. "
            "Nothing it decided was used."
        )
    elif wake.action == "notify":
        lines.append(
            f"{_INDENT}It worded the nudge for {_name(wake.action_name, wake.action_key)}: "
            f"{quoted(wake.message or '')}"
        )
    elif wake.action == "thaw":
        lines.append(f"{_INDENT}It let {_name(wake.action_name, wake.action_key)} thaw.")
    return lines


def _action_text(entry: ActionEntry) -> str:
    name = _name(entry.name, entry.key)
    template = _ACTIONS.get(entry.action)
    text = template.format(name) if template else f"{clean(entry.action, 20)}: {name}"
    if entry.message and entry.action in ("notify", "warn", "ask_user"):
        text += f": {quoted(entry.message)}"
    if entry.dry_run:
        return f"{text} (dry run: nothing was done)."
    if entry.ok is False:
        return f"{text} (not done: {clean(entry.detail or 'no reason given', TEXT_CHARS)})."
    return f"{text}."


def _override_text(entry: OverrideEntry) -> str:
    name = _name(entry.name, entry.key)
    reason = quoted(entry.reason)
    if entry.decision == "grant":
        length = "" if entry.minutes is None else f" for {minutes_number(entry.minutes)} min"
        return f"Override granted: {name}{length}. Reason: {reason}"
    if entry.decision == "deny":
        return f"Override denied for {name}. Reason: {reason}"
    if entry.decision == "pause":
        length = "" if entry.minutes is None else f" for {minutes_number(entry.minutes)} min"
        return f"Paused{length}: nothing watched or acted on, and the end moved out to match."
    return f"Override {clean(entry.decision, 20)} for {name}. Reason: {reason}"


def _session_text(entry: SessionEntry) -> str:
    sid = short_id(entry.session_id)
    if entry.kind == "session_start":
        return f"Session started: {quoted(entry.task)} for {entry.minutes} min ({sid})."
    if entry.early_s is None:
        return f"Session ended at its planned time ({sid})."
    why = f"Reason: {quoted(entry.reason)}" if entry.reason else "No reason given."
    return f"Session ended {span_text(entry.early_s)} early ({sid}). {why}"


def _ladder_text(ladder: Ladder, tz: tzinfo | None) -> str:
    dry = [step.dry_run for step in ladder.steps]
    steps = ", ".join(
        f"{_RUNGS.get(step.action, clean(step.action, 20))} {clock_text(step.ts, tz)}"
        + (" (dry run)" if step.dry_run and not all(dry) else "")
        for step in ladder.steps
    )
    if not dry or not all(dry):
        return steps
    return f"{steps} ({'all ' if len(dry) > 1 else ''}dry run)"
