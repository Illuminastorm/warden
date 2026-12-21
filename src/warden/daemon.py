"""Asyncio main loop: sense, build, diff, dispatch (Chunk 6; actions from Chunk 8).

``Daemon(config, store).run()`` is what ``warden daemon`` (the systemd user service) runs.
It serves the control socket (``warden.control``) and the browser extension's server
(``warden.browser``), and while a session is running it ticks every ``[daemon] tick_s``:

    sense (procs + GPU) → apptable.build → smooth → diff → log triggers → policy.step
    → actions, carried out in order by a worker through warden.actuators (dry_run gated)

Between sessions nothing is sensed: no snapshots, no focus adapter, and tab reports from
the extension are dropped (the server stays up so the extension stays connected).

A session starts with ``start_session`` (``warden start``), with the task profile the user
accepted (``warden.agent.profile``; none gives an empty one): its state is logged, a focus
adapter is detected afresh (so its first event is the window focused now), the sensors
are primed so the first snapshot has real CPU and GPU readings, and that first snapshot
gives one ``session_start`` trigger, after which its apps count as seen. It ends when its
time is up or with ``end_session`` (``warden end``, or its old name ``warden stop``), which
asks no model, always works, and is logged as an ``end_session`` override, with the user's
reason, when it comes before the planned end.

Pauses: ``pause_session`` (``warden pause``) takes a break of ``[daemon] pause_minutes``
(5). A session has one break per ``[daemon] pause_every_minutes`` (30) of its planned
length, rounded down, so a 45-minute session gets one and a 20-minute one none; a break
started counts even when ended early, and one can't start during another. Everything
Warden froze is thawed, every off-task episode ends (strikes stay), queued actions are
dropped, and nothing is sensed or acted on until the break is over: at ``paused_until``
the next tick picks the session up, or ``resume_session`` (``warden resume``) does it
sooner. The break doesn't use up the session: ``ends_at`` moves out by the whole break
when it starts, and back by the part not taken on an early resume. A pause asks no model
and is logged as a ``pause`` override record with its minutes (it uses no override); a
restarted daemon counts the breaks taken from those records and carries on a break that
hasn't ended.

Overrides (Chunk 14, ``warden.agent.override``): ``warden override`` asks the daemon to open
a conversation about one blocked key (off-task, frozen or struck, with no pass in force),
then sends what the user types; the daemon runs each turn with the model and checks every
decision again when it lands: a grant needs the key still blocked and an override left
(``[override] max_per_session``, counted in ``SessionState.overrides_used``), and becomes a
``Pass`` that ``policy.step`` honours at the next tick (a frozen app is thawed). Grants and
denials are logged as ``OverrideRecord``s. One conversation at a time; opening another, or
the session ending, drops it. A model that can't be reached leaves the user the
``fallback_minutes`` pass on their own words.

Each trigger is queued for the agent (``warden.agent.loop``) with a ``Scene`` of what the
daemon knows at that moment; one wake runs at a time in its own task, so a tick never waits
for the model. A wake's verdicts go to ``add_verdict``, its trace to the store, and the
nudge wording the judge chose replaces the default text of that app's notify and warn.

Verdicts come in through ``add_verdict`` (the agent, Chunk 13, and the user's answers to
``ask_user``) and are handed to ``policy.step`` at the next tick, with the apps present now
(plus the focused tab's domain) and the confirmed games (a Steam app id or gamescope among
an app's markers). Each action's ``ActionResult`` is logged with it. A ``redirect_tab`` gets
the id of the open tab on its domain. When a session ends, and when the daemon stops,
everything Warden froze is thawed (and the ledger emptied, ``actuators.thaw_all``); on a
stop the thawed apps' episodes end too, so a resumed session starts their ladder afresh.

Logging: each focus event (title redacted) and tab report (``redact_tab``) is logged as an
adapter event, each trigger as a trigger, and the *raw* app table as a snapshot whenever
the set of apps or the focused app changes or a trigger fires, and otherwise at most every
``[daemon] snapshot_every_s``. A replay rebuilds the smoothed tables from these.

Restarts: the session is not ended when the daemon stops, so a restarted daemon picks up
the newest unfinished session that still has time left (``resume``); older or expired
unfinished sessions are closed at their planned end.

Status: ``status()`` answers ``warden status`` and the bar (``warden.status`` formats it).
Its heartbeat is ``sensed_at``, the time of the session's last tick that sensed the
desktop, so a session whose loop is stuck, or whose sensing keeps failing, shows as off.
Its ``model`` says whether the model is answering (``warden.llm.health``): both backends are
wrapped with ``watch()``, so every wake and override answer reports how it went, and a wake
or override turn that runs out of time with no answer counts as a timeout. Each session
starts ``unknown``. It only reports: a model that doesn't answer is failed open as before.
``apps()`` (``{"cmd": "apps"}``, for the window) lists the last table sensed, and the site in
front, with each row's verdict in force, off-task episode, freeze and pass; it only reads.

Fail open: a sensing error skips the tick, a store error loses that row, a focus adapter
or browser server that fails is logged and Warden carries on without it. None of it ever
acts against the user.
"""

import asyncio
import contextlib
import dataclasses
import logging
import os
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from warden import policy
from warden.actuators import Host, execute, thaw_all
from warden.adapters.base import FocusAdapter, FocusEvent, detect
from warden.agent.loop import Agent
from warden.agent.override import (
    CALLS_PER_SAY,
    MAX_REASON,
    NO_REASON,
    Conversation,
    ConversationOver,
    Decision,
    blocked,
    clean_reason,
    overrides_left,
)
from warden.agent.profile import profile_from_request
from warden.agent.tools import Scene
from warden.apptable import (
    build,
    diff,
    focused_app,
    is_page_key,
    smooth,
    tab_counts,
    tab_in_front,
    tab_trigger,
    web_key,
)
from warden.browser import BrowserServer, resolve_token
from warden.config import Config
from warden.control import ControlServer, default_socket_path
from warden.dev import DevError, DevLock
from warden.llm import Backend
from warden.llm.health import ModelHealth, backend_names, watch
from warden.models import (
    Action,
    App,
    AppTable,
    BrowserTab,
    Pass,
    ProcInfo,
    SessionState,
    Trigger,
    Verdict,
)
from warden.notebook import Notebook, NotebookError, parse_ops
from warden.redact import redact, redact_tab
from warden.store import Store

log = logging.getLogger(__name__)

MAX_TASK = 200  # characters in a task
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_FAILURE_LOG_EVERY_S = 60.0  # a failure that repeats every tick is logged this often

type Sense = Callable[[], tuple[list[ProcInfo], dict[int, float | None]]]


class TabSource(Protocol):
    """What the daemon reads from the browser extension's server (``BrowserServer``)."""

    latest: BrowserTab | None

    @property
    def connected(self) -> int: ...

    def events(self) -> AsyncIterator[BrowserTab]: ...

    async def send_action(self, action: Action, task: str) -> bool: ...


class SessionError(Exception):
    """A session command that can't be carried out; the message says why, for the user."""


