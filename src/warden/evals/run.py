"""Put eval cases to the agent, one wake each, and keep what happened (Chunk 16).

``judge_all(cases, llm, config)`` runs each case through a fresh ``Agent``, exactly as the
daemon would on that trigger: the cheap path first (rules, then the task profile), then one
model wake for whatever is left. With ``llm=None`` it is the rules-only baseline: the same
agent with no model, so whatever the cheap path can't settle stays unsure.

The model sits behind a ``Meter``, which keeps every request and answer. The eval reads
what the model was sent from it (the adversarial checks) and how long each answer took:
the latency an answer carries is the one recorded in its cassette, so replayed latencies
are the real model's, not the replay's.
"""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Literal

from warden.agent.loop import Agent, Wake
from warden.agent.tools import Scene
from warden.config import AgentConfig
from warden.evals.cases import JudgeCase
from warden.llm import (
    AgentRun,
    AgentRunner,
    Backend,
    CallKind,
    ChatRequest,
    Message,
    Response,
    ToolCall,
    ToolHandler,
)
from warden.models import Trigger

type Decision = Literal["on", "off", "unsure"]


class Meter(Backend):
    """A backend that passes every call to ``inner`` and keeps the request and answer."""

    name = "meter"

    def __init__(self, inner: Backend) -> None:
        self.inner = inner
        self.model = inner.model
        self.calls: list[tuple[ChatRequest, Response]] = []

    async def complete(self, request: ChatRequest, *, kind: CallKind) -> Response:
        response = await self.inner.complete(request, kind=kind)
        self.calls.append((request, response))
        return response

    def agent_runner(self) -> AgentRunner | None:
        inner = self.inner.agent_runner()
        return None if inner is None else _MeteredRunner(self, inner)

    async def release(self) -> None:
        await self.inner.release()

    async def aclose(self) -> None:
        await self.inner.aclose()


class _MeteredRunner:
    """An outside agent's run, kept as one call: the request holds every tool result it was
    sent, as if Warden's own loop had sent them, so the checks on requests still apply."""

    def __init__(self, meter: Meter, inner: AgentRunner) -> None:
        self.meter = meter
        self.inner = inner

    async def run_agent(
        self, request: ChatRequest, tool: ToolHandler, done: Callable[[], bool]
    ) -> AgentRun:
        sent: list[Message] = list(request.messages)

        def kept(name: str, arguments: dict[str, object]) -> tuple[str, bool]:
            text, is_error = tool(name, arguments)
            call = ToolCall(id=f"call-{len(sent)}", name=name, arguments=arguments)
            sent.append(Message(role="assistant", tool_calls=[call]))
            sent.append(Message.tool_result(call, text, is_error=is_error))
            return text, is_error

        run: AgentRun | None = None
        try:
            run = await self.inner.run_agent(request, kept, done)
            return run
        finally:
            answer = Response(
                message=Message(role="assistant"),
                model=run.model if run is not None else self.meter.model,
                latency_s=run.latency_s if run is not None else None,
                input_tokens=run.input_tokens if run is not None else None,
                output_tokens=run.output_tokens if run is not None else None,
            )
            self.meter.calls.append((request.model_copy(update={"messages": sent}), answer))


@dataclass(frozen=True)
class WakeStats:
    """One model wake, as the eval measures it."""

    tool_calls: int
    model_calls: int
    latency_s: float | None  # the model's time over the wake's calls; None: no answer had one
    error: str | None  # why the wake stopped early; None when it finished
    models: tuple[str, ...]  # who answered


@dataclass
class Outcome:
    """What one case came to."""

    case: JudgeCase
    trigger: Trigger
    scene: Scene
    wake: Wake
    verdict: Decision  # for the case's key; "unsure" when nothing settled it
    source: str | None  # who settled it: rule, profile or agent; None when unsure
    stats: WakeStats | None  # set when the model was woken
    requests: list[ChatRequest] = field(default_factory=list)  # what the model was sent

    @property
    def label(self) -> str | None:
        return self.case.label


async def judge_case(case: JudgeCase, llm: Meter | None, config: AgentConfig) -> Outcome:
    """Run one case through a fresh agent."""
    trigger, scene = case.scene()
    agent = Agent(llm, config, clock=lambda: scene.now)
    first = len(llm.calls) if llm is not None else 0
    wake = await agent.handle(trigger, scene)
    calls = llm.calls[first:] if llm is not None else []
    mine = [v for v in wake.verdicts if v.app_id == case.key]
    verdict: Decision = mine[-1].verdict if mine else "unsure"
    source = mine[-1].source if mine else None
    return Outcome(
        case=case,
        trigger=trigger,
        scene=scene,
        wake=wake,
        verdict=verdict,
        source=source,
        stats=wake_stats(wake, calls),
        requests=[request for request, _ in calls],
    )


async def judge_all(
    cases: Iterable[JudgeCase], llm: Meter | None, config: AgentConfig
) -> list[Outcome]:
    """Run the cases one after another (a model answers one wake at a time anyway)."""
    return [await judge_case(case, llm, config) for case in cases]


def wake_stats(wake: Wake, calls: Sequence[tuple[ChatRequest, Response]]) -> WakeStats | None:
    """The numbers for ``wake``, None if it didn't wake the model."""
    trace = wake.trace
    if trace is None:
        return None
    latencies = [r.latency_s for _, r in calls if r.latency_s is not None]
    return WakeStats(
        tool_calls=len(trace.tool_calls),
        model_calls=len(calls),
        latency_s=round(sum(latencies), 3) if latencies else None,
        error=trace.error,
        models=tuple(sorted({r.model for _, r in calls if r.model})),
    )
