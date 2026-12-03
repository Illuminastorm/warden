"""Backend interface: ``chat(messages, tools, schema) -> Response`` (Chunk 11).

Every backend (a local Ollama model, Claude through the Anthropic API, replayed cassettes)
takes the same provider-neutral request and gives back the same ``Response``, so the agent,
the profile compiler and the evals never know which model answered::

    async with make_backend(load_config().llm) as llm:
        answer = await llm.chat(messages, tools, schema, prompt_version="judge-v3", kind="judge")
        for call in answer.tool_calls:
            ...

What every call gets, whatever the backend:

- A deadline per attempt: ``judge_timeout_s`` (10 s) for ``kind="judge"``, ``chat_timeout_s``
  (15 s) for ``kind="chat"``.
- One retry after a timeout, a network error or an overloaded server (HTTP 408/409/429/5xx).
  A request the server rejected, or an answer that can't be used, isn't retried.
- Then an ``LLMError`` reaches the caller, who fails open (AGENTS.md rule 7). An answer that
  can't be acted on (a refusal, a tool call cut off by ``max_tokens``, schema output that
  isn't JSON) is an ``LLMOutputError``.
- Before anything is sent, every user and tool turn is checked for a URL query, an e-mail
  address or a secret (``check_private``); one that has any raises ``LLMPrivacyError``.
- One log line on the ``warden.llm`` logger with the call's ``prompt_version``.
"""

import asyncio
import hashlib
import json
import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, Literal, Protocol, Self, runtime_checkable

import httpx
from pydantic import ConfigDict, Field, model_validator

from warden.models import WardenModel
from warden.redact import scrub

log = logging.getLogger("warden.llm")

CallKind = Literal["judge", "chat"]
StopReason = Literal["end", "tool_use", "max_tokens", "refusal", "other"]


class LLMError(Exception):
    """A model call failed. Callers catch this and fail open: no action against the user."""

    retryable: ClassVar[bool] = False


class LLMTimeout(LLMError):
    """No answer within the deadline for the call's kind."""

    retryable = True


class LLMUnavailable(LLMError):
    """The backend couldn't be reached, or said it is busy (HTTP 408/409/429/5xx)."""

    retryable = True


class LLMOutputError(LLMError):
    """The model answered, but the answer can't be acted on."""


class LLMPrivacyError(LLMError):
    """A request would have sent private detail (a URL query or fragment, an e-mail address,
    a secret) to a model, so it was not sent (AGENTS.md rule 6). A bug in whoever built the
    prompt: everything from the desktop must pass through ``warden.redact`` first."""


def check_private(request: "ChatRequest") -> None:
    """Raise ``LLMPrivacyError`` if a user or tool turn of ``request`` holds anything
    ``warden.redact.scrub`` would remove. The system prompt is Warden's own text and
    assistant turns are the model's, so only the turns that carry desktop data are checked.
    The error names the turn, never its text."""
    for i, message in enumerate(request.messages):
        if message.role in ("user", "tool") and scrub(message.content) != message.content:
            raise LLMPrivacyError(
                f"message {i} ({message.role}) holds a URL query, an e-mail address or a "
                f"secret; not sent (prompt_version={request.prompt_version})"
            )


class _Value(WardenModel):
    # Requests and answers are values: frozen, so nothing changes a recorded call under a caller.
    model_config = ConfigDict(frozen=True)


class ToolCall(_Value):
    """The model asking to run one tool. Answer it with ``Message.tool_result(call, ...)``."""

    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class Tool(_Value):
    """A tool the model may call; ``parameters`` is the JSON Schema of its arguments."""

    name: str
    description: str
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})


class Message(_Value):
    """One turn of a conversation. Untrusted text (window titles, process names) goes inside
    delimiters in ``content``, never into the system prompt (AGENTS.md rule 5)."""

    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)  # assistant: the tools it asked for
    tool_call_id: str | None = None  # tool: the call this result answers
    is_error: bool = False  # tool: the call failed
    # assistant: the turn as a backend returned it, keyed by backend name. That backend sends
    # it back unchanged (the Anthropic API needs its thinking blocks back); any other backend
    # rebuilds the turn from content and tool_calls.
    native: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _fields_fit_the_role(self) -> Self:
        if self.role == "tool" and self.tool_call_id is None:
            raise ValueError("a tool result needs the tool_call_id of the call it answers")
        if self.role != "tool" and (self.tool_call_id is not None or self.is_error):
            raise ValueError("only a tool result has tool_call_id or is_error")
        if self.role != "assistant" and (self.tool_calls or self.native):
            raise ValueError("only an assistant turn has tool_calls or native")
        return self

    @classmethod
    def system(cls, text: str) -> Self:
        return cls(role="system", content=text)

    @classmethod
    def user(cls, text: str) -> Self:
        return cls(role="user", content=text)

    @classmethod
    def tool_result(cls, call: ToolCall, content: str, *, is_error: bool = False) -> Self:
        return cls(role="tool", content=content, tool_call_id=call.id, is_error=is_error)


