"""The agent loop: on a trigger, settle what the cheap path can, wake the model for the rest
(Chunk 13).

``Agent.handle(trigger, scene)`` returns a ``Wake``: the verdicts for the daemon to pass to
``policy.step`` (through ``Daemon.add_verdict``), nudge wordings, and a ``Trace`` when the
model was woken. The model judges and the ladder acts: nothing here freezes or closes
anything.

Which keys a trigger is about:

- ``session_start``: every app running, and the open tab's domain.
- ``new_app`` / ``spike``: its app. A spike re-judges an app held "on" by the model (or a
  rule), since something new may have started inside it; the user's and the profile's say
  stand, and an app already off stays off. It wakes the model at most once per
  ``spike_cooldown_s`` per app.
- ``tab_change``: the domain.
- ``periodic``: the keys the model was unsure about, or couldn't judge in time.
- ``focus_change`` and ``pass_expired`` wake nothing (the ladder handles passes).

The cheap path, before any model call, in order: a verdict already held (a spike aside),
a pass in force, a background helper (``[agent] background_apps``, never one that looks
like a game or uses the GPU), a browser, terminal or desktop shell (on: judged by the site
or program it shows, which has its own key), then the task profile (``match_app`` /
``match_domain``), whose "on" never settles a game-like app: a game named like an allowed
program (``code``) goes to the model, while a forbidden one is still settled off. Only what
is left wakes the model, all of it in one wake, and the wake ends as soon as every key has
a verdict.

The harness (``warden.agent.tools``) caps a wake at ``max_tool_calls`` calls, and the whole
wake at ``wake_timeout_s``. Any failure (the model, a timeout, a bug) ends the wake with no
verdicts at all: Warden fails open (AGENTS.md rule 7). An ``unsure`` verdict, or a key the
model didn't get to, is left alone and checked again at the next periodic trigger; it never
reaches the ladder, so the user isn't asked about it.
"""

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cache
from importlib.resources import files

from warden.agent.profile import app_key, match_app, match_domain
from warden.agent.tools import TOOLS, Harness, Scene, data, is_shell
from warden.apptable import is_page_key, key_domain, to_prompt
from warden.config import AgentConfig
from warden.llm import AgentRunner, Backend, ChatRequest, Message, ToolCall
from warden.llm.base import check_private
from warden.models import App, Trigger, Verdict
from warden.redact import redact, scrub
from warden.store import ToolCallRecord, Trace

log = logging.getLogger("warden.agent")

PROMPT_VERSION = "warden-v3"
_GPU_BACKGROUND_MAX = 5.0  # a "background helper" using more GPU than this isn't one
_WARDEN = frozenset({"warden", "wardenwindow"})  # app_key of the CLI and of its window
_COMM_LEN = 15  # the kernel keeps this much of a process name
_RESETTABLE = frozenset({"agent", "rule"})  # verdict sources a spike may re-judge


@cache
def system_prompt() -> str:
    """The system prompt, ``prompts/warden.md``, shipped inside the package."""
    return files("warden.agent").joinpath("prompts/warden.md").read_text(encoding="utf-8")


@dataclass
class Wake:
    """What one trigger came to."""

    verdicts: list[Verdict] = field(default_factory=list)  # for the ladder
    messages: dict[str, str] = field(default_factory=dict)  # key -> nudge wording
    trace: Trace | None = None  # set when the model was woken
    timed_out: bool = False  # the wake's deadline (``wake_timeout_s``) passed


