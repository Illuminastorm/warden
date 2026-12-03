"""What every backend shares: the request and answer types, replay keys, the timeout for
each kind of call, one retry, the output checks, and a log line with prompt_version."""

import asyncio
import hashlib
import json
import logging

import pytest
from pydantic import ValidationError

from warden.llm.base import (
    BaseBackend,
    ChatRequest,
    LLMError,
    LLMOutputError,
    LLMPrivacyError,
    LLMTimeout,
    LLMUnavailable,
    Message,
    Response,
    Tool,
    ToolCall,
)

USER = [Message.user("<app>eldenring.exe</app>")]
CALL = ToolCall(id="call-1", name="remember_verdict", arguments={"app_id": "a", "verdict": "off"})
TOOL = Tool(name="remember_verdict", description="Record a verdict.")
SCHEMA = {"type": "object", "properties": {"minutes": {"type": "integer"}}, "required": ["minutes"]}
HANG = "hang"


def answer(text="", *calls, stop="end", **fields):
    return Response(
        message=Message(role="assistant", content=text, tool_calls=list(calls)),
        stop_reason=stop,
        model="fake-1",
        **fields,
    )


class Fake(BaseBackend):
    """Gives the answers it was handed, in order: a Response, an LLMError to raise, or HANG
    to never answer."""

    name = "fake"

    def __init__(self, *answers, **settings):
        super().__init__(retry_delay_s=0, **settings)
        self.model = "fake-1"
        self.answers = list(answers)
        self.requests = []
        self.timeouts_seen = []

    async def _send(self, request, timeout):
        self.requests.append(request)
        self.timeouts_seen.append(timeout)
        reply = self.answers.pop(0)
        if reply == HANG:
            await asyncio.sleep(3600)
        if isinstance(reply, Exception):
            raise reply
        return reply


# --- types ---


def test_helpers_build_the_usual_messages() -> None:
    assert Message.system("Be brief.") == Message(role="system", content="Be brief.")
    assert Message.user("hi") == Message(role="user", content="hi")
    assert Message.tool_result(CALL, "app is protected", is_error=True) == Message(
        role="tool", content="app is protected", tool_call_id="call-1", is_error=True
    )


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"role": "tool", "content": "saved"}, id="result-without-call-id"),
        pytest.param({"role": "user", "content": "x", "tool_call_id": "c"}, id="user-with-call-id"),
        pytest.param({"role": "user", "content": "x", "is_error": True}, id="user-with-is-error"),
        pytest.param({"role": "user", "content": "x", "tool_calls": [CALL]}, id="user-with-calls"),
        pytest.param({"role": "tool", "tool_call_id": "c", "native": {"x": 1}}, id="tool-native"),
        pytest.param({"role": "robot", "content": "x"}, id="unknown-role"),
        pytest.param({"role": "user", "content": "x", "colour": "red"}, id="unknown-field"),
    ],
)
def test_messages_that_cant_be_sent_are_rejected(fields) -> None:
    with pytest.raises(ValidationError):
        Message(**fields)


NUDGE = ToolCall(id="call-2", name="notify", arguments={"app_id": "a"})
ASKED = Message(role="assistant", tool_calls=[CALL, NUDGE])
SAVED = Message.tool_result(CALL, "saved")
NUDGED = Message.tool_result(NUDGE, "nudged")


def test_each_tool_call_is_answered_before_the_conversation_moves_on() -> None:
    ChatRequest(prompt_version="v1", messages=[*USER, ASKED, NUDGED, SAVED, Message.user("Go on.")])


# The Anthropic API rejects these, so they're rejected for every backend: a conversation that
# passes against replay must pass against the real API too.
@pytest.mark.parametrize(
    ("messages", "complaint"),
    [
        pytest.param([*USER, SAVED], "answers no tool call", id="result-without-a-call"),
        pytest.param([*USER, ASKED, SAVED], "call-2", id="call-left-unanswered"),
        pytest.param(
            [*USER, ASKED, SAVED, Message.user("Go on."), NUDGED], "call-2", id="moved-on-early"
        ),
        pytest.param([*USER, ASKED, SAVED, NUDGED, SAVED], "call-1", id="answered-twice"),
        pytest.param(
            [*USER, ASKED, SAVED, NUDGED, Message(role="assistant", content="Done."), SAVED],
            "call-1",
            id="answers-an-older-turn",
        ),
    ],
)
def test_calls_and_results_that_dont_pair_up_are_rejected(messages, complaint) -> None:
    with pytest.raises(ValidationError, match=complaint):
        ChatRequest(prompt_version="v1", messages=messages)


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"prompt_version": "", "messages": USER}, id="no-prompt-version"),
        pytest.param({"prompt_version": "v1", "messages": []}, id="no-messages"),
    ],
)
def test_a_request_needs_a_prompt_version_and_a_message(fields) -> None:
    with pytest.raises(ValidationError):
        ChatRequest(**fields)