def live_sense() -> Sense:
    """Sense this machine: one ``ProcSampler`` and one ``GpuSampler``, kept between calls
    so CPU and GPU use cover the time since the previous call."""
    from warden.sensors.gpu import GpuSampler
    from warden.sensors.procs import ProcSampler

    procs, gpu = ProcSampler(), GpuSampler()

    def sense() -> tuple[list[ProcInfo], dict[int, float | None]]:
        snapshot = procs.snapshot()
        return snapshot, gpu.sample([proc.pid for proc in snapshot])

    return sense


@dataclass
class _Session:
    state: SessionState
    focus: FocusEvent | None = None
    adapter: str | None = None  # the focus adapter's name, None without one
    prev: AppTable | None = None  # the last smoothed table
    table: AppTable | None = None  # the last raw table
    last_tab: BrowserTab | None = None  # the last tab reported while focused
    tab_now: BrowserTab | None = None  # the last tab reported
    pending: list[Verdict] = field(default_factory=list)  # for the next policy step
    actions: asyncio.Queue[Action] = field(default_factory=asyncio.Queue)
    triggers: int = 0
    began_at: float = 0.0  # when this daemon took the session up (started or resumed it)
    sensed_at: float | None = None  # the last tick that sensed the desktop: the heartbeat
    logged_at: float | None = None
    logged_key: tuple[frozenset[str], str | None] | None = None
    tasks: list[asyncio.Task[None]] = field(default_factory=list)
    agent: Agent | None = None
    wakes: asyncio.Queue[tuple[Trigger, Scene]] = field(default_factory=asyncio.Queue)
    wordings: dict[str, str] = field(default_factory=dict)  # key -> the judge's nudge text
    override: "_Override | None" = None  # the override conversation going on, if any
    test: bool = False  # a test session started from the dev suite; otherwise a lesson
    llm: Backend | None = None  # the judge's model for this session
    paused_at: float | None = None  # when the break began; None while watching
    paused_until: float | None = None  # when the break ends on its own
    pauses_used: int = 0  # breaks taken (out of Daemon.pauses_max)
    desk_llm: Backend | None = None  # the override desk's model for this session


@dataclass
class _Override:
    id: str
    conversation: Conversation
    busy: bool = False  # a turn is with the model
    done: bool = False  # decided, applied or abandoned: nothing more to do