class ChatRequest(_Value):
    """Everything the model sees, and the version of the prompt that built it."""

    prompt_version: str = Field(min_length=1)
    messages: list[Message] = Field(min_length=1)
    tools: list[Tool] = Field(default_factory=list)
    output_schema: dict[str, Any] | None = None  # JSON Schema the final answer must follow

    @model_validator(mode="after")
    def _each_call_gets_one_result(self) -> Self:
        # The Anthropic API wants every tool call of a turn answered right after that turn.
        # Holding every backend to it means a conversation that passes against replay
        # passes against the real API too.
        waiting: list[str] = []  # calls of the latest assistant turn still without a result
        for message in self.messages:
            if message.role == "tool":
                if message.tool_call_id not in waiting:
                    raise ValueError(
                        f"tool result {message.tool_call_id!r} answers no tool call "
                        "still waiting from the turn before it"
                    )
                waiting.remove(message.tool_call_id)
                continue
            if waiting:
                raise ValueError(f"tool calls {waiting} need results before the next message")
            waiting = [call.id for call in message.tool_calls]
        if waiting:
            raise ValueError(f"tool calls {waiting} need results before the model is asked again")
        return self

    def key(self) -> str:
        """The replay key: sha256 of the request as canonical JSON, keys sorted and fields
        at their default left out. Dict order can't change a key, and neither can a field
        added later with a default."""
        canonical = json.dumps(
            self.model_dump(mode="json", exclude_defaults=True),
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode()).hexdigest()


class Response(_Value):
    """The model's answer. Append ``message`` to the conversation to carry on."""

    message: Message
    stop_reason: StopReason = "end"
    model: str = ""  # the model that answered
    data: Any = None  # the parsed JSON answer, when the request had an output_schema
    input_tokens: int | None = None
    output_tokens: int | None = None
    latency_s: float | None = None  # wall-clock, retries included; replay gives the recorded one

    @model_validator(mode="after")
    def _from_the_assistant(self) -> Self:
        if self.message.role != "assistant":
            raise ValueError("an answer's message comes from the assistant")
        return self

    @property
    def text(self) -> str:
        return self.message.content

    @property
    def tool_calls(self) -> list[ToolCall]:
        return self.message.tool_calls


type ToolHandler = Callable[[str, dict[str, Any]], tuple[str, bool]]
"""Runs one tool call by name with its arguments: (what the model reads, whether it failed)."""


@dataclass(frozen=True)
class AgentRun:
    """How a whole tool-using run went, when an outside agent ran the loop."""

    model: str
    latency_s: float
    input_tokens: int | None = None
    output_tokens: int | None = None
    stopped_early: bool = False  # ended as soon as ``done()`` said so, without a last turn


@runtime_checkable
class AgentRunner(Protocol):
    """A backend that runs the tool loop itself (an agent such as Claude Code calling
    Warden's tools over MCP) instead of handing each tool call back to Warden's loop. Every
    tool call still goes through ``tool``, so the harness answers, refuses and counts it.

    ``run_agent`` returns when the agent stops, or as soon as ``done()`` is true after a
    call. It raises ``LLMError`` when there's no usable run; the caller fails open."""

    async def run_agent(
        self, request: "ChatRequest", tool: ToolHandler, done: Callable[[], bool]
    ) -> AgentRun: ...


class Backend(ABC):
    """One interface for every model backend (BUILD_PLAN Chunk 11)."""

    name: ClassVar[str]  # "ollama", "cloud", "replay", ...
    model: str  # the model asked for; Response.model says which one answered

    def agent_runner(self) -> AgentRunner | None:
        """The runner that drives a whole tool loop itself, if this backend has one; the
        agent then gives it the wake instead of calling ``chat`` turn by turn."""
        return None

    async def chat(
        self,
        messages: Sequence[Message],
        tools: Sequence[Tool] = (),
        schema: Mapping[str, Any] | None = None,
        *,
        prompt_version: str,
        kind: CallKind,
    ) -> Response:
        """Ask the model. ``kind`` picks the deadline: "judge" (10 s) or "chat" (15 s).
        Raises ``LLMError`` when there's no usable answer; the caller fails open."""
        request = ChatRequest(
            prompt_version=prompt_version,
            messages=list(messages),
            tools=list(tools),
            output_schema=None if schema is None else dict(schema),
        )
        check_private(request)
        return await self.complete(request, kind=kind)

    @abstractmethod
    async def complete(self, request: ChatRequest, *, kind: CallKind) -> Response:
        """Send a request ``chat`` has built."""

    async def release(self) -> None:
        """Stop everything this backend has running for Warden, and let go of what it holds
        for it (a model loaded on the GPU, files of its own). The daemon calls it when a
        session ends and when Warden stops, so nothing goes on working on, or sending, the
        user's data. A call it stops fails like any other (the caller fails open), and the
        backend still works afterwards."""
        return None

    async def aclose(self) -> None:
        """Let go of connections; a backend without any has nothing to do."""
        return None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()