def test_an_answer_comes_from_the_assistant() -> None:
    with pytest.raises(ValidationError):
        Response(message=Message.user("hi"))
    reply = answer("Off-task.", CALL, stop="tool_use")
    assert (reply.text, reply.tool_calls) == ("Off-task.", [CALL])


def test_requests_and_answers_are_values() -> None:
    request = ChatRequest(prompt_version="v1", messages=USER)
    with pytest.raises(ValidationError):
        request.prompt_version = "v2"


# --- replay keys ---


def test_key_is_sha256_of_canonical_json_without_defaults() -> None:
    request = ChatRequest(prompt_version="judge-v1", messages=[Message.user("hi")])
    canonical = json.dumps(
        {"prompt_version": "judge-v1", "messages": [{"role": "user", "content": "hi"}]},
        sort_keys=True,
        separators=(",", ":"),
    )
    assert request.key() == hashlib.sha256(canonical.encode()).hexdigest()


def test_key_ignores_dict_key_order() -> None:
    def request(parameters, arguments):
        tool = Tool(name="t", description="d", parameters=parameters)
        call = ToolCall(id="c", name="t", arguments=arguments)
        asked = Message(role="assistant", tool_calls=[call])
        messages = [*USER, asked, Message.tool_result(call, "done")]
        return ChatRequest(prompt_version="v1", messages=messages, tools=[tool])

    one = request(
        {"type": "object", "properties": {"a": {"type": "string"}, "b": {"type": "integer"}}},
        {"a": "x", "b": 1},
    )
    other = request(
        {"properties": {"b": {"type": "integer"}, "a": {"type": "string"}}, "type": "object"},
        {"b": 1, "a": "x"},
    )
    assert one.key() == other.key()


def test_key_ignores_fields_left_at_their_default() -> None:
    bare = ChatRequest(prompt_version="v1", messages=[Message(role="user", content="hi")])
    spelt_out = ChatRequest(
        prompt_version="v1",
        messages=[Message(role="user", content="hi", tool_calls=[], is_error=False, native={})],
        tools=[],
        output_schema=None,
    )
    assert bare.key() == spelt_out.key()


def test_key_changes_with_anything_the_model_sees() -> None:
    base = {"prompt_version": "v1", "messages": USER}
    variants = [
        base,
        {**base, "prompt_version": "v2"},
        {**base, "messages": [Message.user("<app>steam</app>")]},
        {**base, "messages": [Message.system("Be brief."), *USER]},
        {**base, "tools": [TOOL]},
        {**base, "output_schema": SCHEMA},
    ]
    keys = {ChatRequest(**fields).key() for fields in variants}
    assert len(keys) == len(variants)


# --- the call discipline ---


@pytest.mark.parametrize(
    "leak",
    [
        "https://mail.example.com/inbox?thread=42",
        "https://example.com/page#section-private",
        "write to jane.doe@example.com",
        "api_key=abc123",
        "sk-abcdefghijklmnopqrstuvwxyz",
    ],
)
async def test_private_detail_in_a_user_turn_is_never_sent(leak) -> None:
    fake = Fake(answer("ok"))
    with pytest.raises(LLMPrivacyError) as caught:
        await fake.chat([Message.user(f"<app>{leak}</app>")], prompt_version="v1", kind="judge")
    assert fake.requests == []  # nothing reached the backend
    assert leak not in str(caught.value)  # the error names the turn, not its text
    assert isinstance(caught.value, LLMError)  # callers that fail open on LLMError still do


async def test_private_detail_in_a_tool_result_is_never_sent() -> None:
    fake = Fake(answer("ok"))
    turns = [
        *USER,
        Message(role="assistant", tool_calls=[CALL]),
        Message.tool_result(CALL, "title: Inbox (3) - jane.doe@example.com"),
    ]
    with pytest.raises(LLMPrivacyError):
        await fake.chat(turns, prompt_version="v1", kind="judge")
    assert fake.requests == []


async def test_clean_turns_and_warden_own_system_prompt_pass() -> None:
    fake = Fake(answer("ok"))
    turns = [
        Message.system("See https://warden.example/docs?v=2 for the rules."),  # Warden's text
        Message.user("<app>firefox — https://en.wikipedia.org/wiki/Entropy</app>"),
    ]
    await fake.chat(turns, prompt_version="v1", kind="judge")
    assert len(fake.requests) == 1


async def test_chat_sends_one_request_with_everything_in_it() -> None:
    fake = Fake(answer('{"minutes": 45}'))
    await fake.chat(USER, [TOOL], SCHEMA, prompt_version="v1", kind="chat")
    assert fake.requests == [
        ChatRequest(prompt_version="v1", messages=USER, tools=[TOOL], output_schema=SCHEMA)
    ]


@pytest.mark.parametrize(("kind", "seconds"), [("judge", 10.0), ("chat", 15.0)])
async def test_each_kind_of_call_gets_its_timeout(kind, seconds) -> None:
    fake = Fake(answer("ok"))
    await fake.chat(USER, prompt_version="v1", kind=kind)
    assert fake.timeouts_seen == [seconds]