class Daemon:
    """Warden's background service; see the module docstring.

    The keyword arguments let tests stand in for the machine: the control socket's path,
    how to sense (default ``live_sense()``), how to find a focus adapter, the browser
    server (``"auto"``: start one from the config; None: none), the clock and sleep, the
    ``actuators.Host`` actions run on, and ``autotick=False`` to drive ``tick()`` by hand.
    """

    def __init__(
        self,
        config: Config,
        store: Store,
        *,
        socket_path: Path | None = None,
        sense: Sense | None = None,
        focus_detect: Callable[[], FocusAdapter | None] = detect,
        browser: TabSource | Literal["auto"] | None = "auto",
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        host: Host | None = None,
        autotick: bool = True,
        llm: Backend | None = None,
        override_llm: Backend | None = None,
        notebook: Notebook | None = None,
        replay_llm: Backend | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.socket_path = default_socket_path() if socket_path is None else Path(socket_path)
        self._sense = sense
        self._focus_detect = focus_detect
        self._browser_arg = browser
        self._browser: TabSource | None = None if browser == "auto" else browser
        self._owned_browser: BrowserServer | None = None
        self._clock = clock
        self._sleep = sleep
        self._autotick = autotick
        self._host = Host() if host is None else host
        # Is the model answering? Every call of both backends reports to it (``watch``).
        self.model_health = ModelHealth(
            *backend_names(llm if llm is not None else override_llm), clock=clock
        )
        # The judge's model; None: the agent's cheap path only.
        self._llm = None if llm is None else watch(llm, self.model_health)
        # The override desk's model (``override.desk_llm_config``); the judge's by default.
        if override_llm is None or override_llm is llm:
            self._override_llm = self._llm
        else:
            self._override_llm = watch(override_llm, self.model_health)
        self._session: _Session | None = None
        self._stopping = asyncio.Event()
        self._browser_task: asyncio.Task[None] | None = None
        self._failures: dict[str, float] = {}  # what failed → when it was last logged
        self._focus_name: str | None = None  # the focus adapter this daemon's desktop has
        self.notebook = notebook
        # The dev suite (warden.dev): its lock, and what it sets for test sessions only.
        self.dev = DevLock(config.dev.password_hash, clock)
        self.dev_dry_run: bool | None = None  # None: the config's dry_run
        self.dev_model: DevModel = "configured"
        self._replay_arg = replay_llm
        self._replay_llm: Backend | None = None

    @property
    def dry_run(self) -> bool:
        """Whether actions are only logged: the config's ``dry_run``, unless a test session
        runs and the dev suite set its own. A lesson always runs on the config's."""
        session = self._session
        if session is not None and session.test and self.dev_dry_run is not None:
            return self.dev_dry_run
        return self.config.dry_run

    def lesson(self) -> bool:
        """Whether a lesson (any session but a test session) is running."""
        return self._session is not None and not self._session.test

    # --- running --------------------------------------------------------------------------

    async def run(self, *, ready: asyncio.Event | None = None) -> None:
        """Serve until ``stop()``. Raises ``ControlError`` if another daemon is running."""
        server = ControlServer(self.socket_path, self.handle)
        await server.start()
        try:
            adapter = self._detect_focus()
            self._focus_name = None if adapter is None else adapter.name
            await self._open_browser()
            await self.resume()
            log.info(
                "warden daemon ready on %s (dry_run=%s)", self.socket_path, self.config.dry_run
            )
            if ready is not None:
                ready.set()
            await self._stopping.wait()
        finally:
            await self.shutdown()
            await server.close()
            await self._close_browser()

    def stop(self) -> None:
        """Ask ``run()`` to return (from a signal handler, say)."""
        self._stopping.set()

    async def shutdown(self) -> None:
        """Stop sensing and thaw everything, without ending the session, so a restart can
        resume it; then stop the models (``_quiet_models``)."""
        session, self._session = self._session, None
        if session is not None:
            await _cancel(session.tasks)
            await self._release(session)
            log.info("daemon stopping; session %s left to resume", session.state.session_id)
        await self._quiet_models()

    async def _quiet_models(self) -> None:
        """Stop every model call still running (a Claude Code run and its MCP server, an
        override answer) and let go of what the backends hold (the local model on the GPU,
        their temporary files), so nothing keeps working on the user's data. At the end of
        a session and when Warden stops."""
        models = (self._llm, self._override_llm, self._replay_llm)
        backends = {id(b): b for b in models if b is not None}
        for backend in backends.values():
            try:
                await backend.release()
            except Exception:
                self._failed("llm", f"couldn't stop the {backend.name} backend's work")
        else:
            await self._thaw_leftovers(None)

    # --- sessions -------------------------------------------------------------------------

    async def start_session(
        self, task: object, minutes: object, profile: object = None, *, test: bool = False
    ) -> SessionState:
        """Start a session on ``task`` for ``minutes`` with the task ``profile``'s lists (an
        object; None for an empty profile). Raises ``SessionError`` when one is already
        running or the arguments are no good. ``test``: a test session from the dev suite
        (its task is marked "[test]"); otherwise it is a lesson, which locks the dev suite."""
        if self._session is not None:
            raise SessionError(
                f'a session is already running ("{self._session.state.task.task}"); '
                "end it with `warden end` first"
            )
        text = _clean_task(task)
        if test:
            text = f"{TEST_MARK} {text}"[:MAX_TASK]
        limit = self.config.daemon.max_minutes
        if isinstance(minutes, bool) or not isinstance(minutes, int) or not 1 <= minutes <= limit:
            raise SessionError(f"minutes must be a whole number from 1 to {limit}")
        try:
            task_profile = profile_from_request(text, minutes, profile)
        except ValueError as e:
            raise SessionError(f"the task profile is no good: {e}") from e
        now = self._clock()
        state = SessionState(
            session_id=uuid.uuid4().hex,
            task=task_profile,
            started_at=now,
            ends_at=now + minutes * 60,
            overrides_max=self.config.override.max_per_session,
        )
        await self._store("log_session", state)
        log.info(
            "session %s started: %d min, profile apps=%d domains=%d forbidden=%d",
            state.session_id,
            minutes,
            len(task_profile.allowed_apps),
            len(task_profile.allowed_domains),
            len(task_profile.forbidden),
        )
        if not test:
            self.dev.lock()  # a lesson: every dev unlock ends here
        self._begin(state, test=test)
        return state

    async def stop_session(self, reason: str = "warden stop") -> SessionState | None:
        """End the running session now; None if there is none. No model is involved, so
        nothing (an override conversation included) can hold it up."""
        session = self._session
        if session is None:
            return None
        await self._end(session, ts=self._clock(), reason=reason, by_user=True)
        return session.state

    async def end_session(self, reason: object = None) -> SessionState | None:
        """``warden end``: ``stop_session`` with the user's reason (cleaned; logged)."""
        return await self.stop_session(clean_reason(reason))

    def pauses_max(self, session: _Session) -> int:
        """How many breaks the session allows: one per ``[daemon] pause_every_minutes`` of
        its planned length (a 45-minute session gets one, a 90-minute one three)."""
        return session.state.task.minutes // self.config.daemon.pause_every_minutes

    async def pause_session(self) -> _Session:
        """Take one of the session's breaks, ``[daemon] pause_minutes`` long (see the module
        docstring). Raises ``SessionError`` with no session, during a break, or with none
        left."""
        session = self._session
        if session is None:
            raise SessionError("no session is running")
        if session.paused_until is not None:
            raise SessionError("already on a break")
        allowed = self.pauses_max(session)
        if session.pauses_used >= allowed:
            every = self.config.daemon.pause_every_minutes
            if allowed == 0:
                raise SessionError(f"no breaks in a session under {every} min")
            raise SessionError(
                f"no breaks left: {allowed} used (one per {every} min of the session)"
            )
        minutes = self.config.daemon.pause_minutes
        now = self._clock()
        session.paused_at, session.paused_until = now, now + minutes * 60
        session.pauses_used += 1
        _drain(session.actions)
        await self._release(session)
        state = session.state
        session.state = state.model_copy(
            update={"ends_at": state.ends_at + minutes * 60, "offtask_since": {}, "ladder": {}}
        )
        await self._store("log_session", session.state)
        await self._store(
            "log_override",
            state.session_id,
            ts=now,
            app_id=None,
            action="pause",
            minutes=float(minutes),
            reason="",
        )
        log.info("session %s paused for %d min", state.session_id, minutes)
        return session

    async def resume_session(self) -> bool:
        """End the break now; False when nothing is paused. The minutes not taken come off
        the session's end again."""
        session = self._session
        if session is None or session.paused_until is None:
            return False
        now = self._clock()
        unused = max(0.0, session.paused_until - now)
        if unused:
            session.state = session.state.model_copy(
                update={"ends_at": session.state.ends_at - unused}
            )
            await self._store("log_session", session.state)
        self._unpause(session)
        return True

    def _unpause(self, session: _Session) -> None:
        session.paused_at = session.paused_until = None
        session.sensed_at = None
        session.began_at = self._clock()  # the heartbeat counts from the end of the break
        log.info("session %s watched again", session.state.session_id)

    async def resume(self) -> SessionState | None:
        """Pick up the newest unfinished session that still has time left; close the other
        unfinished ones at their planned end. Returns the resumed session's state."""
        if self._session is not None:
            return None
        now = self._clock()
        records = await self._store("sessions") or []
        unfinished = [r for r in records if r.ended_at is None]
        live = next((r for r in reversed(unfinished) if r.state.ends_at > now), None)
        for record in unfinished:
            if record is not live:
                ends = min(record.state.ends_at, now)
                await self._store("end_session", record.state.session_id, ts=ends)
        if live is None:
            return None
        log.info("resuming session %s", live.state.session_id)
        self._begin(live.state)
        session = self._session
        assert session is not None
        pauses = [
            o
            for o in await self._store("overrides", live.state.session_id) or []
            if o.action == "pause"
        ]
        session.pauses_used = len(pauses)
        if pauses and pauses[-1].minutes and pauses[-1].ts + pauses[-1].minutes * 60 > now:
            session.paused_at = pauses[-1].ts  # restarted mid-break: the break goes on
            session.paused_until = pauses[-1].ts + pauses[-1].minutes * 60
        return live.state

    def _begin(self, state: SessionState, *, test: bool = False) -> None:
        session = _Session(state=state, began_at=self._clock(), test=test)
        session.llm, session.desk_llm = self._llm, self._override_llm
        if test and self.dev_model != "configured":
            model = self._replay() if self.dev_model == "replay" else None
            session.llm = session.desk_llm = model
        self._session = session
        self.model_health.reset()  # unknown until this session's first call
        adapter = self._detect_focus()
        if adapter is not None:
            session.adapter = adapter.name
            session.tasks.append(asyncio.create_task(self._focus_loop(session, adapter)))
        latest = self._browser.latest if self._browser is not None else None
        if latest is not None:
            session.tab_now = redact_tab(latest)
            if latest.focused:
                session.last_tab = session.tab_now
        session.agent = Agent(session.llm, self.config.agent, clock=self._clock)
        session.tasks.append(asyncio.create_task(self._action_worker(session)))
        session.tasks.append(asyncio.create_task(self._wake_worker(session)))
        if self._autotick:
            session.tasks.append(asyncio.create_task(self._session_loop(session)))

    async def _end(self, session: _Session, *, ts: float, reason: str, by_user: bool) -> None:
        if self._session is not session:
            return
        self._session = None
        current = asyncio.current_task()
        await _cancel([t for t in session.tasks if t is not current])
        await self._release(session)
        await self._quiet_models()
        state = session.state
        await self._store("end_session", state.session_id, ts=ts)
        if self.notebook is not None and not session.test:
            try:
                await asyncio.to_thread(
                    self.notebook.finish_session, state.session_id, ts - state.started_at
                )
            except Exception:
                self._failed("notebook", "couldn't close the session's study-log entry")
        if by_user and ts < state.ends_at:
            await self._store(
                "log_override",
                state.session_id,
                ts=ts,
                app_id=None,
                action="end_session",
                minutes=None,
                reason=reason,
            )
        log.info("session %s ended: %s", state.session_id, reason)

    # --- one tick ---------------------------------------------------------------------------

    async def _session_loop(self, session: _Session) -> None:
        with contextlib.suppress(Exception):
            await asyncio.to_thread(self._sense_or_live)  # primes the CPU and GPU baselines
        while self._session is session:
            await self._sleep(self.config.daemon.tick_s)
            if self._session is not session:
                return
            try:
                await self.tick()
            except Exception:
                self._failed("tick", "a tick failed; skipping it")

    async def tick(self) -> list[Trigger]:
        """Sense once and dispatch what changed; the triggers. Ends the session when its
        time is up. Does nothing between sessions."""
        session = self._session
        if session is None:
            return []
        now = self._clock()
        if now >= session.state.ends_at:
            await self._end(session, ts=session.state.ends_at, reason="time up", by_user=False)
            return []
        if session.paused_until is not None:
            if now < session.paused_until:
                return []  # on a break: nothing is sensed or acted on
            self._unpause(session)
        try:
            procs, readings = await asyncio.to_thread(self._sense_or_live)
        except Exception:
            self._failed("sense", "sensing failed; skipping this tick")
            return []
        if self._session is not session:
            return []  # ended while we were sensing
        raw = build(procs, readings, session.focus, now)
        session.sensed_at = now
        cur = smooth(session.prev, raw, smoothing_s=self.config.triggers.smoothing_s)
        if session.prev is None:
            detail: dict[str, Any] = {"apps": len(raw.apps)}
            triggers = [Trigger(kind="session_start", app_id=None, ts=now, detail=detail)]
        else:
            triggers = diff(session.prev, cur, session.state, now, config=self.config.triggers)
        session.prev, session.table = cur, raw
        await self._log_snapshot(session, raw, now, force=bool(triggers))
        await self._dispatch(session, triggers)
        await self._step(session, triggers, raw, now)
        return triggers

    def _sense_or_live(self) -> tuple[list[ProcInfo], dict[int, float | None]]:
        if self._sense is None:
            self._sense = live_sense()
        return self._sense()

    async def _log_snapshot(
        self, session: _Session, raw: AppTable, now: float, *, force: bool
    ) -> None:
        focused = focused_app(raw)
        key = (
            frozenset(app.app_id for app in raw.apps),
            None if focused is None else focused.app_id,
        )
        due = (
            force
            or session.logged_at is None
            or key != session.logged_key
            or now - session.logged_at >= self.config.daemon.snapshot_every_s
        )
        if due:
            session.logged_at, session.logged_key = now, key
            await self._store("log_snapshot", session.state.session_id, raw)

    async def _dispatch(self, session: _Session, triggers: list[Trigger]) -> None:
        """Log triggers, and queue each for the agent with what Warden knows right now."""
        for trigger in triggers:
            session.triggers += 1
            await self._store("log_trigger", session.state.session_id, trigger)
            if session.table is None:
                continue  # a tab report before the first tick: the next tick sees it
            scene = Scene(
                table=session.table,
                state=session.state,
                now=self._clock(),
                tab=session.tab_now,
                focus_adapter=session.adapter is not None,
                page_sites=self._page_sites,
            )
            session.wakes.put_nowait((trigger, scene))

    async def _wake_worker(self, session: _Session) -> None:
        """One wake at a time, in trigger order; a tick never waits for the model."""
        while True:
            trigger, scene = await session.wakes.get()
            try:
                await self._wake(session, trigger, scene)
            except Exception:
                self._failed("agent", "an agent wake failed; no verdict taken")
            finally:
                session.wakes.task_done()

    async def _wake(self, session: _Session, trigger: Trigger, scene: Scene) -> None:
        agent = session.agent
        if agent is None or self._session is not session:
            return
        # The state may have moved on while earlier wakes ran: judge against the latest.
        scene = dataclasses.replace(scene, state=session.state)  # everything else as it was
        wake = await agent.handle(trigger, scene)
        if wake.timed_out and wake.trace is not None and not wake.trace.tool_calls:
            self.model_health.timed_out()  # not one answer before the wake's deadline
        if self._session is not session:
            return  # the session ended during the wake
        for key, text in wake.messages.items():
            session.wordings.setdefault(key, text)  # the first wording stays: no flip-flopping
        if wake.trace is not None:
            await self._store("log_trace", session.state.session_id, wake.trace)
        for verdict in wake.verdicts:
            await self.add_verdict(verdict)

    # --- verdicts and actions ---------------------------------------------------------------

    async def add_verdict(self, verdict: Verdict) -> bool:
        """A verdict for the next policy step (logged now). False between sessions."""
        session = self._session
        if session is None:
            return False
        session.pending.append(verdict)
        await self._store("log_verdict", session.state.session_id, verdict)
        return True

    async def drain(self) -> None:
        """Wait until every queued action has been carried out (for tests)."""
        if self._session is not None:
            await self._session.wakes.join()
            await self._session.actions.join()

    async def _step(
        self, session: _Session, triggers: list[Trigger], raw: AppTable, now: float
    ) -> None:
        verdicts, session.pending = session.pending, []
        present = {app.app_id for app in raw.apps}
        tab = session.tab_now
        in_front = tab_in_front(raw, focus_known=session.adapter is not None)
        if tab is not None and tab_counts(tab, in_front=in_front) and (site := self._site(tab)):
            present.add(site)
        games = {app.app_id for app in raw.apps if _confirmed_game(app)}
        state, actions = policy.step(
            session.state,
            verdicts,
            triggers,
            now,
            config=self.config.escalation,
            games=games,
            present=present,
        )
        if state != session.state:
            session.state = state
            await self._store("log_session", state)
        for action in actions:
            session.actions.put_nowait(action)

    async def _action_worker(self, session: _Session) -> None:
        while True:
            action = await session.actions.get()
            try:
                if session.paused_until is not None and action.kind != "thaw":
                    log.info("on a break: dropped %s for %s", action.kind, action.app_id)
                    continue
                await self._carry_out(session, action)
            except Exception:
                self._failed("action", "carrying out an action failed; no action taken")
            finally:
                session.actions.task_done()

    async def _carry_out(self, session: _Session, action: Action) -> None:
        if action.kind == "redirect_tab" and action.tab_id is None:
            tab = next(
                (
                    t
                    for t in (session.tab_now, session.last_tab)
                    if t and self._site(t) == action.app_id
                ),
                None,
            )
            if tab is not None:
                action = action.model_copy(update={"tab_id": tab.tab_id})
        if action.kind in ("notify", "warn") and action.app_id:
            wording = session.wordings.get(action.app_id)
            if wording is not None:
                action = action.model_copy(update={"message": wording})
        now = self._clock()
        table = session.table or AppTable(ts=now, apps=[])
        result = await execute(
            action,
            table,
            self.dry_run,
            state=session.state,
            now=now,
            config=self.config.actions,
            browser=self._browser,
            host=self._host,
        )
        await self._store(
            "log_action",
            session.state.session_id,
            action,
            ts=now,
            dry_run=self.dry_run,
            result=result,
        )
        key = action.app_id
        if action.kind == "freeze" and not result.ok and key in session.state.frozen:
            # The policy counts a freeze as done when it decides it; one that was refused or
            # failed leaves the app running, so the state (and the bar) must not say frozen.
            # Its ladder stays at "freeze", so it is not retried every tick.
            state = session.state
            session.state = state.model_copy(update={"frozen": state.frozen - {key}}, deep=True)
            await self._store("log_session", session.state)
        if result.answer is not None and action.app_id is not None:
            held = session.state.verdicts.get(action.app_id)
            yes = result.answer == "yes"
            await self.add_verdict(
                Verdict(
                    app_id=action.app_id,
                    ts=self._clock(),
                    verdict="on" if yes else "off",
                    reason=f"you said it {'is' if yes else 'is not'} part of your task",
                    source="user",
                    scope=held.scope if held is not None else "app",
                )
            )

    async def _release(self, session: _Session) -> None:
        """Thaw everything frozen in this session, and anything else Warden froze; the
        thawed keys' episodes end."""
        state = session.state
        now = self._clock()
        table = session.table or AppTable(ts=now, apps=[])
        for key in sorted(state.frozen):
            thaw = Action(kind="thaw", app_id=key)
            try:
                result = await execute(thaw, table, self.dry_run, host=self._host)
            except Exception:
                self._failed("thaw", f"thawing {key} failed")
                continue
            await self._store(
                "log_action",
                state.session_id,
                thaw,
                ts=now,
                dry_run=self.dry_run,
                result=result,
            )
        await self._thaw_leftovers(state.session_id)
        if state.frozen:
            keys = state.frozen
            session.state = state.model_copy(
                update={
                    "frozen": set(),
                    "ladder": {k: v for k, v in state.ladder.items() if k not in keys},
                    "offtask_since": {
                        k: v for k, v in state.offtask_since.items() if k not in keys
                    },
                }
            )
            await self._store("log_session", session.state)

    async def _thaw_leftovers(self, session_id: str | None) -> None:
        """Thaw whatever is still in the freeze ledger (always for real: it only holds real
        freezes, perhaps from an earlier run)."""
        try:
            results = await thaw_all(host=self._host)
        except Exception:
            self._failed("thaw_all", "thawing Warden's leftover freezes failed")
            return
        for result in results:
            log.info("thawed %s, left frozen by Warden", result.app_id)
            if session_id is not None:
                await self._store(
                    "log_action",
                    session_id,
                    Action(kind="thaw", app_id=result.app_id),
                    ts=self._clock(),
                    dry_run=False,
                    result=result,
                )

    # --- focus and tabs ---------------------------------------------------------------------

    def _detect_focus(self) -> FocusAdapter | None:
        try:
            return self._focus_detect()
        except Exception:
            log.exception("focus adapter detection failed; carrying on without focus")
            return None

    async def _focus_loop(self, session: _Session, adapter: FocusAdapter) -> None:
        try:
            async for event in adapter.events():
                if self._session is not session:
                    return
                await self.on_focus(event)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("focus adapter %s failed; carrying on without focus", adapter.name)

    async def on_focus(self, event: FocusEvent) -> None:
        """A focus event: used by the next tick's table, and logged (title redacted)."""
        session = self._session
        if session is None:
            return
        session.focus = event
        data = {"pid": event.pid, "title": redact(event.title)}
        await self._store("log_event", session.state.session_id, "focus", data, ts=event.ts)

    async def on_tab(self, tab: BrowserTab) -> None:
        """A tab report from the extension: dropped between sessions; otherwise logged
        (redacted), and a ``tab_change`` trigger when the user moved to another site."""
        session = self._session
        if session is None:
            return
        tab = redact_tab(tab)
        session.tab_now = tab
        await self._store("log_event", session.state.session_id, "browser_tab", tab, ts=tab.ts)
        if not (tab.focused or tab.audible):
            return
        trigger = tab_trigger(session.last_tab, tab, self._page_sites)
        session.last_tab = tab
        if trigger is not None:
            await self._dispatch(session, [trigger])

    async def _open_browser(self) -> None:
        if self._browser_arg == "auto":
            try:
                token = resolve_token(self.config.browser)
                server = BrowserServer(token, port=self.config.browser.port)
                await server.start()
            except (OSError, ValueError) as e:
                log.warning("browser extension server not started (%s); tabs unknown", e)
            else:
                self._owned_browser = server
                self._browser = server
        if self._browser is not None:
            self._browser_task = asyncio.create_task(self._browser_loop(self._browser))

    async def _close_browser(self) -> None:
        if self._browser_task is not None:
            await _cancel([self._browser_task])
            self._browser_task = None
        if self._owned_browser is not None:
            await self._owned_browser.close()
            self._owned_browser = None
            self._browser = None

    async def _browser_loop(self, browser: TabSource) -> None:
        try:
            async for tab in browser.events():
                try:
                    await self.on_tab(tab)
                except Exception:
                    self._failed("tab", "a browser tab report failed; skipping it")
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("browser extension server failed; carrying on without tabs")

    # --- the control socket -----------------------------------------------------------------

    async def handle(self, req: dict[str, Any]) -> dict[str, Any]:
        """Answer one control request (see ``warden.control``)."""
        cmd = req.get("cmd")
        if cmd == "ping":
            return {"ok": True, "pid": os.getpid()}
        if cmd == "status":
            return {"ok": True, "status": self.status()}
        if cmd == "apps":
            return {"ok": True, **self.apps()}
        if cmd == "start":
            try:
                await self.start_session(req.get("task"), req.get("minutes"), req.get("profile"))
            except SessionError as e:
                return {"ok": False, "error": str(e)}
            return {"ok": True, "status": self.status()}
        if cmd in ("end", "stop"):  # "stop": what `warden stop` sent before `warden end`
            reason = req.get("reason") if "reason" in req else f"warden {cmd}"
            ended = await self.end_session(reason)
            return {"ok": True, "stopped": ended is not None, "status": self.status()}
        if cmd == "pause":
            try:
                await self.pause_session()
            except SessionError as e:
                return {"ok": False, "error": str(e)}
            return {"ok": True, "status": self.status()}
        if cmd == "resume":
            resumed = await self.resume_session()
            return {"ok": True, "resumed": resumed, "status": self.status()}
        if cmd in _OVERRIDE_COMMANDS:
            try:
                return {"ok": True, **await self._override_command(cmd, req)}
            except SessionError as e:
                return {"ok": False, "error": str(e)}
        if cmd in ("notebook", "notebook_apply"):
            return await self._notebook_command(cmd, req)
        if isinstance(cmd, str) and cmd.startswith("dev_"):
            try:
                return {"ok": True, **await self._dev_command(cmd, req)}
            except (DevError, SessionError) as e:
                return {"ok": False, "error": str(e)}
        return {"ok": False, "error": f"unknown command {str(cmd)[:40]!r}"}

    # --- the study notebook -------------------------------------------------------------------

    async def _notebook_command(self, cmd: str, req: dict[str, Any]) -> dict[str, Any]:
        notebook = self.notebook
        if notebook is None:
            return {"ok": False, "error": "the study notebook isn't open"}
        try:
            if cmd == "notebook_apply":
                ops = parse_ops(req.get("ops"))
                await asyncio.to_thread(notebook.apply, ops)
                return {"ok": True, "applied": len(ops)}
            return {"ok": True, "notebook": await asyncio.to_thread(notebook.snapshot)}
        except NotebookError as e:
            return {"ok": False, "error": str(e)}

    # --- the dev suite (warden.dev) -----------------------------------------------------------

    async def _dev_command(self, cmd: str, req: dict[str, Any]) -> dict[str, Any]:
        """A ``dev_*`` command. Refused while the suite is turned off in the config or a
        lesson runs; every one but ``dev_unlock`` needs a token from ``dev_unlock``."""
        if not self.config.dev.enabled:
            raise DevError("the dev suite is turned off ([dev] enabled = false)")
        if self.lesson():
            raise DevError("a lesson is running: the dev suite is off until it ends")
        if cmd == "dev_unlock":
            token = self.dev.unlock(req.get("password"))
            log.warning("dev suite unlocked")
            return {"token": token, "dev": self.dev_state()}
        token = req.get("token")
        if cmd == "dev_lock":
            self.dev.lock(token)
            return {"locked": True}
        self.dev.check(token)
        if cmd == "dev_state":
            pass
        elif cmd == "dev_set":
            self._dev_set(req)
        elif cmd == "dev_start":
            await self.start_session(req.get("task"), req.get("minutes"), None, test=True)
            log.warning("dev suite: test session started")
        elif cmd == "dev_pass":
            await self._dev_pass(req.get("key"), req.get("minutes"))
        elif cmd == "dev_verdict":
            await self._dev_verdict(req.get("key"), req.get("verdict"))
        elif cmd == "dev_rung":
            await self._dev_rung(req.get("key"), req.get("rung"))
        else:
            raise DevError(f"unknown dev command {cmd[:40]!r}")
        return {"dev": self.dev_state()}

    def dev_state(self) -> dict[str, Any]:
        """What the dev suite shows: its settings, and the test session if one runs."""
        session = self._session
        return {
            "config_dry_run": self.config.dry_run,
            "dry_run": self.dev_dry_run,
            "model": self.dev_model,
            "test_session": session is not None and session.test,
            "effective_dry_run": self.dry_run,
        }

    def _dev_set(self, req: dict[str, Any]) -> None:
        if "dry_run" in req:
            value = req["dry_run"]
            if value is not None and not isinstance(value, bool):
                raise DevError("dry_run must be true, false or null (the config's)")
            self.dev_dry_run = value
            log.warning("dev suite: test sessions' dry_run set to %s", value)
        if "model" in req:
            model = req["model"]
            if model not in _DEV_MODELS:
                raise DevError(f"model must be one of {', '.join(sorted(_DEV_MODELS))}")
            self.dev_model = model
            log.warning("dev suite: test sessions' model set to %s", model)

    def _test_session(self) -> _Session:
        session = self._session
        if session is None or not session.test:
            raise DevError("start a test session first")
        return session

    async def _dev_pass(self, key: object, minutes: object) -> None:
        """A pass for ``key``, whether it's blocked or not, counting against no override."""
        session = self._test_session()
        key = _dev_key(key)
        limit = self.config.override.max_pass_minutes
        if isinstance(minutes, bool) or not isinstance(minutes, int) or not 1 <= minutes <= 240:
            raise DevError("minutes must be a whole number from 1 to 240")
        now = self._clock()
        granted = Pass(app_id=key, until=now + minutes * 60, reason="forced in the dev suite")
        state = session.state
        session.state = state.model_copy(update={"passes": [*state.passes, granted]}, deep=True)
        await self._store("log_session", session.state)
        await self._store(
            "log_override",
            state.session_id,
            ts=now,
            app_id=key,
            action="grant",
            minutes=minutes,
            reason=f"forced in the dev suite (the desk's limit is {limit} min)",
        )

    async def _dev_verdict(self, key: object, verdict: object) -> None:
        session = self._test_session()
        key = _dev_key(key)
        if verdict not in ("on", "off", "unsure"):
            raise DevError('verdict must be "on", "off" or "unsure"')
        await self.add_verdict(
            Verdict(
                app_id=key,
                ts=self._clock(),
                verdict=verdict,
                reason="forced in the dev suite",
                source="user",
                scope=self._scope(session, key),
            )
        )

    async def _dev_rung(self, key: object, rung: object) -> None:
        """Put ``key`` on ``rung`` now: an "off" verdict (so the policy holds it there) and
        that rung's action, carried out through the actuators with dry run as it stands."""
        session = self._test_session()
        key = _dev_key(key)
        if rung not in ("notify", "warn", "freeze", "close"):
            raise DevError('rung must be "notify", "warn", "freeze" or "close"')
        now = self._clock()
        scope = self._scope(session, key)
        forced = Verdict(
            app_id=key,
            ts=now,
            verdict="off",
            reason="forced in the dev suite",
            source="user",
            scope=scope,
        )
        await self._store("log_verdict", session.state.session_id, forced)
        state = session.state
        kind: Any = rung
        if scope in ("domain", "page") and rung in ("freeze", "close"):
            kind = "redirect_tab"
        frozen = set(state.frozen)
        if kind == "freeze":
            frozen.add(key)
        elif kind == "close":
            frozen.discard(key)
        session.state = state.model_copy(
            update={
                # In the state at once, not pending: the actuators check the verdict in force.
                "verdicts": {**state.verdicts, key: forced},
                "offtask_since": {**state.offtask_since, key: state.offtask_since.get(key, now)},
                "strikes": {**state.strikes, key: max(1, state.strikes.get(key, 0))},
                "ladder": {**state.ladder, key: rung},
                "frozen": frozen,
            },
            deep=True,
        )
        await self._store("log_session", session.state)
        message = policy.message(kind, state.task.task)
        session.actions.put_nowait(Action(kind=kind, app_id=key, message=message))

    def _scope(self, session: _Session, key: str) -> Literal["app", "domain", "page"]:
        """ "app" for a key in the app table, "domain" for a site, "page" for one page of a
        page site."""
        apps = {a.app_id for a in session.table.apps} if session.table is not None else set()
        held = session.state.verdicts.get(key)
        if key in apps:
            return "app"
        if held is not None:
            return held.scope if held.scope in ("domain", "page") else "app"
        if is_page_key(key):
            return "page"
        return "domain" if "." in key and "/" not in key else "app"

    @property
    def _page_sites(self) -> tuple[str, ...]:
        return tuple(self.config.browser.page_sites)

    def _site(self, tab: BrowserTab) -> str:
        """The key of the page ``tab`` shows: ``web_key`` under ``[browser] page_sites``."""
        return web_key(tab, self._page_sites)

    def _replay(self) -> Backend:
        """The replay backend (cassettes only; no network), made the first time it's asked."""
        if self._replay_llm is None:
            backend = self._replay_arg
            if backend is None:
                from warden.llm import make_backend

                backend = make_backend(self.config.llm.model_copy(update={"backend": "replay"}))
            self._replay_llm = watch(backend, self.model_health)
        return self._replay_llm

    def status(self) -> dict[str, Any]:
        """What ``warden status`` shows, as JSON."""
        now = self._clock()
        browser = self._browser
        out: dict[str, Any] = {
            "pid": os.getpid(),
            "now": now,
            "dry_run": self.dry_run,
            "tick_s": self.config.daemon.tick_s,
            "focus_adapter": self._focus_name,
            "browser": {
                "listening": browser is not None,
                "connected": browser.connected if browser is not None else 0,
            },
            "model": self.model_health.status(),
            "pauses": {
                "minutes": self.config.daemon.pause_minutes,
                "every_minutes": self.config.daemon.pause_every_minutes,
            },
            "session": None,
        }
        session = self._session
        if session is None:
            return out
        state = session.state
        table = session.table
        focused = focused_app(table) if table is not None else None
        names = _names(state, table)
        out["session"] = {
            "id": state.session_id,
            "test": session.test,
            "task": state.task.task,
            "minutes": state.task.minutes,
            "started_at": state.started_at,
            "ends_at": state.ends_at,
            "remaining_s": max(0.0, state.ends_at - max(now, session.paused_until or now)),
            "paused_until": session.paused_until,
            "pauses_used": session.pauses_used,
            "pauses_max": self.pauses_max(session),
            "pause_minutes": self.config.daemon.pause_minutes,
            "focus_adapter": session.adapter,
            "apps": None if table is None else len(table.apps),
            "focused": None
            if focused is None
            else {"app_id": focused.app_id, "name": focused.name, "title": focused.title},
            "triggers": session.triggers,
            "offtask": sorted(state.offtask_since),
            "frozen": sorted(state.frozen),
            "strikes": dict(state.strikes),
            "overrides_used": state.overrides_used,
            "overrides_max": state.overrides_max,
            "overrides_left": overrides_left(state),
            "sensed_at": session.sensed_at,
            "watching_since": session.began_at,
            "names": names,
            "blocked": [
                {"key": b.key, "name": b.name, "status": b.status, "strikes": b.strikes}
                for b in blocked(state, now, names)
            ],
            "passes": [
                {"key": p.app_id, "name": names.get(p.app_id, p.app_id), "until": p.until}
                for p in state.passes
                if now < p.until
            ],
        }
        return out

    def apps(self) -> dict[str, Any]:
        """The app table and what Warden made of each row, as JSON (``{"cmd": "apps"}``, for
        the window): one row per app in the last table sensed, and one for the site in front
        when the browser shows one (as the policy counts it present). Each row carries the
        verdict in force (the one the policy has taken in: ``SessionState.verdicts``), its
        off-task episode (since, strikes, the highest rung sent), whether it is frozen and
        when its pass ends. With no session, or before its first sense, there are no rows.
        It only reads."""
        session = self._session
        if session is None or session.table is None:
            return {"sensed_at": None, "apps": []}
        state, now = session.state, self._clock()
        passes: dict[str, float] = {}
        for granted in state.passes:
            if now < granted.until:
                passes[granted.app_id] = max(granted.until, passes.get(granted.app_id, 0.0))

        def row(
            key: str, kind: str, name: str, app: App | None, title: str | None
        ) -> dict[str, Any]:
            held = state.verdicts.get(key)
            return {
                "key": key,
                "kind": kind,
                "name": name,
                "focused": True if app is None else app.focused,
                "title": title,
                "cpu_pct": None if app is None else app.cpu_pct,
                "gpu_pct": None if app is None else app.gpu_pct,
                "rss_mb": None if app is None else app.rss_mb,
                "is_game_likely": app is not None and app.is_game_likely,
                "verdict": None if held is None else held.verdict,
                "source": None if held is None else held.source,
                "reason": None if held is None else held.reason,
                "offtask_since": state.offtask_since.get(key),
                "strikes": state.strikes.get(key, 0),
                "rung": state.ladder.get(key),
                "frozen": key in state.frozen,
                "pass_until": passes.get(key),
            }

        table = session.table
        rows = [row(app.app_id, "app", app.name, app, app.title) for app in table.apps]
        tab = session.tab_now
        in_front = tab_in_front(table, focus_known=session.adapter is not None)
        if tab is not None and tab_counts(tab, in_front=in_front) and (site := self._site(tab)):
            rows.append(row(site, "site", tab.domain, None, tab.title or None))
        return {"sensed_at": session.sensed_at, "apps": rows}

    # --- overrides (Chunk 14) -----------------------------------------------------------------

    def say_timeout_s(self) -> float:
        """The longest one override turn may take: every model call it may make (each
        ``[override] reply_timeout_s`` per attempt, with ``[llm] retries``), plus a margin.
        Past it the turn fails as unreachable."""
        attempts = self.config.llm.retries + 1
        return CALLS_PER_SAY * attempts * self.config.override.reply_timeout_s + 5.0

    async def _override_command(self, cmd: str, req: dict[str, Any]) -> dict[str, Any]:
        if cmd == "override_open":
            return self.open_override(req.get("app_id"))
        if cmd == "override_say":
            return await self.override_say(req.get("id"), req.get("text"))
        if cmd == "override_fallback":
            return await self.override_fallback(req.get("id"))
        return self.close_override(req.get("id"))

    def open_override(self, key: object) -> dict[str, Any]:
        """Open a conversation about a blocked ``key`` (dropping any other); what the CLI
        needs to run it. Raises ``SessionError`` when there's nothing to override."""
        session = self._live_session()
        state, now = session.state, self._clock()
        names = _names(state, session.table)
        choices = {b.key: b for b in blocked(state, now, names)}
        if not isinstance(key, str) or key not in choices:
            shown = str(key)[:40] if key is not None else "nothing"
            raise SessionError(f"{shown} isn't blocked, so there's nothing to override")
        if overrides_left(state) <= 0:
            raise SessionError(
                f"no overrides left: you've used all {state.overrides_max} this session "
                "(`warden end` ends it)"
            )
        app = choices[key]
        conversation = Conversation(
            session.desk_llm, state=state, app=app, now=now, config=self.config.override
        )
        session.override = _Override(id=uuid.uuid4().hex, conversation=conversation)
        log.info("override opened for %s (%d left)", key, overrides_left(state))
        return {
            "id": session.override.id,
            "app": {"key": app.key, "name": app.name, "status": app.status},
            "overrides_left": overrides_left(state),
            "overrides_max": state.overrides_max,
            "max_minutes": self.config.override.max_pass_minutes,
            "max_turns": self.config.override.max_turns,
            "fallback_minutes": self.config.override.fallback_minutes,
            "say_timeout_s": self.say_timeout_s(),
        }

    async def override_say(self, oid: object, text: object) -> dict[str, Any]:
        """One user message to the open conversation; the model's reply, and what came of
        a decision."""
        session, current = self._open_override(oid)
        if current.busy:
            raise SessionError("still answering your last message")
        if not isinstance(text, str):
            raise SessionError("say something")
        conversation = current.conversation
        current.busy = True
        try:
            async with asyncio.timeout(self.say_timeout_s()):
                reply = await conversation.say(text)
        except TimeoutError:
            reply = conversation.fail("the model took too long", unreachable=True)
            self.model_health.timed_out()
        except ValueError as e:
            raise SessionError(str(e)) from e
        except ConversationOver as e:
            raise SessionError(str(e)) from e
        finally:
            current.busy = False
        if self._session is not session or session.override is not current:
            raise SessionError("the session ended; nothing changed")
        out: dict[str, Any] = {
            "text": reply.text,
            "turn": reply.turn,
            "over": reply.over,
            "failed": reply.failed,
            "unreachable": reply.unreachable,
            "fallback": self._fallback_minutes(session, current) if reply.failed else 0,
            "decision": None,
        }
        decision = reply.decision
        if decision is not None:
            out["decision"] = {
                "action": decision.action,
                "minutes": decision.minutes,
                "reason": decision.reason,
            }
            out.update(await self._apply(session, decision))
            current.done = True
        elif reply.over and reply.failed is None:
            turns = self.config.override.max_turns
            await self._apply(
                session,
                Decision(
                    "deny", conversation.app.key, None, None, f"no decision in {turns} replies"
                ),
            )
            current.done = True
        return out

    async def override_fallback(self, oid: object) -> dict[str, Any]:
        """The pass the user may take when the model couldn't be reached: ``[override]
        fallback_minutes``, on their own words, counted and logged like any other."""
        session, current = self._open_override(oid)
        minutes = self._fallback_minutes(session, current)
        if not minutes:
            raise SessionError("no fallback pass here: the model answered, or none is left")
        conversation = current.conversation
        said = conversation.first_text or NO_REASON
        reason = f"model unreachable; you said: {said}"[:MAX_REASON]
        current.done = True
        decision = Decision("grant", conversation.app.key, minutes, None, reason)
        return {"decision": {"action": "grant", "minutes": minutes, "reason": reason}} | (
            await self._apply(session, decision)
        )

    def close_override(self, oid: object) -> dict[str, Any]:
        """Drop the conversation (the user left it); nothing is logged."""
        session = self._session
        if session is not None and session.override is not None and session.override.id == oid:
            session.override = None
            return {"closed": True}
        return {"closed": False}

    def _live_session(self) -> _Session:
        session = self._session
        if session is None:
            raise SessionError("no session is running")
        return session

    def _open_override(self, oid: object) -> tuple[_Session, _Override]:
        session = self._live_session()
        current = session.override
        if current is None or current.id != oid or current.done:
            raise SessionError("that override conversation is over; start another one")
        return session, current

    def _fallback_minutes(self, session: _Session, current: _Override) -> int:
        conversation = current.conversation
        if not conversation.unreachable or current.done:
            return 0
        if overrides_left(session.state) <= 0:
            return 0
        return self.config.override.fallback_minutes

    async def _apply(self, session: _Session, decision: Decision) -> dict[str, Any]:
        """Carry out a decision the harness accepted, checking again against the session
        as it is now. A grant becomes a pass; grants and denials are logged. An
        end_session is left to the CLI, which confirms it with the user and sends `end`."""
        state, now = session.state, self._clock()
        sid = state.session_id
        key = decision.app_id
        if decision.action == "end_session":
            return {"applied": False}
        if decision.action == "deny":
            await self._store(
                "log_override",
                sid,
                ts=now,
                app_id=key,
                action="deny",
                minutes=None,
                reason=decision.reason,
            )
            log.info("override denied for %s", key)
            return {"applied": True}
        if key is None or decision.minutes is None:
            return {"applied": False, "why": "the decision names no app"}
        if key not in {b.key for b in blocked(state, now)}:
            return {"applied": False, "why": "it isn't blocked any more: no pass needed"}
        if overrides_left(state) <= 0:
            return {"applied": False, "why": "no overrides left this session"}
        minutes = min(decision.minutes, self.config.override.max_pass_minutes)  # belt and braces
        until = now + minutes * 60
        granted = Pass(app_id=key, until=until, reason=decision.reason)
        session.state = state.model_copy(
            update={"passes": [*state.passes, granted], "overrides_used": state.overrides_used + 1},
            deep=True,
        )
        await self._store("log_session", session.state)
        await self._store(
            "log_override",
            sid,
            ts=now,
            app_id=key,
            action="grant",
            minutes=minutes,
            reason=decision.reason,
        )
        log.info("override granted for %s: %d min", key, minutes)
        return {
            "applied": True,
            "pass": {"key": key, "minutes": minutes, "until": until},
            "overrides_left": overrides_left(session.state),
        }

    # --- plumbing -----------------------------------------------------------------------------

    async def _store(self, method: str, *args: Any, **kwargs: Any) -> Any:
        """Call a ``Store`` method in a worker thread; a failure is logged and gives None."""
        try:
            return await asyncio.to_thread(getattr(self.store, method), *args, **kwargs)
        except Exception:
            self._failed(f"store.{method}", f"store.{method} failed; that row is lost")
            return None

    def _failed(self, what: str, message: str) -> None:
        """Log a failure, with its traceback, at most every minute per kind."""
        now = time.monotonic()
        last = self._failures.get(what)
        if last is None or now - last >= _FAILURE_LOG_EVERY_S:
            self._failures[what] = now
            log.exception(message)


def _names(state: SessionState, table: AppTable | None) -> dict[str, str]:
    """Display names for the keys the status lists (off-task, frozen, struck): the app's
    name, or the key itself for a site's domain or an app out of sight."""
    apps = {} if table is None else {app.app_id: app.name for app in table.apps}
    keys = state.offtask_since.keys() | state.frozen | state.strikes.keys()
    return {key: apps.get(key, key) for key in sorted(keys)}


TEST_MARK = "[test]"

type DevModel = Literal["configured", "replay", "none"]
_DEV_MODELS: frozenset[str] = frozenset({"configured", "replay", "none"})


def _dev_key(key: object) -> str:
    if not isinstance(key, str) or not key or len(key) > 512 or _CONTROL_CHARS.search(key):
        raise DevError("name an app or a site")
    return key


_OVERRIDE_COMMANDS = frozenset(
    {"override_open", "override_say", "override_fallback", "override_close"}
)


def _confirmed_game(app: App) -> bool:
    """A game for sure: Steam launched it as one, or it runs under gamescope."""
    return any(m.startswith("steam_app_id=") or m == "gamescope" for m in app.game_markers)


def _clean_task(task: object) -> str:
    if not isinstance(task, str):
        raise SessionError("the task must be text")
    text = " ".join(_CONTROL_CHARS.sub(" ", task).split())
    if not text:
        raise SessionError("the task is empty: say what you're working on")
    if len(text) > MAX_TASK:
        raise SessionError(f"the task is too long ({len(text)} characters; at most {MAX_TASK})")
    return text


def _drain(queue: asyncio.Queue[Action]) -> None:
    while not queue.empty():
        queue.get_nowait()
        queue.task_done()


async def _cancel(tasks: list[asyncio.Task[None]]) -> None:
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
