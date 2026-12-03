"""The fallback (``[llm] fallback``, qwen3:8b behind Claude Code): when it is asked, when it
isn't, a judge wake handed over to it with the harness still answering every call, and
``release()`` reaching both backends."""

from collections.abc import Callable
from pathlib import Path

import pytest

from warden.agent.loop import Agent
from warden.agent.tools import Scene
from warden.apptable import build
from warden.llm import (
    AgentRun,
    ChatRequest,
    FallbackBackend,
    LLMError,
    LLMOutputError,
    LLMUnavailable,
    Message,
    Response,
    ScriptedBackend,
    ToolCall,
    ToolHandler,
)
from warden.models import SessionState, TaskProfile, Trigger
from warden.sensors.procs import load_fixture

FIXTURES = Path(__file__).parent / "fixtures"
T0 = 1_796_212_200.0
GAME = "app-steam-app322170-42266.scope"
ASK = [Message.system("Answer."), Message.user("hi")]


def said(text: str, model: str = "scripted") -> Response:
    return Response(message=Message(role="assistant", content=text), model=model)


class Released(ScriptedBackend):
    """A scripted backend that counts release() and may fail it."""

    def __init__(
        self, answers, *, fail_release: bool = False, runner_error: LLMError | None = None
    ):
        super().__init__(answers, retries=0)
        self.released = 0
        self.fail_release = fail_release
        self.runner_error = runner_error

    def agent_runner(self):
        return None if self.runner_error is None else self

    async def run_agent(
        self, request: ChatRequest, tool: ToolHandler, done: Callable[[], bool]
    ) -> AgentRun:
        assert self.runner_error is not None
        raise self.runner_error

    async def release(self) -> None:
        self.released += 1
        if self.fail_release:
            raise RuntimeError("stuck")


async def test_no_answer_from_the_primary_asks_the_fallback() -> None:
    for error in (LLMUnavailable("down"), LLMError("claude-code: Claude AI usage limit reached")):
        primary, qwen = Released([error]), Released([said("from qwen", "qwen3:8b")])
        llm = FallbackBackend(primary, qwen)
        answer = await llm.chat(ASK, prompt_version="t", kind="chat")
        assert (answer.text, answer.model) == ("from qwen", "qwen3:8b")
        assert len(primary.requests) == len(qwen.requests) == 1


async def test_an_unusable_answer_is_not_an_outage() -> None:
    primary = Released([LLMOutputError("declined")])
    qwen = Released([said("never")])
    with pytest.raises(LLMOutputError):
        await FallbackBackend(primary, qwen).chat(ASK, prompt_version="t", kind="chat")
    assert qwen.requests == []


async def test_when_both_fail_the_caller_fails_open() -> None:
    llm = FallbackBackend(Released([LLMError("no login")]), Released([LLMUnavailable("off")]))
    with pytest.raises(LLMUnavailable):
        await llm.chat(ASK, prompt_version="t", kind="chat")


def game_scene() -> Scene:
    table = build(load_fixture(FIXTURES / "game.json"), None, None, T0)
    task = TaskProfile(
        task="physics worksheet",
        minutes=45,
        allowed_apps=[],
        allowed_domains=[],
        keywords=[],
        forbidden=[],
    )
    state = SessionState(session_id="s1", task=task, started_at=T0 - 60, ends_at=T0 + 44 * 60)
    return Scene(table=table, state=state, now=T0)


async def test_a_wake_claude_code_cant_run_goes_to_qwen_through_the_same_harness() -> None:
    claude = Released([], runner_error=LLMError("claude-code: not logged in"))
    call = ToolCall(
        id="q1",
        name="remember_verdict",
        arguments={"app_id": GAME, "verdict": "off", "reason": "a Steam game"},
    )
    word = ToolCall(id="q2", name="notify", arguments={"app_id": GAME, "message": "Physics first?"})
    qwen = Released(
        [
            Response(message=Message(role="assistant", tool_calls=[call]), model="qwen3:8b"),
            Response(message=Message(role="assistant", tool_calls=[word]), model="qwen3:8b"),
        ]
    )
    wake = await Agent(FallbackBackend(claude, qwen)).handle(
        Trigger(kind="new_app", app_id=GAME, ts=T0), game_scene()
    )
    [off] = wake.verdicts
    assert (off.app_id, off.verdict, off.source) == (GAME, "off", "agent")
    assert wake.messages == {GAME: "Physics first?"}
    assert wake.trace is not None and wake.trace.error is None
    assert [c.name for c in wake.trace.tool_calls] == ["remember_verdict", "notify"]
    # qwen got Warden's own prompt and tools, then the harness's answer to its call
    first, second = qwen.requests
    assert [t.name for t in first.tools][:2] == ["list_apps", "inspect_app"]
    assert second.messages[-1].role == "tool" and "recorded: off" in second.messages[-1].content


async def test_release_reaches_both_even_when_one_fails() -> None:
    claude, qwen = Released([], fail_release=True), Released([])
    await FallbackBackend(claude, qwen).release()
    assert (claude.released, qwen.released) == (1, 1)
