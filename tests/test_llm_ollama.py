"""The Ollama backend against a stand-in server (httpx.MockTransport): what it sends to
POST /api/chat, how it reads the answer, and which failures it retries."""

import asyncio
import json
import re

import httpx
import pytest

from warden.llm.base import (
    LLMError,
    LLMOutputError,
    LLMTimeout,
    LLMUnavailable,
    Message,
    Tool,
    ToolCall,
)
from warden.llm.ollama import OllamaBackend

SYSTEM = Message.system("You are Warden's judge.")
USER = Message.user("<app>eldenring.exe</app>")
VERDICT = Tool(
    name="remember_verdict",
    description="Record a verdict.",
    parameters={"type": "object", "properties": {"verdict": {"type": "string"}}},
)
NOTIFY = Tool(name="notify", description="Nudge the user.")
SCHEMA = {"type": "object", "properties": {"minutes": {"type": "integer"}}, "required": ["minutes"]}
HANG = "hang"


class Server:
    """A stand-in Ollama: gives the replies it was handed, in order (an httpx.Response, an
    exception to raise, or HANG to never answer), and keeps every request it got."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    async def __call__(self, request):
        self.requests.append(request)
        reply = self.replies.pop(0)
        if reply == HANG:
            await asyncio.sleep(3600)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def body(self, index=-1):
        return json.loads(self.requests[index].content)


def reply(content="", tool_calls=None, **fields):
    message = {"role": "assistant", "content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    return httpx.Response(
        200,
        json={
            "model": "qwen3:8b",
            "created_at": "2026-12-02T10:00:00Z",
            "message": message,
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 120,
            "eval_count": 30,
            **fields,
        },
    )


def ollama(server, **settings):
    return OllamaBackend(transport=httpx.MockTransport(server), retry_delay_s=0, **settings)


async def ask(server, messages=(SYSTEM, USER), tools=(), schema=None, kind="chat", **settings):
    async with ollama(server, **settings) as llm:
        return await llm.chat(list(messages), tools, schema, prompt_version="v1", kind=kind)


async def test_sends_one_chat_request() -> None:
    server = Server(reply("Off-task."))
    await ask(server)
    [request] = server.requests
    assert request.method == "POST"
    assert str(request.url) == "http://127.0.0.1:11434/api/chat"
    assert server.body() == {
        "model": "qwen3:8b",
        "messages": [
            {"role": "system", "content": "You are Warden's judge."},
            {"role": "user", "content": "<app>eldenring.exe</app>"},
        ],
        "stream": False,
        "think": False,
        "keep_alive": "30m",
        "options": {"temperature": 0, "num_predict": 4096},
    }


async def test_settings_change_the_request() -> None:
    server = Server(reply("Off-task."))
    await ask(
        server,
        url="http://gpu-box:11434/",
        model="llama3.1:8b",
        keep_alive="5m",
        think=True,
        max_tokens=256,
    )
    assert str(server.requests[0].url) == "http://gpu-box:11434/api/chat"
    body = server.body()
    assert (body["model"], body["keep_alive"], body["think"], body["options"]["num_predict"]) == (
        "llama3.1:8b",
        "5m",
        True,
        256,
    )


async def test_tools_and_schema_are_sent() -> None:
    server = Server(reply('{"minutes": 45}'))
    await ask(server, tools=[VERDICT, NOTIFY], schema=SCHEMA)
    body = server.body()
    assert body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "remember_verdict",
                "description": "Record a verdict.",
                "parameters": {"type": "object", "properties": {"verdict": {"type": "string"}}},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "notify",
                "description": "Nudge the user.",
                "parameters": {"type": "object", "properties": {}},
            },
        },
    ]
    assert body["format"] == SCHEMA


async def test_reads_a_text_answer() -> None:
    answer = await ask(Server(reply("It's a game.")))
    assert answer.text == "It's a game."
    assert answer.tool_calls == []
    assert answer.stop_reason == "end"
    assert answer.model == "qwen3:8b"
    assert (answer.input_tokens, answer.output_tokens) == (120, 30)


async def test_reads_tool_calls_and_gives_each_an_id() -> None:
    server = Server(
        reply(
            tool_calls=[
                {"function": {"name": "remember_verdict", "arguments": {"verdict": "off"}}},
                # some models put the arguments in a JSON string
                {"function": {"name": "notify", "arguments": '{"app_id": "a"}'}},
                # newer Ollama versions give calls an id: keep it
                {"id": "call_xyz", "function": {"name": "notify", "arguments": {}}},
            ]
        )
    )
    answer = await ask(server, tools=[VERDICT, NOTIFY], kind="judge")
    assert answer.tool_calls == [
        ToolCall(id="ollama-0-0", name="remember_verdict", arguments={"verdict": "off"}),
        ToolCall(id="ollama-0-1", name="notify", arguments={"app_id": "a"}),
        ToolCall(id="call_xyz", name="notify"),
    ]
    assert answer.stop_reason == "tool_use"


async def test_the_conversation_goes_back_as_ollama_wrote_it() -> None:
    turn = {
        "role": "assistant",
        "content": "",
        "thinking": "A game is not a worksheet.",
        "tool_calls": [{"function": {"name": "remember_verdict", "arguments": {"verdict": "off"}}}],
    }
    later = {"function": {"name": "notify", "arguments": {"app_id": "a"}}}
    server = Server(
        httpx.Response(200, json={"model": "qwen3:8b", "message": turn, "done": True}),
        reply(tool_calls=[later]),
    )
    async with ollama(server) as llm:
        first = await llm.chat([SYSTEM, USER], [VERDICT, NOTIFY], prompt_version="v1", kind="judge")
        [call] = first.tool_calls
        messages = [SYSTEM, USER, first.message, Message.tool_result(call, "saved")]
        second = await llm.chat(messages, [VERDICT, NOTIFY], prompt_version="v1", kind="judge")
    assert server.body()["messages"][2:] == [
        turn,
        {"role": "tool", "content": "saved", "tool_name": "remember_verdict"},
    ]
    # ids count the assistant turns, so the second turn's ids don't repeat the first's
    assert [c.id for c in first.tool_calls + second.tool_calls] == ["ollama-0-0", "ollama-1-0"]


async def test_turns_written_elsewhere_are_rebuilt() -> None:
    asked = Message(
        role="assistant",
        content="Let me nudge.",
        tool_calls=[ToolCall(id="toolu_1", name="notify", arguments={"app_id": "a"})],
        native={"cloud": [{"type": "text", "text": "Let me nudge."}]},
    )
    failed = Message.tool_result(asked.tool_calls[0], "app is protected", is_error=True)
    server = Server(reply("Understood."))
    await ask(server, messages=[USER, asked, failed], tools=[NOTIFY])
    assert server.body()["messages"][1:] == [
        {
            "role": "assistant",
            "content": "Let me nudge.",
            "tool_calls": [{"function": {"name": "notify", "arguments": {"app_id": "a"}}}],
        },
        {"role": "tool", "content": "Error: app is protected", "tool_name": "notify"},
    ]


@pytest.mark.parametrize(
    ("done_reason", "stop"), [("stop", "end"), ("length", "max_tokens"), ("unload", "other")]
)
async def test_stop_reasons(done_reason, stop) -> None:
    answer = await ask(Server(reply("Off-task.", done_reason=done_reason)))
    assert answer.stop_reason == stop


@pytest.mark.parametrize(("kind", "seconds"), [("judge", 10.0), ("chat", 15.0)])
async def test_each_request_carries_its_timeout(kind, seconds) -> None:
    server = Server(reply("Off-task."))
    await ask(server, kind=kind)
    assert server.requests[0].extensions["timeout"] == dict.fromkeys(
        ("connect", "read", "write", "pool"), seconds
    )


async def test_a_hung_server_times_out_twice_then_gives_up() -> None:
    server = Server(HANG, HANG)
    with pytest.raises(LLMTimeout):
        await ask(server, kind="judge", judge_timeout_s=0.05)
    assert len(server.requests) == 2


async def test_an_httpx_timeout_is_retried() -> None:
    server = Server(httpx.ReadTimeout("timed out"), reply("Off-task."))
    assert (await ask(server)).text == "Off-task."
    assert len(server.requests) == 2


async def test_an_unreachable_server_is_retried_once() -> None:
    server = Server(
        httpx.ConnectError("Connection refused"), httpx.ConnectError("Connection refused")
    )
    with pytest.raises(LLMUnavailable, match=re.escape("127.0.0.1:11434")):
        await ask(server)
    assert len(server.requests) == 2


async def test_a_server_error_is_retried() -> None:
    crashed = httpx.Response(500, json={"error": "llama runner process has terminated"})
    server = Server(crashed, reply("Off-task."))
    assert (await ask(server)).text == "Off-task."
    assert len(server.requests) == 2


async def test_a_missing_model_is_not_retried() -> None:
    missing = httpx.Response(
        404, json={"error": 'model "qwen3:8b" not found, try pulling it first'}
    )
    server = Server(missing)
    with pytest.raises(LLMError, match="try pulling it first") as raised:
        await ask(server)
    assert not isinstance(raised.value, LLMUnavailable)
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    ("garbled", "error"),
    [
        pytest.param(httpx.Response(200, text="<html>proxy</html>"), LLMError, id="not-json"),
        pytest.param(httpx.Response(200, json=["done"]), LLMError, id="not-an-object"),
        pytest.param(httpx.Response(200, json={"done": True}), LLMError, id="no-message"),
        pytest.param(httpx.Response(200, json={"error": "out of memory"}), LLMError, id="error"),
        pytest.param(
            reply(tool_calls=[{"function": {"name": "notify", "arguments": "{not json"}}]),
            LLMOutputError,
            id="bad-arguments",
        ),
        pytest.param(
            reply(tool_calls=[{"function": {"name": "notify", "arguments": "[1, 2]"}}]),
            LLMOutputError,
            id="arguments-not-an-object",
        ),
    ],
)
async def test_garbled_answers_are_errors(garbled, error) -> None:
    server = Server(garbled)
    with pytest.raises(error):
        await ask(server)
    assert len(server.requests) == 1


def test_one_backend_serves_several_event_loops() -> None:
    # a CLI may call asyncio.run() once per question with the same backend
    llm = ollama(Server(reply("one"), reply("two")))
    for expected in ("one", "two"):
        answer = asyncio.run(llm.chat([USER], prompt_version="v1", kind="chat"))
        assert answer.text == expected


# --- release: unload the model, so it stops holding the GPU ----------------------------------


async def test_release_unloads_the_model_once_and_only_after_using_it():
    server = Server(reply("hi"), httpx.Response(200, json={"done": True}))
    async with ollama(server) as llm:
        await llm.release()
        assert server.requests == []  # never asked anything: nothing loaded, nothing sent
        await llm.chat([SYSTEM, USER], prompt_version="v1", kind="chat")
        await llm.release()
        assert server.requests[-1].url.path == "/api/generate"
        assert server.body() == {"model": "qwen3:8b", "keep_alive": 0}
        await llm.release()
        assert len(server.requests) == 2  # already unloaded


async def test_release_with_ollama_gone_is_quiet():
    server = Server(reply("hi"), httpx.ConnectError("refused"))
    async with ollama(server) as llm:
        await llm.chat([SYSTEM, USER], prompt_version="v1", kind="chat")
        await llm.release()  # no error: there is nothing left to stop
