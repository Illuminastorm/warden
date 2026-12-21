"""Glanceable status (Chunk 15): ``warden status`` as text, and the bar module.

``warden status --waybar`` prints one JSON line in Waybar's ``return-type: json`` format.
Waybar's ``custom/warden`` module reads it, and so do omarchy-shell's ``command`` modules
(``docs/waybar.md`` has both). The line holds:

- ``text``: the time left and the task (``32 min · physics worksheet``). When something is
  off-task, it names that instead (``32 min · off-task: steam``). Between sessions it reads
  ``Warden idle``, and ``Warden off`` when the daemon is down or has stopped sensing. It is
  never empty: Waybar would hide the module, and omarchy-shell would show the raw JSON.
- ``alt``: the state: ``off``, ``idle``, ``ontask``, ``offtask`` or ``error``, for Waybar's
  ``format-icons``.
- ``class``: a list. The state comes first, then any of these:
  - ``active`` when off-task. omarchy-shell draws an ``active`` module in the theme's red;
    Waybar styles any class with CSS.
  - ``stalled`` when the heartbeat has stopped.
  - ``frozen`` while Warden holds an app frozen.
  - ``nomodel`` while the model isn't answering during a session (Claude Code out of usage,
    logged out, not installed, timing out): apps the cheap path can't settle go unjudged,
    so Warden takes no action on them (fail open). ``fallback`` while the fallback model
    (``[llm] fallback``) answers in its place.
  - ``dryrun`` when the daemon acts on nothing.
- ``tooltip``: the details, one fact per line. With ``nomodel`` or ``fallback``, one line
  says since when and why ("Claude Code is out of usage").
- ``percentage``: how much of the session has gone, from 0 to 100.

Waybar renders ``text`` and ``tooltip`` as Pango markup, so both are escaped by default.
``markup=False`` (``--plain``) gives plain text, for bars that don't parse markup, such as
omarchy-shell.

**Off-task** (red) means an app or site in an open off-task episode
(``SessionState.offtask_since``) that Warden isn't holding frozen: something is pulling the
user away right now. A frozen app adds the ``frozen`` class and a tooltip line, but doesn't
keep the bar red, since the user is back on task. (In a dry run the policy still counts the
app as frozen, though nothing was, so the tooltip says it "would be frozen".)

**The model** (``status["model"]``, from ``warden.llm.health``): the daemon reports whether
the calls it makes anyway got an answer. The bar shows it only during a watched session, and
``warden status`` only when the model isn't answering or the fallback is. The main text never
changes for it.

**The heartbeat** has two parts:

- Each ``warden status --waybar`` asks the daemon, waiting at most ``BAR_TIMEOUT_S``. A
  dead or hung daemon reads "Warden off" at the bar's next poll.
- The daemon reports when it last sensed the desktop (``sensed_at``). During a session,
  a daemon that answers but hasn't sensed for ``STALL_TICKS`` ticks (and at least
  ``STALL_MIN_S``) isn't watching, and the bar says "Warden off" too.

Fail open: the bar always gets a line. A status it can't read gives "Warden error".
"""

import html
import math
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from warden.control import ControlError, NotRunning, request

BAR_TIMEOUT_S = 2.0  # how long the bar waits for the daemon before calling it off
STALL_TICKS = 5  # ticks without sensing before a running session counts as unwatched...
STALL_MIN_S = 15.0  # ...but never sooner than this
TASK_CHARS = 24  # the task's length on the bar
NAME_CHARS = 20  # an off-task app's or site's name on the bar
TOOLTIP_CHARS = 80  # a task or name in the tooltip and in `warden status`

NOT_RUNNING = "The warden daemon is not running.\nStart it: systemctl --user start warden"
_RESTART = "Restart it: systemctl --user restart warden"
_JOURNAL = "journalctl --user -u warden"
_DRY_RUN = "Dry run: Warden watches and logs, and acts on nothing."
_NO_JUDGING = "Warden takes no action on apps it can't judge"
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")

type Status = dict[str, Any]


