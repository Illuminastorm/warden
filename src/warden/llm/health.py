"""Is the model answering? What ``warden status``, the bar and ``warden doctor`` show of it.

The daemon learns it from the calls Warden makes anyway (judge wakes, override answers):
nothing here ever calls a model. ``watch(backend, health)`` wraps a backend so that each call
reports how it went to one ``ModelHealth``; the call itself, its answer and its error are
untouched, so the caller still fails open exactly as before (AGENTS.md rule 7).

The state:

- ``unknown``: no call yet (the daemon calls ``reset()`` when a session starts);
- ``ok``: the main backend answered. An unusable answer (``LLMOutputError``) counts: the
  model answered, it just made no sense;
- ``fallback``: the main backend gave no answer and the fallback (``[llm] fallback``) did;
- ``unavailable``: nothing answered: ``LLMUnavailable``, ``LLMTimeout``, a Claude Code error,
  or the caller's own deadline (``timed_out()``: a judge wake or an override turn that ran
  out of time before any answer).

One answer from the main backend brings it back to ``ok``. A privacy refusal
(``LLMPrivacyError``) sent nothing, and a run Warden stopped itself (the session ended)
says nothing about the model, so neither changes the state.

``reason`` says why the main backend gave no answer in a few fixed words (``classify``):
"Claude Code is out of usage", "Claude Code is not logged in". Never the error's own text,
which may quote what was sent (a title, the task).
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal

from warden.llm.base import (
    AgentRun,
    AgentRunner,
    Backend,
    CallKind,
    ChatRequest,
    LLMError,
    LLMOutputError,
    LLMPrivacyError,
    LLMTimeout,
    LLMUnavailable,
    Message,
    Response,
    Tool,
    ToolHandler,
)
from warden.llm.fallback import FallbackBackend
from warden.llm.replay import RecordingBackend

type State = Literal["unknown", "ok", "fallback", "unavailable"]
type Cause = Literal["usage", "login", "missing", "timeout", "unreachable", "error"]
type Role = Literal["main", "fallback"]

LABELS = {
    "claude-code": "Claude Code",
    "ollama": "Ollama",
    "cloud": "the Anthropic API",
    "google": "the Gemini API",
    "replay": "the replay backend",
}

# What each backend's errors say, matched case-insensitively. Claude Code reports a spent
# subscription as "Claude AI usage limit reached|<epoch>", "5-hour limit reached ∙ resets
# 3pm" or "You've hit your limit · resets 3pm", and a missing login on stderr as "Invalid
# API key · Please run /login" (or an expired OAuth token).
_LOGIN = re.compile(
    r"/login|not logged in|log ?in again|please log ?in|invalid (?:x-)?api key|oauth"
    r"|authenticat|unauthori[sz]ed|\b401\b|token (?:has )?expired|expired token",
    re.IGNORECASE,
)
_OUT_OF_USAGE = re.compile(
    r"usage limit|limit reached|hit your (?:usage )?limit|out of (?:extra )?usage|credit balance"
    r"|quota",
    re.IGNORECASE,
)
_RATE_LIMITED = re.compile(r"rate.?limit|too many requests|\b429\b", re.IGNORECASE)
_NOT_FOUND = re.compile(r"not found: install", re.IGNORECASE)  # claude_code.py's own words
_CANT_START = re.compile(r"can't start", re.IGNORECASE)
_TIMED_OUT = re.compile(r"timed? ?out|timeout", re.IGNORECASE)
_UNREACHABLE = re.compile(
    r"can't reach|unreachable|connection|network|overloaded|econn|enotfound|eai_again"
    r"|getaddrinfo|fetch failed|socket hang up|offline",
    re.IGNORECASE,
)
_STOPPED = re.compile(r"stopped by Warden")  # release(): the session ended or Warden stopped


def label(backend: str) -> str:
    """A backend's name as the user knows it: ``claude-code`` is "Claude Code"."""
    return LABELS.get(backend, backend)


