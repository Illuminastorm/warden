"""Gemini through the Google Gemini API: ``POST /v1beta/models/{model}:generateContent``.

For machines that can't run a local model well: the judge's 3 s budget wants a fast model,
so the default is ``gemini-3.5-flash-lite`` with minimal thinking. The API key is read from
``GEMINI_API_KEY`` (or ``GOOGLE_API_KEY``) when the backend is made; it is never in the config
file, a log line or an error message. What the requests look like:

- The key goes in the ``x-goog-api-key`` header, never the URL.
- Leading system messages become ``systemInstruction``; a later one goes in as user text,
  since Gemini has no system role inside a conversation.
- Tools are ``functionDeclarations`` with ``parametersJsonSchema`` (plain JSON Schema, as
  every backend takes it); a JSON answer uses ``responseMimeType: application/json`` with
  ``responseJsonSchema``. No temperature/top_p/top_k (current models ignore or reject them).
- Tool results are ``functionResponse`` parts in one user turn, each with the call's name
  and id; the result text goes in ``response.content`` (``response.error`` when it failed).
- An assistant turn goes back exactly as the API returned it: Gemini 3 models attach a
  ``thoughtSignature`` to their function calls and answer HTTP 400 if it is missing. A turn
  the API didn't write (another backend's, or a cassette's) gets the placeholder signature
  Google documents for history moved between models.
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

API_KEY_ENVS = ("GEMINI_API_KEY", "GOOGLE_API_KEY")
SKIP_SIGNATURE = "skip_thought_signature_validator"  # Google's placeholder for moved history

_REFUSALS = frozenset(
    {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "LANGUAGE"}
)
_STOP_REASONS: dict[str, StopReason] = {
    "STOP": "end",
    "MAX_TOKENS": "max_tokens",
    **{reason: "refusal" for reason in _REFUSALS},
}


def api_key() -> str:
    """The first of ``GEMINI_API_KEY`` / ``GOOGLE_API_KEY`` that is set, or ""."""
    return next((os.environ[name] for name in API_KEY_ENVS if os.environ.get(name)), "")


class GoogleBackend(HttpBackend):
    name = "google"

    def __init__(
        self,
        *,
        model: str = "gemini-3.5-flash-lite",
        url: str = "https://generativelanguage.googleapis.com",
        thinking: str = "minimal",
        max_tokens: int = 4096,
        **settings: Any,
    ) -> None:
        super().__init__(url=url, **settings)
        self.model = model
        self.thinking = thinking
        self.max_tokens = max_tokens
        self._api_key = api_key()

    async def _send(self, request: ChatRequest, timeout: float) -> Response:
        if not self._api_key:
            raise LLMError(f"google: none of {', '.join(API_KEY_ENVS)} is set")
        headers = {"x-goog-api-key": self._api_key}
        path = f"/v1beta/models/{self.model}:generateContent"
        return self._parse(await self._post(path, self._body(request), timeout, headers))

    def _body(self, request: ChatRequest) -> dict[str, Any]:
        system, contents = self._contents(request.messages)
        config: dict[str, Any] = {"maxOutputTokens": self.max_tokens}
        if self.thinking:
            config["thinkingConfig"] = {"thinkingLevel": self.thinking.upper()}
        if request.output_schema is not None:
            config["responseMimeType"] = "application/json"
            config["responseJsonSchema"] = request.output_schema
        body: dict[str, Any] = {"contents": contents, "generationConfig": config}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if request.tools:
            body["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": tool.name,
                            "description": tool.description,
                            "parametersJsonSchema": tool.parameters,
                        }
                        for tool in request.tools
                    ]
                }
            ]
        return body

    def _contents(self, messages: list[Message]) -> tuple[str, list[dict[str, Any]]]:
        """The system instruction (the leading system messages) and the turns."""
        system: list[str] = []
        turns: list[dict[str, Any]] = []
        names: dict[str, str] = {}  # tool call id -> tool name, for its functionResponse
        for message in messages:
            if message.role == "system" and not turns:
                system.append(message.content)
                continue
            if message.role == "assistant":
                names.update((call.id, call.name) for call in message.tool_calls)
                parts = message.native.get(self.name) or self._rebuilt(message)
                turns.append({"role": "model", "parts": parts})
                continue
            part: dict[str, Any]
            if message.role == "tool":
                call_id = message.tool_call_id or ""
                key = "error" if message.is_error else "content"
                part = {
                    "functionResponse": {
                        "id": call_id,
                        "name": names.get(call_id, ""),
                        "response": {key: message.content},
                    }
                }
            else:  # user, or a system message mid-conversation
                part = {"text": message.content}
            # tool results, and any note after them, share one user turn
            if turns and turns[-1]["role"] == "user":
                turns[-1]["parts"].append(part)
            else:
                turns.append({"role": "user", "parts": [part]})
        return "\n\n".join(system), turns

    @staticmethod
    def _rebuilt(message: Message) -> list[dict[str, Any]]:
        """An assistant turn the API didn't write (by hand, or by another backend)."""
        parts: list[dict[str, Any]] = []
        if message.content:
            parts.append({"text": message.content})
        for i, call in enumerate(message.tool_calls):
            part: dict[str, Any] = {
                "functionCall": {"id": call.id, "name": call.name, "args": call.arguments}
            }
            if i == 0:  # Gemini 3 wants a signature on the first call of a step
                part["thoughtSignature"] = SKIP_SIGNATURE
            parts.append(part)
        return parts

    def _parse(self, data: dict[str, Any]) -> Response:
        try:
            usage = data.get("usageMetadata") or {}
            model = data.get("modelVersion") or self.model
            tokens = {
                "input_tokens": usage.get("promptTokenCount"),
                "output_tokens": usage.get("candidatesTokenCount"),
            }
            candidates = data.get("candidates") or []
            if not candidates:  # the prompt itself was blocked
                reason = (data.get("promptFeedback") or {}).get("blockReason")
                stop: StopReason = "refusal" if reason else "other"
                message = Message(role="assistant")
                return Response(message=message, stop_reason=stop, model=model, **tokens)
            candidate = candidates[0]
            parts = (candidate.get("content") or {}).get("parts") or []
            calls = [
                ToolCall(
                    id=part["functionCall"].get("id") or f"call-{i}",
                    name=part["functionCall"]["name"],
                    arguments=part["functionCall"].get("args") or {},
                )
                for i, part in enumerate(parts)
                if "functionCall" in part
            ]
            if any("id" not in part["functionCall"] for part in parts if "functionCall" in part):
                # Keep the ids we made up, so each functionResponse can name its call.
                parts = [_with_id(part, i) for i, part in enumerate(parts)]
            text = "".join(
                part["text"] for part in parts if "text" in part and not part.get("thought")
            )
            reason = candidate.get("finishReason") or ""
            stop = _STOP_REASONS.get(reason, "other")
            if calls and stop == "end":
                stop = "tool_use"
            message = Message(
                role="assistant", content=text, tool_calls=calls, native={self.name: parts}
            )
            return Response(message=message, stop_reason=stop, model=model, **tokens)
        except (KeyError, TypeError, AttributeError, ValidationError) as e:
            raise LLMError(f"google: unexpected answer shape: {e!r}") from e

    def _error_detail(self, response: httpx.Response) -> str:
        try:
            error = response.json()["error"]
            return f"{error.get('status', error.get('code'))}: {error['message']}"
        except (ValueError, KeyError, TypeError, AttributeError):
            return response.text[:300]


def _with_id(part: dict[str, Any], index: int) -> dict[str, Any]:
    if "functionCall" not in part or "id" in part["functionCall"]:
        return part
    return {**part, "functionCall": {**part["functionCall"], "id": f"call-{index}"}}