def ask_status(
    socket_path: Path | None = None, *, timeout: float | None = None
) -> tuple[Status | None, str | None]:
    """The daemon's status and None, or None and why it can't be had (for the bar's
    tooltip). Waits at most ``timeout`` seconds (default ``BAR_TIMEOUT_S``)."""
    wait = BAR_TIMEOUT_S if timeout is None else timeout
    try:
        reply = request("status", path=socket_path, timeout=wait)
    except NotRunning:
        return None, NOT_RUNNING
    except ControlError as e:  # "the warden daemon did not answer within 2 s", and the like
        why = str(e)
        return None, f"{why[:1].upper()}{why[1:]}.\n{_RESTART}"
    status = reply.get("status")
    if not isinstance(status, dict):
        return None, f"The warden daemon sent no status.\n{_RESTART}"
    return status, None


# --- the bar ----------------------------------------------------------------------------------


def waybar(
    status: Status | None, *, down: str | None = None, markup: bool = True
) -> dict[str, Any]:
    """The bar module's state for ``status`` (what ``Daemon.status()`` answers). With
    ``status`` None the daemon couldn't be asked, and ``down`` says why. See the module
    docstring for the fields."""
    try:
        bar = _bar(status, down)
    except Exception as e:  # a daemon of another version, say: the bar still gets a line
        why = f"warden status could not read the daemon's answer ({type(e).__name__}: {e})."
        bar = _state("error", "Warden error", f"{why}\n{_RESTART}")
    if markup:
        bar["text"] = html.escape(bar["text"], quote=False)
        bar["tooltip"] = html.escape(bar["tooltip"], quote=False)
    return bar


def _bar(status: Status | None, down: str | None) -> dict[str, Any]:
    if status is None:
        return _state("off", "Warden off", down or NOT_RUNNING)
    dry = ["dryrun"] if status.get("dry_run") else []
    dry_line = [_DRY_RUN] if dry else []
    session = status.get("session")
    if session is None:
        tooltip = [
            "Warden is running, with no session.",
            'Start one: warden start "what you are doing" 45m',
            *dry_line,
        ]
        return _state("idle", "Warden idle", "\n".join(tooltip), *dry)

    task = str(session["task"])
    gone = _gone_pct(session)
    paused = session.get("paused_until")
    if paused is not None:
        back = clock_text(float(paused))
        tooltip = [
            f'On a break from "{_clip(task, TOOLTIP_CHARS)}" until {back}: nothing is watched.',
            f"{minutes_text(float(session['remaining_s']))} of the session left after it, "
            f"until {clock_text(float(session['ends_at']))}.",
            "Back sooner: warden resume",
            *dry_line,
        ]
        text = f"paused till {back} · {_clip(task, TASK_CHARS)}"
        return _state("paused", text, "\n".join(tooltip), *dry, percentage=gone)
    quiet = stalled_for(status)
    if quiet is not None:
        tooltip = [
            f"Warden has sensed nothing for {_ago(quiet)}, "
            f'so it is not watching "{_clip(task, TOOLTIP_CHARS)}".',
            f"See: {_JOURNAL}",
        ]
        return _state("off", "Warden off", "\n".join(tooltip), "stalled", *dry, percentage=gone)

    left = minutes_text(float(session["remaining_s"]))
    pulling = offtask_keys(session)
    frozen = [str(key) for key in session.get("frozen") or []]
    lines = [
        f'"{_clip(task, TOOLTIP_CHARS)}": {left} left of {session["minutes"]} min, '
        f"until {clock_text(float(session['ends_at']))}"
    ]
    if pulling:
        lines.insert(0, f"Off-task: {_names(session, pulling)}")
    if frozen:
        held = "Would be frozen" if dry else "Frozen"  # a dry run froze nothing
        lines.append(f"{held}: {_names(session, frozen)}")
    note = model_note(status)
    if note is not None:
        lines.append(note.bar_line)
    tooltip = "\n".join(lines + dry_line)
    extra = ["frozen"] if frozen else []
    if note is not None:
        extra.append(note.css)
    if not pulling:
        text = f"{left} · {_clip(task, TASK_CHARS)}"
        return _state("ontask", text, tooltip, *extra, *dry, percentage=gone)
    more = f" +{len(pulling) - 1}" if len(pulling) > 1 else ""
    text = f"{left} · off-task: {_name(session, pulling[0], NAME_CHARS)}{more}"
    return _state("offtask", text, tooltip, "active", *extra, *dry, percentage=gone)


