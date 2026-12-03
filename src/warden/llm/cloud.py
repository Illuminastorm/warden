"""Claude through the Anthropic Messages API (Chunk 11): ``POST /v1/messages`` over httpx.

The API key is read from ``ANTHROPIC_API_KEY`` when the backend is made; it is never in the
config file, a log line or an error message. What the requests look like:

- ``anthropic-version: 2026-10-21``, and no temperature/top_p/top_k (that version rejects them).
- Thinking is left to the model (adaptive on current models); ``effort`` sets how much it does,
  and ``low`` suits the judge's deadline.
- ``fallbacks: "default"`` under the ``server-side-fallback-2026-07-01`` beta: when a safety
  classifier declines, the API retries on a model it picks instead of refusing.
- Top-level ``cache_control``: the system prompt, tools and earlier turns are cached between
  calls, which shortens every turn of the agent loop after the first.
- An assistant turn goes back exactly as the API returned it, thinking blocks included: the
  API rejects or drops a conversation whose earlier turns were edited.
"""

import os
from typing import Any

import httpx
from pydantic import ValidationError

from warden.llm.base import (
    ChatRequest,
    HttpBackend,
    LLMError,
    Message,
    Response,
    StopReason,
    ToolCall,
)

API_KEY_ENV = "ANTHROPIC_API_KEY"
API_VERSION = "2026-10-21"
FALLBACK_BETA = "server-side-fallback-2026-07-01"

_STOP_REASONS: dict[str, StopReason] = {
    "end_turn": "end",
    "stop_sequence": "end",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
    "model_context_window_exceeded": "max_tokens",
    "refusal": "refusal",
}


class CloudBackend(HttpBackend):
    name = "cloud"

    def __init__(
        self,
        *,
        model: str = "claude-opus-5-5",
        url: str = "https://api.anthropic.com",
        effort: str = "low",
        fallbacks: bool = True,
        max_tokens: int = 4096,
        **settings: Any,
    ) -> None:
        super().__init__(url=url, **settings)
        self.model = model
        self.effort = effort
        self.fallbacks = fallbacks
        self.max_tokens = max_tokens
        self._api_key = os.environ.get(API_KEY_ENV, "")

    async def _send(self, request: ChatRequest, timeout: float) -> Response:
        if not self._api_key:
            raise LLMError(f"cloud: {API_KEY_ENV} is not set")
        headers = {"x-api-key": self._api_key, "anthropic-version": API_VERSION}
        if self.fallbacks:
            headers["anthropic-beta"] = FALLBACK_BETA
        return self._parse(await self._post("/v1/messages", self._body(request), timeout, headers))

    def _body(self, request: ChatRequest) -> dict[str, Any]:
        system, messages = self._messages(request.messages)
        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "messages": messages,
            "cache_control": {"type": "ephemeral"},
        }
        if system:
            body["system"] = system
        if request.tools:
            body["tools"] = [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.parameters,
                }
                for tool in request.tools
            ]
        output_config: dict[str, Any] = {}
        if self.effort:
            output_config["effort"] = self.effort
        if request.output_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": request.output_schema}
        if output_config:
            body["output_config"] = output_config
        if self.fallbacks:
            body["fallbacks"] = "default"
        return body

    def _messages(self, messages: list[Message]) -> tuple[str, list[dict[str, Any]]]:
        """The top-level system prompt (the leading system messages) and the turns."""
        system: list[str] = []
        turns: list[dict[str, Any]] = []
        for message in messages:
            if message.role == "system":
                if turns:  # later ones stay in place, as mid-conversation system messages
                    turns.append({"role": "system", "content": message.content})
                else:
                    system.append(message.content)
            elif message.role == "assistant":
                content = message.native.get(self.name) or self._rebuilt(message)
                turns.append({"role": "assistant", "content": content})
            else:
                block: dict[str, Any]
                if message.role == "user":
                    block = {"type": "text", "text": message.content}
                else:
                    block = {
                        "type": "tool_result",
                        "tool_use_id": message.tool_call_id,
                        "content": message.content,
                    }
                    if message.is_error:
                        block["is_error"] = True
                # tool results, and any note after them, share one user turn
                if turns and turns[-1]["role"] == "user":
                    turns[-1]["content"].append(block)
                else:
                    turns.append({"role": "user", "content": [block]})
        return "\n\n".join(system), turns

    @staticmethod
    def _rebuilt(message: Message) -> list[dict[str, Any]]:
        """An assistant turn the API didn't write (by hand, or by another backend)."""
        blocks: list[dict[str, Any]] = []
        if message.content:
            blocks.append({"type": "text", "text": message.content})
        blocks.extend(
            {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
            for call in message.tool_calls
        )
        return blocks

    def _parse(self, data: dict[str, Any]) -> Response:
        try:
            content = data["content"]
            usage = data.get("usage") or {}
            calls = [
                ToolCall(id=block["id"], name=block["name"], arguments=block.get("input") or {})
                for block in content
                if block.get("type") == "tool_use"
            ]
            message = Message(
                role="assistant",
                content="".join(block["text"] for block in content if block.get("type") == "text"),
                tool_calls=calls,
                native={self.name: content},
            )
            return Response(
                message=message,
                stop_reason=_STOP_REASONS.get(data.get("stop_reason") or "", "other"),
                model=data.get("model") or self.model,
                input_tokens=usage.get("input_tokens"),
                output_tokens=usage.get("output_tokens"),
            )
        except (KeyError, TypeError, AttributeError, ValidationError) as e:
            raise LLMError(f"cloud: unexpected answer shape: {e!r}") from e

    def _error_detail(self, response: httpx.Response) -> str:
        try:
            error = response.json()["error"]
            detail = f"{error['type']}: {error['message']}"
        except (ValueError, KeyError, TypeError):
            detail = response.text[:300]
        if request_id := response.headers.get("request-id"):
            detail += f" (request-id {request_id})"
        return detail
