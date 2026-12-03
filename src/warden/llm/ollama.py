"""Local models through Ollama (Chunk 11): ``POST /api/chat`` on the Ollama server.

Nothing leaves the machine, which makes this the default backend. Requests are not streamed,
run at temperature 0 (the same question should get the same verdict) and, by default, with
the model's thinking off: a thinking model can't answer within the judge's deadline.
"""

import json
from typing import Any

from pydantic import ValidationError

from warden.llm.base import (
    ChatRequest,
    HttpBackend,
    LLMError,
    LLMOutputError,
    Message,
    Response,
    StopReason,
    ToolCall,
    log,
)


class OllamaBackend(HttpBackend):
    name = "ollama"

    def __init__(
        self,
        *,
        model: str = "qwen3:8b",
        url: str = "http://127.0.0.1:11434",
        keep_alive: str = "30m",
        think: bool = False,
        max_tokens: int = 4096,
        **settings: Any,
    ) -> None:
        super().__init__(url=url, **settings)
        self.model = model
        self.keep_alive = keep_alive
        self.think = think
        self.max_tokens = max_tokens
        self.loaded = False  # asked at least once since the last release: the model may be loaded

    async def _send(self, request: ChatRequest, timeout: float) -> Response:
        self.loaded = True
        return self._parse(request, await self._post("/api/chat", self._body(request), timeout))

    async def release(self) -> None:
        """Unload the model now (``keep_alive: 0``) instead of after ``keep_alive``, so it
        stops holding the GPU; nothing to do if this backend never asked it anything."""
        if not self.loaded:
            return
        self.loaded = False
        body = {"model": self.model, "keep_alive": 0}
        try:
            await self._post("/api/generate", body, 5.0)
        except LLMError as e:
            log.info("ollama: model %s not unloaded: %s", self.model, e)
        else:
            log.info("ollama: model %s unloaded", self.model)

    def _body(self, request: ChatRequest) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": self._messages(request.messages),
            "stream": False,
            "think": self.think,
            "keep_alive": self.keep_alive,
            "options": {"temperature": 0, "num_predict": self.max_tokens},
        }
        if request.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters,
                    },
                }
                for tool in request.tools
            ]
        if request.output_schema is not None:
            body["format"] = request.output_schema
        return body

    def _messages(self, messages: list[Message]) -> list[dict[str, Any]]:
        tool_names: dict[str, str] = {}  # call id -> tool name: Ollama labels results by name
        turns: list[dict[str, Any]] = []
        for message in messages:
            if message.role == "assistant":
                tool_names.update((call.id, call.name) for call in message.tool_calls)
                turns.append(message.native.get(self.name) or self._rebuilt(message))
            elif message.role == "tool":
                content = f"Error: {message.content}" if message.is_error else message.content
                # ChatRequest checked that every result answers an earlier call
                name = tool_names[message.tool_call_id or ""]
                turns.append({"role": "tool", "content": content, "tool_name": name})
            else:
                turns.append({"role": message.role, "content": message.content})
        return turns

    @staticmethod
    def _rebuilt(message: Message) -> dict[str, Any]:
        """An assistant turn Ollama didn't write (by hand, or by another backend)."""
        turn: dict[str, Any] = {"role": "assistant", "content": message.content}
        if message.tool_calls:
            turn["tool_calls"] = [
                {"function": {"name": call.name, "arguments": call.arguments}}
                for call in message.tool_calls
            ]
        return turn

    def _parse(self, request: ChatRequest, data: dict[str, Any]) -> Response:
        if "error" in data:
            raise LLMError(f"ollama: {data['error']}")
        # Older Ollama versions give calls no id: number them by turn, so ids stay unique
        # across the conversation and are the same on every run.
        turn_number = sum(message.role == "assistant" for message in request.messages)
        try:
            turn = data["message"]
            calls = [
                self._call(raw, f"ollama-{turn_number}-{index}")
                for index, raw in enumerate(turn.get("tool_calls") or [])
            ]
            message = Message(
                role="assistant",
                content=turn.get("content") or "",
                tool_calls=calls,
                native={self.name: turn},
            )
            stop: StopReason
            if calls:
                stop = "tool_use"
            elif data.get("done_reason") in (None, "stop"):
                stop = "end"
            elif data["done_reason"] == "length":
                stop = "max_tokens"
            else:
                stop = "other"
            return Response(
                message=message,
                stop_reason=stop,
                model=data.get("model") or self.model,
                input_tokens=data.get("prompt_eval_count"),
                output_tokens=data.get("eval_count"),
            )
        except (KeyError, TypeError, AttributeError, ValidationError) as e:
            raise LLMError(f"ollama: unexpected answer shape: {e!r}") from e

    @staticmethod
    def _call(raw: dict[str, Any], fallback_id: str) -> ToolCall:
        function = raw["function"]
        arguments = function.get("arguments") or {}
        if isinstance(arguments, str):  # some models put the arguments in a JSON string
            try:
                arguments = json.loads(arguments)
            except ValueError as e:
                raise LLMOutputError(f"ollama: tool call arguments aren't JSON: {e}") from e
        if not isinstance(arguments, dict):
            raise LLMOutputError("ollama: tool call arguments aren't a JSON object")
        return ToolCall(id=raw.get("id") or fallback_id, name=function["name"], arguments=arguments)
