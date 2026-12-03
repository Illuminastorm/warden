"""A second backend for when the first can't answer: ``[llm] fallback`` (Ollama by default).

``FallbackBackend(primary, fallback)`` asks ``primary`` first. When it gets no answer at all
(Claude Code out of usage, not logged in or not installed, a timeout, a server that can't be
reached), it asks ``fallback`` the same thing. When ``primary`` answered and the answer was
unusable (``LLMOutputError``), it doesn't: that is the model's verdict, not an outage.

A judge wake the primary runs itself (Claude Code over MCP) goes, on failure, to the
fallback's own turn-by-turn loop (``ChatLoopRunner``), through the same tool handler, so the
harness still answers, refuses and counts every call, those of the failed run included.
"""

import time
from collections.abc import Callable

from warden.llm.base import (
    AgentRun,
    AgentRunner,
    Backend,
    CallKind,
    ChatRequest,
    LLMError,
    LLMOutputError,
    Message,
    Response,
    ToolHandler,
    log,
)


class FallbackBackend(Backend):
    name = "fallback"

    def __init__(self, primary: Backend, fallback: Backend) -> None:
        self.primary = primary
        self.fallback = fallback
        self.model = primary.model

    async def complete(self, request: ChatRequest, *, kind: CallKind) -> Response:
        try:
            return await self.primary.complete(request, kind=kind)
        except LLMOutputError:
            raise
        except LLMError as error:
            _falling_back(self.primary, self.fallback, error)
            return await self.fallback.complete(request, kind=kind)

    def agent_runner(self) -> AgentRunner | None:
        runner = self.primary.agent_runner()
        # Without a runner the agent's own loop calls complete(), which falls back per call.
        return None if runner is None else _FallbackRunner(self, runner)

    async def release(self) -> None:
        for backend in (self.primary, self.fallback):
            try:
                await backend.release()
            except Exception as e:  # one backend's trouble mustn't keep the other running
                log.warning("llm release failed: backend=%s error=%r", backend.name, e)

    async def aclose(self) -> None:
        try:
            await self.primary.aclose()
        finally:
            await self.fallback.aclose()


class _FallbackRunner:
    def __init__(self, backend: FallbackBackend, runner: AgentRunner) -> None:
        self.backend = backend
        self.runner = runner

    async def run_agent(
        self, request: ChatRequest, tool: ToolHandler, done: Callable[[], bool]
    ) -> AgentRun:
        try:
            return await self.runner.run_agent(request, tool, done)
        except LLMOutputError:
            raise
        except LLMError as error:
            _falling_back(self.backend.primary, self.backend.fallback, error)
            return await ChatLoopRunner(self.backend.fallback).run_agent(request, tool, done)


class ChatLoopRunner:
    """Runs a tool loop on a backend that answers one turn at a time (Ollama, the APIs):
    ask, run each tool call through ``tool``, give back the results, until the model stops
    calling tools or ``done()``."""

    def __init__(self, backend: Backend) -> None:
        self.backend = backend

    async def run_agent(
        self, request: ChatRequest, tool: ToolHandler, done: Callable[[], bool]
    ) -> AgentRun:
        messages = list(request.messages)
        started = time.monotonic()
        model = self.backend.model
        tokens_in = tokens_out = 0
        while True:
            answer = await self.backend.chat(
                messages, request.tools, prompt_version=request.prompt_version, kind="judge"
            )
            model = answer.model or model
            tokens_in += answer.input_tokens or 0
            tokens_out += answer.output_tokens or 0
            messages.append(answer.message)
            if not answer.tool_calls:
                break
            for call in answer.tool_calls:
                text, is_error = tool(call.name, call.arguments)
                messages.append(Message.tool_result(call, text, is_error=is_error))
            if done():
                break
        return AgentRun(
            model=model,
            latency_s=round(time.monotonic() - started, 3),
            input_tokens=tokens_in or None,
            output_tokens=tokens_out or None,
        )


def _falling_back(primary: Backend, fallback: Backend, error: LLMError) -> None:
    log.warning(
        "llm fallback: %s %s gave no answer (%s); asking %s %s",
        primary.name,
        primary.model,
        error,
        fallback.name,
        fallback.model,
    )