def classify(error: BaseException, backend: str) -> tuple[Cause, str]:
    """Why ``backend`` gave no answer: a cause, and a short reason in fixed words."""
    text = str(error)
    who = label(backend)
    if isinstance(error, LLMTimeout):
        return "timeout", f"{who} timed out"
    if _LOGIN.search(text):
        return "login", f"{who} is not logged in"
    if _OUT_OF_USAGE.search(text):
        return "usage", f"{who} is out of usage"
    if _RATE_LIMITED.search(text):
        return "usage", f"{who} is rate-limited"
    if _NOT_FOUND.search(text):
        return "missing", f"{who} was not found"
    if _CANT_START.search(text):
        return "missing", f"{who} couldn't be started"
    if _TIMED_OUT.search(text):
        return "timeout", f"{who} timed out"
    if isinstance(error, LLMUnavailable) or _UNREACHABLE.search(text):
        return "unreachable", f"{who} can't be reached"
    return "error", f"{who} gave an error"


@dataclass(frozen=True)
class Failure:
    """One call that got no answer: when, from which backend, and why."""

    at: float
    backend: str
    cause: Cause
    reason: str


class ModelHealth:
    """Whether the model is answering, from the outcome of each call (see the module
    docstring). ``backend`` and ``fallback`` are the backends' names (None: none)."""

    def __init__(
        self, backend: str | None, fallback: str | None, *, clock: Callable[[], float]
    ) -> None:
        self.backend = backend
        self.fallback = fallback
        self._clock = clock
        self.state: State = "unknown"
        self.since: float | None = None  # when the state last changed
        self.cause: Cause | None = None
        self.reason: str | None = None  # why the main backend gives no answer
        self.last_failure: Failure | None = None
        self._down: Failure | None = None  # the main backend's failure, until it answers
        self._asking_fallback = False  # the main backend just failed: the fallback is asked

    def reset(self) -> None:
        """Back to ``unknown`` (a new session); the last failure is kept for doctor."""
        self.state, self.since, self.cause, self.reason = "unknown", None, None, None
        self._down, self._asking_fallback = None, False

    def answered(self, role: Role) -> None:
        """A backend answered (or called a tool, which is answering too)."""
        if role == "main":
            self._down, self._asking_fallback = None, False
            self._enter("ok", None)
        elif self._down is not None:  # only ever a stand-in for a main backend that failed
            self._asking_fallback = False
            self._enter("fallback", self._down)

    def failed(self, role: Role, error: BaseException) -> None:
        """A backend's call raised ``error``."""
        if isinstance(error, LLMPrivacyError) or _STOPPED.search(str(error)):
            return  # nothing was asked, or Warden stopped it: nothing learnt
        if isinstance(error, LLMOutputError):
            self.answered(role)  # the model answered; the answer was no use
            return
        cause, reason = classify(error, self._name(role))
        # FallbackBackend asks the fallback after any such error of the main backend's.
        self._no_answer(role, cause, reason, fallback_next=self.fallback is not None)

    def timed_out(self) -> None:
        """The caller's deadline passed before any answer (a judge wake, an override
        turn). The fallback is asked only after the main backend's error, so if one came
        just before, it was the fallback that was being waited for."""
        role: Role = "fallback" if self._asking_fallback else "main"
        who = label(self._name(role))
        self._no_answer(role, "timeout", f"{who} timed out", fallback_next=False)

    def status(self) -> dict[str, Any]:
        """What ``Daemon.status()`` reports as ``model``."""
        failure = self.last_failure
        return {
            "state": self.state,
            "since": self.since,
            "backend": self.backend,
            "fallback": self.fallback,
            "cause": self.cause,
            "reason": self.reason,
            "last_failure": None if failure is None else asdict(failure),
        }

    def _no_answer(self, role: Role, cause: Cause, reason: str, *, fallback_next: bool) -> None:
        failure = Failure(at=self._clock(), backend=self._name(role), cause=cause, reason=reason)
        self.last_failure = failure
        if role == "main":
            self._down = failure
            if fallback_next:
                self._asking_fallback = True  # its answer, or its failure, decides
                return
        self._asking_fallback = False
        self._enter("unavailable", self._down or failure)

    def _enter(self, state: State, failure: Failure | None) -> None:
        if state != self.state:
            self.state, self.since = state, self._clock()
        self.cause = None if failure is None else failure.cause
        self.reason = None if failure is None else failure.reason

    def _name(self, role: Role) -> str:
        name = self.backend if role == "main" else self.fallback
        return name or "the model"