async def test_timeouts_are_settings() -> None:
    fake = Fake(answer("ok"), answer("ok"), judge_timeout_s=1.5, chat_timeout_s=7.0)
    await fake.chat(USER, prompt_version="v1", kind="judge")
    await fake.chat(USER, prompt_version="v1", kind="chat")
    assert fake.timeouts_seen == [1.5, 7.0]


async def test_a_hung_call_times_out_and_is_retried_once() -> None:
    fake = Fake(HANG, HANG, judge_timeout_s=0.01)
    with pytest.raises(LLMTimeout):
        await fake.chat(USER, prompt_version="v1", kind="judge")
    assert len(fake.requests) == 2


async def test_the_retry_can_succeed() -> None:
    fake = Fake(LLMUnavailable("HTTP 529: overloaded"), answer("ok"))
    reply = await fake.chat(USER, prompt_version="v1", kind="judge")
    assert reply.text == "ok"
    assert len(fake.requests) == 2


@pytest.mark.parametrize("retries", [0, 2])
async def test_retries_is_a_setting(retries) -> None:
    fake = Fake(*[LLMUnavailable("connection refused")] * (retries + 1), retries=retries)
    with pytest.raises(LLMUnavailable):
        await fake.chat(USER, prompt_version="v1", kind="judge")
    assert len(fake.requests) == retries + 1


@pytest.mark.parametrize(
    "error",
    [LLMError("HTTP 400: invalid_request_error"), LLMOutputError("not JSON")],
    ids=["rejected", "unusable"],
)
async def test_errors_a_retry_cant_fix_are_not_retried(error) -> None:
    fake = Fake(error, answer("never reached"))
    with pytest.raises(LLMError) as raised:
        await fake.chat(USER, prompt_version="v1", kind="judge")
    assert raised.value is error
    assert len(fake.requests) == 1


async def test_every_call_logs_its_prompt_version(caplog) -> None:
    caplog.set_level(logging.INFO, logger="warden.llm")
    fake = Fake(LLMUnavailable("connection refused"), answer("ok"), LLMError("HTTP 404"))
    await fake.chat(USER, prompt_version="judge-v7", kind="judge")
    with pytest.raises(LLMError):
        await fake.chat(USER, prompt_version="judge-v8", kind="judge")
    retried, ok, failed = [r for r in caplog.records if r.name == "warden.llm"]
    assert "prompt_version=judge-v7" in retried.getMessage()
    assert "prompt_version=judge-v7" in ok.getMessage()
    assert "prompt_version=judge-v8" in failed.getMessage()
    assert failed.levelno == logging.WARNING
    assert "HTTP 404" in failed.getMessage()


async def test_a_schema_answer_becomes_data() -> None:
    fake = Fake(answer('{"minutes": 45}'))
    reply = await fake.chat(USER, schema=SCHEMA, prompt_version="v1", kind="chat")
    assert reply.data == {"minutes": 45}


async def test_without_a_schema_data_stays_empty() -> None:
    reply = await Fake(answer('{"minutes": 45}')).chat(USER, prompt_version="v1", kind="chat")
    assert reply.data is None


async def test_tool_calls_leave_data_empty_even_with_a_schema() -> None:
    fake = Fake(answer("", CALL, stop="tool_use"))
    reply = await fake.chat(USER, [TOOL], SCHEMA, prompt_version="v1", kind="chat")
    assert reply.tool_calls == [CALL]
    assert reply.data is None


@pytest.mark.parametrize(
    "reply",
    [
        pytest.param(answer("Sure! Here's your profile."), id="not-json"),
        pytest.param(answer('{"minutes": 4', stop="max_tokens"), id="cut-off"),
    ],
)
async def test_a_schema_answer_that_cant_be_used_is_an_output_error(reply) -> None:
    with pytest.raises(LLMOutputError):
        await Fake(reply).chat(USER, schema=SCHEMA, prompt_version="v1", kind="chat")


async def test_a_tool_call_cut_off_by_max_tokens_is_an_output_error() -> None:
    fake = Fake(answer("", CALL, stop="max_tokens"))
    with pytest.raises(LLMOutputError, match="max_tokens"):
        await fake.chat(USER, [TOOL], prompt_version="v1", kind="judge")


async def test_a_refusal_is_an_output_error() -> None:
    with pytest.raises(LLMOutputError, match="declined"):
        await Fake(answer(stop="refusal")).chat(USER, prompt_version="v1", kind="judge")


async def test_latency_is_measured_unless_the_backend_knows_it() -> None:
    measured = await Fake(answer("ok")).chat(USER, prompt_version="v1", kind="chat")
    assert measured.latency_s is not None
    assert 0 <= measured.latency_s < 1
    known = await Fake(answer("ok", latency_s=1.25)).chat(USER, prompt_version="v1", kind="chat")
    assert known.latency_s == 1.25
