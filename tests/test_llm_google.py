"""The Gemini backend against a stand-in API (httpx.MockTransport): the generateContent body,
reading text/thought/functionCall parts, sending a turn back with its thought signature,
stop reasons, and which failures it retries. No request leaves the machine and no real key
is used."""

import json
import logging

import httpx
import pytest

from warden.config import GoogleConfig, LLMConfig
from warden.llm import GoogleBackend, make_backend
from warden.llm.base import LLMError, LLMOutputError, LLMUnavailable, Message, Tool, ToolCall
from warden.llm.google import SKIP_SIGNATURE

KEY = "AIza-test-not-a-real-key"
SYSTEM = Message.system("You are Warden's judge.")
USER = Message.user("<app>eldenring.exe</app>")
VERDICT = Tool(
    name="remember_verdict",
    description="Record a verdict.",
    parameters={"type": "object", "properties": {"verdict": {"type": "string"}}},
)
SCHEMA = {
    "type": "object",
    "properties": {"minutes": {"type": "integer"}},
    "required": ["minutes"],
    "additionalProperties": False,
}
URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent"
)


@pytest.fixture(autouse=True)
def api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", KEY)


class Server:
    """Gives the replies it was handed, in order, and keeps every request it got."""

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


def call(name, call_id=None, signature=None, **args):
    part = {"functionCall": {"name": name, "args": args}}
    if call_id is not None:
        part["functionCall"]["id"] = call_id
    if signature is not None:
        part["thoughtSignature"] = signature
    return part


def reply(*parts, finish="STOP", **fields):
    return httpx.Response(
        200,
        json={
            "candidates": [
                {"content": {"role": "model", "parts": list(parts)}, "finishReason": finish}
            ],
            "usageMetadata": {"promptTokenCount": 40, "candidatesTokenCount": 7},
            "modelVersion": "gemini-3.5-flash-lite",
            **fields,
        },
    )


def google(server, **settings):
    return GoogleBackend(transport=httpx.MockTransport(server), retry_delay_s=0, **settings)


async def ask(server, messages=(SYSTEM, USER), tools=(), schema=None, kind="chat", **settings):
    async with google(server, **settings) as llm:
        return await llm.chat(list(messages), tools, schema, prompt_version="v1", kind=kind)


async def test_sends_a_generate_content_request() -> None:
    server = Server(reply({"text": "Off-task."}))
    answer = await ask(server)
    [request] = server.requests
    assert request.method == "POST"
    assert str(request.url) == URL  # the key is never in the URL
    assert request.headers["x-goog-api-key"] == KEY
    assert server.body() == {
        "systemInstruction": {"parts": [{"text": "You are Warden's judge."}]},
        "contents": [{"role": "user", "parts": [{"text": "<app>eldenring.exe</app>"}]}],
        "generationConfig": {
            "maxOutputTokens": 4096,
            "thinkingConfig": {"thinkingLevel": "MINIMAL"},
        },
    }
    assert (answer.text, answer.stop_reason, answer.model) == (
        "Off-task.",
        "end",
        "gemini-3.5-flash-lite",
    )
    assert (answer.input_tokens, answer.output_tokens) == (40, 7)


async def test_settings_change_the_request() -> None:
    server = Server(reply({"text": "ok"}))
    await ask(
        server, url="https://proxy.example/", model="gemini-3.6-flash", thinking="", max_tokens=512
    )
    [request] = server.requests
    assert (
        str(request.url) == "https://proxy.example/v1beta/models/gemini-3.6-flash:generateContent"
    )
    assert server.body()["generationConfig"] == {"maxOutputTokens": 512}


async def test_tools_and_schema_are_sent() -> None:
    server = Server(reply({"text": '{"minutes": 45}'}))
    answer = await ask(server, tools=[VERDICT], schema=SCHEMA)
    body = server.body()
    assert body["tools"] == [
        {
            "functionDeclarations": [
                {
                    "name": "remember_verdict",
                    "description": "Record a verdict.",
                    "parametersJsonSchema": VERDICT.parameters,
                }
            ]
        }
    ]
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert body["generationConfig"]["responseJsonSchema"] == SCHEMA
    assert answer.data == {"minutes": 45}


async def test_reads_text_thoughts_and_function_calls() -> None:
    server = Server(
        reply(
            {"text": "weighing it up", "thought": True},
            {"text": "Recording."},
            call("remember_verdict", "fc-1", signature="c2ln", verdict="off"),
        )
    )
    answer = await ask(server, tools=[VERDICT])
    assert answer.text == "Recording."  # thoughts are not the answer
    assert answer.stop_reason == "tool_use"
    assert answer.tool_calls == [
        ToolCall(id="fc-1", name="remember_verdict", arguments={"verdict": "off"})
    ]


async def test_the_next_turn_sends_the_model_turn_back_with_its_signature() -> None:
    parts = [call("remember_verdict", "fc-1", signature="c2ln", verdict="off")]
    server = Server(reply(*parts), reply({"text": "Done."}))
    async with google(server) as llm:
        first = await llm.chat([SYSTEM, USER], [VERDICT], prompt_version="v1", kind="judge")
        [tool_call] = first.tool_calls
        turns = [SYSTEM, USER, first.message, Message.tool_result(tool_call, "saved")]
        await llm.chat(turns, [VERDICT], prompt_version="v1", kind="judge")
    contents = server.body()["contents"]
    assert contents[1] == {"role": "model", "parts": parts}  # unchanged, signature included
    assert contents[2] == {
        "role": "user",
        "parts": [
            {
                "functionResponse": {
                    "id": "fc-1",
                    "name": "remember_verdict",
                    "response": {"content": "saved"},
                }
            }
        ],
    }