def _state(alt: str, text: str, tooltip: str, *classes: str, percentage: int = 0) -> dict[str, Any]:
    return {
        "text": text,
        "alt": alt,
        "tooltip": tooltip,
        "class": [alt, *classes],
        "percentage": percentage,
    }


def offtask_keys(session: dict[str, Any]) -> list[str]:
    """The keys pulling the user off-task now: in an open off-task episode and not frozen.
    The focused app comes first, then the rest in the daemon's order."""
    frozen = set(session.get("frozen") or [])
    keys = [str(key) for key in session.get("offtask") or [] if key not in frozen]
    focused = (session.get("focused") or {}).get("app_id")
    return sorted(keys, key=lambda key: key != focused)


def stalled_for(status: Status) -> float | None:
    """How long a running session has gone without being sensed, once that's past the
    heartbeat's limit. None while Warden is watching, between sessions, and with a
    daemon that reports no heartbeat."""
    session = status.get("session")
    tick_s, now = status.get("tick_s"), status.get("now")
    if not session or tick_s is None or now is None:
        return None
    if session.get("paused_until") is not None:
        return None  # on a break nothing is sensed, on purpose
    last = session.get("sensed_at")
    if last is None:
        last = session.get("watching_since")  # not sensed yet since the daemon took it up
    if last is None:
        return None
    quiet = float(now) - float(last)
    return quiet if quiet > max(STALL_MIN_S, STALL_TICKS * float(tick_s)) else None


@dataclass(frozen=True)
class ModelNote:
    """What the daemon says of the model, ready to print: there is one only while the model
    isn't answering (``nomodel``) or the fallback answers in its place (``fallback``)."""

    css: str  # the bar's class: "nomodel" or "fallback"
    since: str  # " since 10:42", or ""
    why: str  # " (Claude Code is out of usage)", or ""
    fallback: str  # the fallback backend's name
    last_failure: str  # "10:57, Ollama can't be reached", or ""

    @property
    def bar_line(self) -> str:
        if self.css == "nomodel":
            return f"Model not answering{self.since}{self.why}. {_NO_JUDGING}."
        return f"The fallback model ({self.fallback}) is answering{self.since}{self.why}."

    @property
    def status_line(self) -> str:
        if self.css == "nomodel":
            return f"Model: not answering{self.since}{self.why}. {_NO_JUDGING}."
        return f"Model: the fallback ({self.fallback}) is answering{self.since}{self.why}."


def model_note(status: Status) -> ModelNote | None:
    """The model's ``ModelNote``; None while it answers, before any call, and for a daemon
    that doesn't say (or says something this can't read)."""
    model = status.get("model")
    if not isinstance(model, dict):
        return None
    state = model.get("state")
    if state not in ("unavailable", "fallback"):
        return None
    reason = model.get("reason")
    failure = model.get("last_failure")
    last = ""
    if isinstance(failure, dict) and failure.get("reason"):
        when = _clock_or_none(failure.get("at"))
        what = _clip(failure["reason"], TOOLTIP_CHARS)
        last = f"{when}, {what}" if when else what
    since = _clock_or_none(model.get("since"))
    return ModelNote(
        css="nomodel" if state == "unavailable" else "fallback",
        since=f" since {since}" if since else "",
        why=f" ({_clip(reason, TOOLTIP_CHARS)})" if reason else "",
        fallback=_clip(model.get("fallback") or "unnamed", NAME_CHARS),
        last_failure=last,
    )


def _clock_or_none(ts: object) -> str | None:
    if isinstance(ts, bool) or not isinstance(ts, int | float):
        return None
    try:
        return clock_text(float(ts))
    except (OverflowError, OSError, ValueError):
        return None


def _gone_pct(session: dict[str, Any]) -> int:
    total = float(session["ends_at"]) - float(session["started_at"])
    if total <= 0:
        return 100
    gone = (total - float(session["remaining_s"])) / total
    return min(100, max(0, round(gone * 100)))


# --- warden status as text ------------------------------------------------------------------------


