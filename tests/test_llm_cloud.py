"""The Anthropic backend against a stand-in API (httpx.MockTransport): headers, the Messages
API body, reading thinking/text/tool_use blocks, sending a turn back unchanged, and which
failures it retries. No request leaves the machine and no real key is used."""

import asyncio
import json
import logging

import httpx
import pytest

from warden.llm.base import (
    LLMError,
    LLMOutputError,
    LLMUnavailable,
    Message,
    Tool,
    ToolCall,
)
from warden.llm.cloud import CloudBackend

KEY = "sk-ant-test-not-a-real-key"
SYSTEM = Message.system("You are Warden's judge.")
USER = Message.user("<app>eldenring.exe</app>")
VERDICT = Tool(
    name="remember_verdict",
    description="Record a verdict.",
    parameters={"type": "object", "properties": {"verdict": {"type": "string"}}},
)
NOTIFY = Tool(name="notify", description="Nudge the user.")
SCHEMA = {
    "type": "object",
    "properties": {"minutes": {"type": "integer"}},
    "required": ["minutes"],
    "additionalProperties": False,
}
THINKING = {"type": "thinking", "thinking": "", "signature": "c2lnbmF0dXJl"}


@pytest.fixture(autouse=True)
def api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)


class Server:
    """A stand-in API: gives the replies it was handed, in order (an httpx.Response or an
    exception to raise), and keeps every request it got."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    async def __call__(self, request):
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def body(self, index=-1):
        return json.loads(self.requests[index].content)


def text(words):
    return {"type": "text", "text": words}


def tool_use(call_id, name, **arguments):
    return {"type": "tool_use", "id": call_id, "name": name, "input": arguments}


def reply(*blocks, stop_reason="end_turn", **fields):
    return httpx.Response(
        200,
        json={
            "id": "msg_01",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-5",
            "content": list(blocks),
            "stop_reason": stop_reason,
            "stop_details": None,
            "usage": {"input_tokens": 512, "output_tokens": 64},
            **fields,
        },
    )


def api_error(status, kind, message):
    return httpx.Response(
        status,
        json={"type": "error", "error": {"type": kind, "message": message}},
        headers={"request-id": "req_011CSHoEeqs5C35K2UUqR7Fy"},
    )


def cloud(server, **settings):
    return CloudBackend(transport=httpx.MockTransport(server), retry_delay_s=0, **settings)


async def ask(server, messages=(SYSTEM, USER), tools=(), schema=None, kind="chat", **settings):
    async with cloud(server, **settings) as llm:
        return await llm.chat(list(messages), tools, schema, prompt_version="v1", kind=kind)


async def test_sends_a_messages_api_request() -> None:
    server = Server(reply(text("Off-task.")))
    await ask(server)
    [request] = server.requests
    assert request.method == "POST"
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert request.headers["x-api-key"] == KEY
    assert request.headers["anthropic-version"] == "2026-10-21"
    assert request.headers["anthropic-beta"] == "server-side-fallback-2026-07-01"
    assert request.headers["content-type"] == "application/json"
    assert server.body() == {
        "model": "claude-opus-5-5",
        "max_tokens": 4096,
        "system": "You are Warden's judge.",
        "messages": [{"role": "user", "content": [text("<app>eldenring.exe</app>")]}],
        "output_config": {"effort": "low"},
        "fallbacks": "default",
        "cache_control": {"type": "ephemeral"},
    }


async def test_settings_change_the_request() -> None:
    server = Server(reply(text("Off-task.")))
    await ask(
        server,
        url="https://llm-proxy.example/",
        model="claude-haiku-5-5",
        effort="",
        fallbacks=False,
        max_tokens=512,
    )
    [request] = server.requests
    assert str(request.url) == "https://llm-proxy.example/v1/messages"
    assert "anthropic-beta" not in request.headers
    body = server.body()
    assert (body["model"], body["max_tokens"]) == ("claude-haiku-5-5", 512)
    assert "output_config" not in body
    assert "fallbacks" not in body


async def test_tools_and_schema_are_sent() -> None:
    server = Server(reply(text('{"minutes": 45}')))
    await ask(server, tools=[VERDICT, NOTIFY], schema=SCHEMA)
    body = server.body()
    assert body["tools"] == [
        {
            "name": "remember_verdict",
            "description": "Record a verdict.",
            "input_schema": {"type": "object", "properties": {"verdict": {"type": "string"}}},
        },
        {
            "name": "notify",
            "description": "Nudge the user.",
            "input_schema": {"type": "object", "properties": {}},
        },
    ]
    assert body["output_config"] == {
        "effort": "low",
        "format": {"type": "json_schema", "schema": SCHEMA},
    }


async def test_reads_thinking_text_and_tool_use() -> None:
    blocks = [
        THINKING,
        text("A game during physics."),
        tool_use("toolu_01", "remember_verdict", verdict="off"),
    ]
    answer = await ask(
        Server(reply(*blocks, stop_reason="tool_use")), tools=[VERDICT], kind="judge"
    )
    assert answer.text == "A game during physics."
    assert answer.tool_calls == [
        ToolCall(id="toolu_01", name="remember_verdict", arguments={"verdict": "off"})
    ]
    assert answer.stop_reason == "tool_use"
    assert answer.model == "claude-opus-5-5"
    assert (answer.input_tokens, answer.output_tokens) == (512, 64)
    assert answer.message.native == {"cloud": blocks}


async def test_a_schema_answer_is_parsed() -> None:
    answer = await ask(Server(reply(THINKING, text('{"minutes": 45}'))), schema=SCHEMA)
    assert answer.data == {"minutes": 45}


async def test_the_next_turn_sends_the_assistant_turn_back_unchanged() -> None:
    # the API needs its thinking blocks back, signature and all
    blocks = [
        THINKING,
        tool_use("toolu_01", "remember_verdict", verdict="off"),
        tool_use("toolu_02", "notify", app_id="a"),
    ]
    server = Server(reply(*blocks, stop_reason="tool_use"), reply(text("Done.")))
    async with cloud(server) as llm:
        first = await llm.chat([SYSTEM, USER], [VERDICT, NOTIFY], prompt_version="v1", kind="judge")
        saved, nudged = first.tool_calls
        messages = [
            SYSTEM,
            USER,
            first.message,
            Message.tool_result(saved, "saved"),
            Message.tool_result(nudged, "app is protected", is_error=True),
            Message.user("You have 3 tool calls left."),
        ]
        await llm.chat(messages, [VERDICT, NOTIFY], prompt_version="v1", kind="judge")
    assert server.body()["messages"] == [
        {"role": "user", "content": [text("<app>eldenring.exe</app>")]},
        {"role": "assistant", "content": blocks},
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "toolu_01", "content": "saved"},
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_02",
                    "content": "app is protected",
                    "is_error": True,
                },
                text("You have 3 tool calls left."),
            ],
        },
    ]


async def test_turns_written_elsewhere_are_rebuilt() -> None:
    worded = Message(
        role="assistant",
        content="Checking.",
        tool_calls=[ToolCall(id="ollama-0-0", name="notify", arguments={"app_id": "a"})],
        native={"ollama": {"role": "assistant", "content": "Checking."}},
    )
    silent = Message(role="assistant", tool_calls=[ToolCall(id="ollama-1-0", name="notify")])
    messages = [
        USER,
        worded,
        Message.tool_result(worded.tool_calls[0], "nudged"),
        silent,
        Message.tool_result(silent.tool_calls[0], "nudged"),
    ]
    server = Server(reply(text("Done.")))
    await ask(server, messages=messages, tools=[NOTIFY])
    turns = server.body()["messages"]
    assert turns[1] == {
        "role": "assistant",
        "content": [text("Checking."), tool_use("ollama-0-0", "notify", app_id="a")],
    }
    assert turns[3] == {"role": "assistant", "content": [tool_use("ollama-1-0", "notify")]}


async def test_system_messages_after_the_first_turn_stay_in_place() -> None:
    server = Server(reply(text("Noted.")))
    messages = [SYSTEM, Message.system("Be terse."), USER, Message.system("Time is almost up.")]
    await ask(server, messages=messages)
    body = server.body()
    assert body["system"] == "You are Warden's judge.\n\nBe terse."
    assert body["messages"] == [
        {"role": "user", "content": [text("<app>eldenring.exe</app>")]},
        {"role": "system", "content": "Time is almost up."},
    ]


@pytest.mark.parametrize(
    ("api", "ours"),
    [
        ("end_turn", "end"),
        ("stop_sequence", "end"),
        ("max_tokens", "max_tokens"),
        ("model_context_window_exceeded", "max_tokens"),
        ("pause_turn", "other"),
    ],
)
async def test_stop_reasons(api, ours) -> None:
    answer = await ask(Server(reply(text("Off-task."), stop_reason=api)))
    assert answer.stop_reason == ours


async def test_a_refusal_is_an_output_error() -> None:
    declined = reply(
        stop_reason="refusal",
        stop_details={"type": "refusal", "category": "cyber", "explanation": "..."},
    )
    server = Server(declined)
    with pytest.raises(LLMOutputError, match="declined"):
        await ask(server, kind="judge")
    assert len(server.requests) == 1


async def test_without_a_key_nothing_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    server = Server()
    with pytest.raises(LLMError, match="ANTHROPIC_API_KEY"):
        await ask(server)
    assert server.requests == []


async def test_a_rejected_key_is_not_retried_and_never_shown(caplog) -> None:
    caplog.set_level(logging.DEBUG)
    server = Server(api_error(401, "authentication_error", "invalid x-api-key"))
    with pytest.raises(LLMError, match="authentication_error") as raised:
        await ask(server)
    assert not isinstance(raised.value, LLMUnavailable)
    assert len(server.requests) == 1
    assert "req_011CSHoEeqs5C35K2UUqR7Fy" in str(raised.value)
    assert KEY not in str(raised.value)
    assert KEY not in caplog.text


@pytest.mark.parametrize("status", [429, 500, 529])
async def test_overload_is_retried_once(status) -> None:
    def busy():
        return api_error(status, "overloaded_error", "Overloaded")

    server = Server(busy(), reply(text("Off-task.")))
    assert (await ask(server)).text == "Off-task."
    assert len(server.requests) == 2
    server = Server(busy(), busy())
    with pytest.raises(LLMUnavailable, match=str(status)):
        await ask(server)
    assert len(server.requests) == 2


async def test_an_answer_of_the_wrong_shape_is_an_error() -> None:
    server = Server(httpx.Response(200, json={"type": "message", "role": "assistant"}))
    with pytest.raises(LLMError, match="unexpected"):
        await ask(server)


def test_the_key_is_read_when_the_backend_is_made(monkeypatch: pytest.MonkeyPatch) -> None:
    server = Server(reply(text("Off-task.")))
    llm = cloud(server)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-changed-later")
    asyncio.run(llm.chat([USER], prompt_version="v1", kind="chat"))
    assert server.requests[0].headers["x-api-key"] == KEY