class BaseBackend(Backend):
    """A backend that answers requests itself: it implements ``_send``, one attempt, and
    this class adds what every call gets (deadline, retry, output checks, log line)."""

    def __init__(
        self,
        *,
        judge_timeout_s: float = 10.0,
        chat_timeout_s: float = 15.0,
        retries: int = 1,
        retry_delay_s: float = 0.25,
    ) -> None:
        self.timeouts: dict[CallKind, float] = {"judge": judge_timeout_s, "chat": chat_timeout_s}
        self.retries = retries
        self.retry_delay_s = retry_delay_s

    @abstractmethod
    async def _send(self, request: ChatRequest, timeout: float) -> Response:
        """One attempt. Raise ``LLMError`` when it fails (``retryable`` if trying again may help)."""

    async def complete(self, request: ChatRequest, *, kind: CallKind) -> Response:
        timeout = self.timeouts[kind]
        call = (
            f"backend={self.name} model={self.model} kind={kind} "
            f"prompt_version={request.prompt_version} key={request.key()[:12]}"
        )
        started = time.monotonic()
        attempt = 1
        while True:
            try:
                response = _usable(request, await self._attempt(request, timeout))
                break
            except LLMError as error:
                if not error.retryable or attempt > self.retries:
                    log.warning("llm call failed: %s attempts=%d error=%s", call, attempt, error)
                    raise
                log.info("llm call retrying: %s attempt=%d error=%s", call, attempt, error)
            attempt += 1
            await asyncio.sleep(self.retry_delay_s)
        latency = time.monotonic() - started
        log.info(
            "llm call ok: %s attempts=%d latency=%.2fs stop=%s tool_calls=%d",
            call,
            attempt,
            latency,
            response.stop_reason,
            len(response.tool_calls),
        )
        if response.latency_s is None:
            response = response.model_copy(update={"latency_s": round(latency, 3)})
        return response

    async def _attempt(self, request: ChatRequest, timeout: float) -> Response:
        # A hard deadline on the whole attempt: httpx's own timeouts only bound each read.
        try:
            async with asyncio.timeout(timeout):
                return await self._send(request, timeout)
        except TimeoutError as e:
            raise LLMTimeout(f"{self.name}: no answer within {timeout:g} s") from e


def _usable(request: ChatRequest, response: Response) -> Response:
    """Check an answer can be acted on, and parse the JSON its schema asked for."""
    if response.stop_reason == "refusal":
        raise LLMOutputError(f"{response.model or 'the model'} declined to answer")
    if response.tool_calls:
        if response.stop_reason == "max_tokens":
            raise LLMOutputError("max_tokens cut the answer off inside a tool call")
        return response
    if request.output_schema is None:
        return response
    if response.stop_reason == "max_tokens":
        raise LLMOutputError("max_tokens cut the JSON answer off")
    try:
        data = json.loads(response.text)
    except ValueError as e:
        raise LLMOutputError(f"the answer isn't the JSON its schema asked for: {e}") from e
    return response.model_copy(update={"data": data})


_RETRY_STATUSES = frozenset({408, 409, 429})


class HttpBackend(BaseBackend):
    """A backend behind an HTTP API: httpx failures become ``LLMError``s, with timeouts,
    unreachable servers and busy ones (408/409/429/5xx) marked retryable."""

    def __init__(
        self,
        *,
        url: str,
        transport: httpx.AsyncBaseTransport | None = None,
        **settings: Any,
    ) -> None:
        super().__init__(**settings)
        self.url = url.rstrip("/")
        self._transport = transport  # tests hand in an httpx.MockTransport
        self._client: httpx.AsyncClient | None = None
        self._client_loop: asyncio.AbstractEventLoop | None = None

    def _http(self) -> httpx.AsyncClient:
        # Pooled connections belong to the event loop that opened them. The daemon keeps one
        # loop; a CLI that calls asyncio.run() per question gets a fresh client each time.
        loop = asyncio.get_running_loop()
        if self._client is None or self._client_loop is not loop:
            self._client = httpx.AsyncClient(base_url=self.url, transport=self._transport)
            self._client_loop = loop
        return self._client

    async def aclose(self) -> None:
        client, self._client = self._client, None
        if client is not None and self._client_loop is asyncio.get_running_loop():
            await client.aclose()

    async def _post(
        self,
        path: str,
        body: dict[str, Any],
        timeout: float,
        headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        try:
            response = await self._http().post(path, json=body, headers=headers, timeout=timeout)
        except httpx.TimeoutException as e:
            raise LLMTimeout(f"{self.name}: no answer within {timeout:g} s ({e!r})") from e
        except httpx.TransportError as e:
            raise LLMUnavailable(f"{self.name}: can't reach {self.url}: {e!r}") from e
        status = response.status_code
        if status in _RETRY_STATUSES or status >= 500:
            raise LLMUnavailable(f"{self.name}: HTTP {status}: {self._error_detail(response)}")
        if response.is_error:
            raise LLMError(f"{self.name}: HTTP {status}: {self._error_detail(response)}")
        try:
            data = response.json()
        except ValueError as e:
            raise LLMError(f"{self.name}: the answer isn't JSON") from e
        if not isinstance(data, dict):
            raise LLMError(f"{self.name}: the answer isn't a JSON object")
        return data

    def _error_detail(self, response: httpx.Response) -> str:
        return response.text[:300]