def format_status(status: Status) -> str:
    """``warden status`` as text."""
    mode = "dry run: nothing is acted on" if status.get("dry_run") else "live: Warden acts"
    lines = [f"Warden is running ({mode})."]
    session = status.get("session")
    if session is None:
        lines.append('No session. Start one with `warden start "what you are doing" 45m`.')
    else:
        lines.append(
            f'Session: "{session["task"]}", {minutes_text(session["remaining_s"])} left of '
            f"{session['minutes']} min (until {clock_text(session['ends_at'])})"
        )
        paused = session.get("paused_until")
        if paused is not None:
            lines.append(
                f"  paused until {clock_text(paused)}: nothing is watched (`warden resume`)"
            )
        if "pauses_max" in session:
            lines.append(f"  {pauses_text(session)}")
        quiet = None if paused is not None else stalled_for(status)
        if quiet is not None:
            lines.append(f"  not watching: nothing sensed for {_ago(quiet)} (see `{_JOURNAL}`)")
        pulling = offtask_keys(session)
        if pulling:
            lines.append(f"  off-task: {_names(session, pulling)}")
        frozen = session.get("frozen") or []
        if frozen:
            held = "would be frozen" if status.get("dry_run") else "frozen"
            lines.append(f"  {held}: {_names(session, frozen)}")
        passes = session.get("passes") or []
        if passes:
            granted = ", ".join(
                f"{_clip(p['name'], TOOLTIP_CHARS)} until {clock_text(p['until'])}" for p in passes
            )
            lines.append(f"  passes: {granted}")
        strikes = sorted(
            (_name(session, key, TOOLTIP_CHARS), n)
            for key, n in (session.get("strikes") or {}).items()
        )
        if strikes:
            lines.append("  strikes: " + ", ".join(f"{name} {n}" for name, n in strikes))
        focused = session.get("focused")
        if focused:
            title = f" — {_clip(focused['title'], TOOLTIP_CHARS)}" if focused.get("title") else ""
            lines.append(f"  focused: {_clip(focused['name'], TOOLTIP_CHARS)}{title}")
        apps = "?" if session.get("apps") is None else session["apps"]
        focus = session.get("focus_adapter") or "none"
        lines.append(f"  apps: {apps} · triggers so far: {session['triggers']} · focus: {focus}")
    note = model_note(status)
    if note is not None:
        lines.append(note.status_line)
    browser = status.get("browser") or {}
    if not browser.get("listening"):
        lines.append("Browser extension: server not running (see `warden doctor`)")
    elif browser.get("connected"):
        lines.append("Browser extension: connected")
    else:
        lines.append("Browser extension: not connected")
    return "\n".join(lines)


# --- small pieces ---------------------------------------------------------------------------------


def pauses_text(session: dict[str, Any]) -> str:
    """ "1 of 2 breaks left (5 min each)", or that the session has none."""
    most = int(session.get("pauses_max") or 0)
    if most == 0:
        return "No breaks in this session (one per 30 min of a session)."
    left = max(0, most - int(session.get("pauses_used") or 0))
    each = session.get("pause_minutes") or 5
    return f"{left} of {most} break{'s' if most != 1 else ''} left ({each} min each)."


def minutes_text(seconds: float) -> str:
    """Time left in whole minutes, rounded up as a countdown is (``1 min`` until it is
    over): ``45 min``, ``1h30``."""
    minutes = max(0, math.ceil(seconds / 60))
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60}h{minutes % 60:02d}"


def clock_text(ts: float) -> str:
    """A time of day, local: ``15:42``."""
    return datetime.fromtimestamp(ts).strftime("%H:%M")


def _ago(seconds: float) -> str:
    return f"{round(seconds)} s" if seconds < 120 else f"{round(seconds / 60)} min"


def _name(session: dict[str, Any], key: str, limit: int) -> str:
    """A key's display name: the app's name from the daemon, or the key itself (a site's
    domain, or any key from a daemon that sends no names)."""
    names = session.get("names") or {}
    return _clip(names.get(key, key), limit)


def _names(session: dict[str, Any], keys: list[str]) -> str:
    return ", ".join(_name(session, key, TOOLTIP_CHARS) for key in keys)


def _clip(text: object, limit: int) -> str:
    """One line of at most ``limit`` characters, ending in "…" when cut."""
    line = " ".join(_CONTROL_CHARS.sub(" ", str(text)).split())
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"