async def test_calls_without_ids_get_ids_that_their_results_can_name() -> None:
    server = Server(reply(call("a"), call("b")), reply({"text": "ok"}))
    async with google(server) as llm:
        first = await llm.chat([USER], [VERDICT], prompt_version="v1", kind="judge")
        ids = [c.id for c in first.tool_calls]
        assert len(set(ids)) == 2
        results = [
            Message.tool_result(first.tool_calls[0], "fine"),
            Message.tool_result(first.tool_calls[1], "nope", is_error=True),
        ]
        await llm.chat(
            [USER, first.message, *results], [VERDICT], prompt_version="v1", kind="judge"
        )
    contents = server.body()["contents"]
    sent_ids = [p["functionCall"]["id"] for p in contents[1]["parts"]]
    assert sent_ids == ids
    responses = [p["functionResponse"] for p in contents[2]["parts"]]  # one user turn
    assert [(r["id"], r["name"], r["response"]) for r in responses] == [
        (ids[0], "a", {"content": "fine"}),
        (ids[1], "b", {"error": "nope"}),
    ]


async def test_turns_written_elsewhere_get_the_placeholder_signature() -> None:
    calls = [ToolCall(id="t1", name="a"), ToolCall(id="t2", name="b")]
    turns = [
        USER,
        Message(role="assistant", content="Checking.", tool_calls=calls),
        Message.tool_result(calls[0], "x"),
        Message.tool_result(calls[1], "y"),
    ]
    server = Server(reply({"text": "ok"}))
    await ask(server, messages=turns)
    model_turn = server.body()["contents"][1]
    assert model_turn["parts"] == [
        {"text": "Checking."},
        {"functionCall": {"id": "t1", "name": "a", "args": {}}, "thoughtSignature": SKIP_SIGNATURE},
        {"functionCall": {"id": "t2", "name": "b", "args": {}}},
    ]


async def test_a_later_system_message_goes_in_as_user_text() -> None:
    server = Server(reply({"text": "ok"}))
    await ask(server, messages=[SYSTEM, USER, Message.system("Time is up in 5 minutes.")])
    body = server.body()
    assert body["systemInstruction"] == {"parts": [{"text": "You are Warden's judge."}]}
    assert body["contents"] == [
        {
            "role": "user",
            "parts": [{"text": "<app>eldenring.exe</app>"}, {"text": "Time is up in 5 minutes."}],
        }
    ]


@pytest.mark.parametrize(
    ("api", "ours"),
    [
        ("STOP", "end"),
        ("MAX_TOKENS", "max_tokens"),
        ("OTHER", "other"),
        ("MALFORMED_FUNCTION_CALL", "other"),
    ],
)
async def test_stop_reasons(api, ours) -> None:
    answer = await ask(Server(reply({"text": "x"}, finish=api)))
    assert answer.stop_reason == ours


@pytest.mark.parametrize("finish", ["SAFETY", "PROHIBITED_CONTENT", "RECITATION"])
async def test_a_blocked_answer_is_an_output_error(finish) -> None:
    with pytest.raises(LLMOutputError):
        await ask(Server(reply(finish=finish)))


async def test_a_blocked_prompt_is_an_output_error() -> None:
    blocked = httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})
    with pytest.raises(LLMOutputError):
        await ask(Server(blocked))


async def test_without_a_key_nothing_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY")
    server = Server()
    with pytest.raises(LLMError, match="GEMINI_API_KEY"):
        await ask(server)
    assert server.requests == []


async def test_google_api_key_works_too(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY")
    monkeypatch.setenv("GOOGLE_API_KEY", "AIza-other")
    server = Server(reply({"text": "ok"}))
    await ask(server)
    assert server.requests[0].headers["x-goog-api-key"] == "AIza-other"


async def test_a_rejected_key_is_not_retried_and_never_shown(caplog) -> None:
    error = {"error": {"code": 400, "message": "API key not valid.", "status": "INVALID_ARGUMENT"}}
    server = Server(httpx.Response(400, json=error))
    with caplog.at_level(logging.DEBUG), pytest.raises(LLMError) as caught:
        await ask(server)
    assert len(server.requests) == 1
    assert "INVALID_ARGUMENT: API key not valid." in str(caught.value)
    assert KEY not in str(caught.value) and KEY not in caplog.text


@pytest.mark.parametrize("status", [429, 500, 503])
async def test_overload_is_retried_once(status) -> None:
    server = Server(httpx.Response(status, json={}), httpx.Response(status, json={}))
    with pytest.raises(LLMUnavailable):
        await ask(server)
    assert len(server.requests) == 2


async def test_an_answer_of_the_wrong_shape_is_an_error() -> None:
    with pytest.raises(LLMError, match="unexpected answer shape"):
        await ask(
            Server(
                httpx.Response(
                    200, json={"candidates": [{"content": {"parts": [{"functionCall": {}}]}}]}
                )
            )
        )


def test_make_backend_builds_it_from_the_config() -> None:
    llm = make_backend(
        LLMConfig(
            backend="google",
            fallback="",
            judge_timeout_s=2.0,
            max_tokens=256,
            google=GoogleConfig(model="gemini-3.6-flash", thinking="low"),
        )
    )
    assert isinstance(llm, GoogleBackend)
    assert (llm.model, llm.thinking, llm.max_tokens) == ("gemini-3.6-flash", "low", 256)
    assert llm.timeouts["judge"] == 2.0


def test_defaults_suit_the_judge_budget() -> None:
    llm = make_backend(LLMConfig(backend="google", fallback=""))
    assert isinstance(llm, GoogleBackend)
    assert (llm.url, llm.model, llm.thinking) == (
        "https://generativelanguage.googleapis.com",
        "gemini-3.5-flash-lite",
        "minimal",
    )