class Agent:
    """The judge for one session: remembers which keys it was unsure about and when each
    app last woke it on a spike."""

    def __init__(
        self,
        llm: Backend | None,
        config: AgentConfig | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.llm = llm  # None: the cheap path only
        self.config = AgentConfig() if config is None else config
        self._clock = clock
        self.unsure: set[str] = set()
        self._spiked: dict[str, float] = {}

    # --- which keys, and the cheap path -----------------------------------------------------

    def keys(self, trigger: Trigger, scene: Scene) -> list[str]:
        """The keys ``trigger`` asks about, in order."""
        kind = trigger.kind
        if kind == "session_start":
            keys = [app.app_id for app in scene.table.apps]
            if scene.tab is not None and scene.site and (scene.tab.focused or scene.tab.audible):
                keys.append(scene.site)
            return keys
        if kind in ("new_app", "spike", "tab_change") and trigger.app_id:
            return [trigger.app_id]
        if kind == "periodic":
            present = scene.known()
            return sorted(k for k in self.unsure if k in present)
        return []

    def cheap(self, key: str, trigger: Trigger, scene: Scene) -> Verdict | bool | None:
        """A verdict the cheap path settles ``key`` with; True: settled already, nothing to
        add; None: the model has to judge it."""
        state = scene.state
        held = state.verdicts.get(key)
        rejudge = (
            trigger.kind == "spike"
            and held is not None
            and held.verdict == "on"  # a spike may mean something new started inside it
            and held.source in _RESETTABLE
        )
        if held is not None and held.verdict != "unsure" and not rejudge:
            return True
        if any(p.app_id == key and p.until > scene.now for p in state.passes):
            return True
        app = scene.app(key)
        if app is not None:
            gpu = app.gpu_pct or 0.0
            quiet = not app.is_game_likely and gpu <= _GPU_BACKGROUND_MAX
            if quiet and _named(app.name, self.config.background_apps):
                return self._verdict(key, scene, "on", "a background helper", "rule")
            if is_shell(app) and not app.is_game_likely:
                why = "Warden itself" if app_key(app.name) in _WARDEN else "judged by what it shows"
                return self._verdict(key, scene, "on", why, "rule")
            match = match_app(state.task, app.name)
            if match == "on" and _game_like(app):
                match = None  # a name can be anything: the model judges a game
        elif is_page_key(key):
            # A page site (YouTube) holds study and distraction alike: the profile may allow
            # all of it, but never forbids it whole. The model judges each page.
            match = match_domain(state.task, key_domain(key))
            if match == "off":
                match = None
        else:
            match = match_domain(state.task, key)
        if match is not None:
            reason = (
                "the task profile allows it" if match == "on" else "the task profile forbids it"
            )
            return self._verdict(key, scene, match, reason, "profile")
        return None

    @staticmethod
    def _verdict(key: str, scene: Scene, verdict: str, reason: str, source: str) -> Verdict:
        return Verdict(
            app_id=key,
            ts=scene.now,
            verdict=verdict,  # type: ignore[arg-type]
            reason=reason,
            source=source,  # type: ignore[arg-type]
            scope=scene.scope(key),
        )

    # --- a wake ------------------------------------------------------------------------------

    async def handle(self, trigger: Trigger, scene: Scene) -> Wake:
        """Settle ``trigger``'s keys: the cheap path first, then one model wake for the rest."""
        wake = Wake()
        judge: list[str] = []
        for key in self.keys(trigger, scene):
            settled = self.cheap(key, trigger, scene)
            if isinstance(settled, Verdict):
                wake.verdicts.append(settled)
                self.unsure.discard(key)
            elif settled is None:
                judge.append(key)
        if trigger.kind == "spike":
            now = self._clock()
            judge = [
                k for k in judge if now - self._spiked.get(k, -1e18) >= self.config.spike_cooldown_s
            ]
            for key in judge:
                self._spiked[key] = now
        if not judge:
            return wake
        if self.llm is None:
            self.unsure.update(judge)
            return wake
        harness, trace, wake.timed_out = await self._wake(trigger, scene, judge)
        wake.trace = trace
        if trace.error is not None:
            self.unsure.update(judge)  # fail open: nothing from this wake is used
            return wake
        for key in judge:
            verdict = harness.verdicts.get(key)
            if verdict is None or verdict.verdict == "unsure":
                self.unsure.add(key)
            else:
                self.unsure.discard(key)
        wake.verdicts += [v for v in harness.verdicts.values() if v.verdict != "unsure"]
        wake.messages = dict(harness.messages)
        return wake

    def messages(self, trigger: Trigger, scene: Scene, judge: list[str]) -> list[Message]:
        """The conversation that starts a wake."""
        state = scene.state
        minutes_left = max(0, int((state.ends_at - scene.now + 59) // 60))
        session = {"task": redact(state.task.task, 200), "minutes_left": minutes_left}
        why = {"kind": trigger.kind, "app_id": trigger.app_id}
        blocks = [
            f"<session>\n{data(session)}\n</session>",
            f"<trigger>\n{data(why)}\n</trigger>",
            to_prompt(scene.table),
        ]
        tab = scene.tab
        if tab is not None and tab.domain:
            shown = {
                "key": scene.site,
                "domain": tab.domain,
                "path": tab.path,
                "title": redact(tab.title),
            }
            blocks.append(f"<tab>\n{data(shown)}\n</tab>")
        blocks.append(f"<judge>\n{data(judge)}\n</judge>")
        return [Message.system(system_prompt()), Message.user(scene.to_model("\n\n".join(blocks)))]

    async def _wake(
        self, trigger: Trigger, scene: Scene, judge: list[str]
    ) -> tuple[Harness, Trace, bool]:
        assert self.llm is not None
        harness = Harness(scene, max_calls=self.config.max_tool_calls)
        conversation = self.messages(trigger, scene, judge)
        started = self._clock()
        error: str | None = None
        timed_out = False
        runner = self.llm.agent_runner()
        try:
            async with asyncio.timeout(self.config.wake_timeout_s):
                if runner is not None:  # an outside agent runs the loop (Claude Code)
                    error = await self._run_agent(runner, harness, conversation, judge)
                else:
                    error = await self._chat_loop(harness, conversation, judge)
        except TimeoutError:
            error = f"no verdict within {self.config.wake_timeout_s:g} s"
            timed_out = True
        except Exception as e:  # any failure: fail open
            error = f"{type(e).__name__}: {e}"
        if error is not None:
            log.warning("agent wake on %s stopped: %s", trigger.kind, error)
        trace = Trace(
            ts=scene.now,
            trigger=trigger,
            prompt_version=PROMPT_VERSION,
            tool_calls=[
                ToolCallRecord(name=call.name, args=_json_args(call.arguments), result=content)
                for call, content, _ in harness.calls
            ],
            action=None if error else harness.action(),
            latency_s=round(self._clock() - started, 3),
            error=error,
        )
        return harness, trace, timed_out

    async def _chat_loop(
        self, harness: Harness, conversation: list[Message], judge: list[str]
    ) -> str | None:
        """Ask the model turn by turn, running its tool calls; why it stopped early, or None."""
        assert self.llm is not None
        while True:
            answer = await self.llm.chat(
                conversation, TOOLS, prompt_version=PROMPT_VERSION, kind="judge"
            )
            conversation.append(answer.message)
            if not answer.tool_calls:
                return None
            for call in answer.tool_calls:
                content, is_error = harness.run(call)
                conversation.append(Message.tool_result(call, content, is_error=is_error))
            if all(k in harness.verdicts for k in judge):
                return None  # every key judged: no need for another turn
            if harness.exhausted:
                if any(k not in harness.verdicts for k in judge):
                    return f"used all {harness.max_calls} tool calls"
                return None

    async def _run_agent(
        self, runner: AgentRunner, harness: Harness, conversation: list[Message], judge: list[str]
    ) -> str | None:
        """Give the wake to an agent that runs the tool loop itself; each call still goes
        through the harness. Why the wake stopped early, or None."""
        request = ChatRequest(prompt_version=PROMPT_VERSION, messages=conversation, tools=TOOLS)
        check_private(request)
        leaked: list[str] = []

        def tool(name: str, arguments: dict[str, object]) -> tuple[str, bool]:
            call = ToolCall(id=f"call-{len(harness.calls) + 1}", name=name, arguments=arguments)
            content, is_error = harness.run(call)
            if scrub(content) != content:
                # What the chat loop's check_private would have refused to send.
                leaked.append(name)
                return "refused: Warden stopped this check", True
            return content, is_error

        def done() -> bool:
            # Stop the agent as soon as it has nothing left to add: every key judged, and
            # each one judged off worded too (its nudge usually comes a call after the verdict).
            if leaked or harness.exhausted:
                return True
            if any(k not in harness.verdicts for k in judge):
                return False
            offs = [k for k in judge if harness.verdicts[k].verdict == "off"]
            return all(k in harness.messages for k in offs)

        await runner.run_agent(request, tool, done)
        if leaked:
            return f"a {leaked[0]} result held private detail; not sent"
        if harness.exhausted and any(k not in harness.verdicts for k in judge):
            return f"used all {harness.max_calls} tool calls"
        return None


def _game_like(app: App) -> bool:
    """Likely a game, or confirmed as one (a Steam app id, or gamescope)."""
    confirmed = any(m.startswith("steam_app_id=") or m == "gamescope" for m in app.game_markers)
    return app.is_game_likely or confirmed


def _named(name: str, names: list[str]) -> bool:
    """``name`` is one of ``names``; a process name the kernel cut to 15 characters
    (``omarchy-hyprlan``) matches the start of a longer one."""
    name = name.casefold()
    for entry in names:
        entry = entry.casefold()
        if name == entry or (len(name) == _COMM_LEN and entry.startswith(name)):
            return True
    return False


def _json_args(arguments: dict[str, object]) -> dict[str, object]:
    """Tool arguments as the trace keeps them: strings redacted."""
    return {k: redact(v, 200) if isinstance(v, str) else v for k, v in arguments.items()}