def backend_names(backend: Backend | None) -> tuple[str | None, str | None]:
    """(the main backend's name, the fallback's or None) of what ``make_backend`` built."""
    if backend is None:
        return None, None
    if isinstance(backend, RecordingBackend):
        return backend_names(backend.inner)
    if isinstance(backend, FallbackBackend):
        return backend.primary.name, backend.fallback.name
    return backend.name, None


def watch(backend: Backend, health: ModelHealth) -> Backend:
    """``backend``, reporting every call's outcome to ``health``. A ``FallbackBackend`` is
    rebuilt around watched members, so its fallback's answers count as the fallback's."""
    if isinstance(backend, RecordingBackend):
        return RecordingBackend(watch(backend.inner, health), backend.cassette_dir)
    if isinstance(backend, FallbackBackend):
        return FallbackBackend(
            _Watched(backend.primary, health, "main"),
            _Watched(backend.fallback, health, "fallback"),
        )
    return _Watched(backend, health, "main")


class _Watched(Backend):
    """One backend, every call of it reported; everything else goes straight through."""

    def __init__(self, inner: Backend, health: ModelHealth, role: Role) -> None:
        self.inner = inner
        self.health = health
        self.role: Role = role
        self.model = inner.model

    @property
    def name(self) -> str:  # type: ignore[override]  # the inner backend's, for the logs
        return self.inner.name

    def agent_runner(self) -> AgentRunner | None:
        runner = self.inner.agent_runner()
        return None if runner is None else _WatchedRunner(runner, self.health, self.role)

    async def chat(
        self,
        messages: Sequence[Message],
        tools: Sequence[Tool] = (),
        schema: Mapping[str, Any] | None = None,
        *,
        prompt_version: str,
        kind: CallKind,
    ) -> Response:
        try:
            answer = await self.inner.chat(
                messages, tools, schema, prompt_version=prompt_version, kind=kind
            )
        except LLMError as error:
            self.health.failed(self.role, error)
            raise
        self.health.answered(self.role)
        return answer

    async def complete(self, request: ChatRequest, *, kind: CallKind) -> Response:
        try:
            answer = await self.inner.complete(request, kind=kind)
        except LLMError as error:
            self.health.failed(self.role, error)
            raise
        self.health.answered(self.role)
        return answer

    async def release(self) -> None:
        await self.inner.release()

    async def aclose(self) -> None:
        await self.inner.aclose()


class _WatchedRunner:
    """A run the agent drives itself (Claude Code over MCP): each tool call it makes is an
    answer, and so is a run that ends well; an ``LLMError`` is a failure."""

    def __init__(self, runner: AgentRunner, health: ModelHealth, role: Role) -> None:
        self.runner = runner
        self.health = health
        self.role: Role = role

    async def run_agent(
        self, request: ChatRequest, tool: ToolHandler, done: Callable[[], bool]
    ) -> AgentRun:
        def heard(name: str, arguments: dict[str, Any]) -> tuple[str, bool]:
            self.health.answered(self.role)
            return tool(name, arguments)

        try:
            run = await self.runner.run_agent(request, heard, done)
        except LLMError as error:
            self.health.failed(self.role, error)
            raise
        self.health.answered(self.role)
        return run
