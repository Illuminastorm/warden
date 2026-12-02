"""Record and replay: record mode keeps each answer as a cassette, and replay gives it back
offline, found by what the request holds rather than by file name. A request with no
cassette is an LLMError the caller fails open on. The scripted backend is the fake model
that makes cassettes without a real one."""

import json
import logging
import re

import httpx
import pytest

from warden.llm.base import ChatRequest, LLMError, LLMTimeout, Message, Response, Tool, ToolCall
from warden.llm.replay import (
    CassetteMissing,
    RecordingBackend,
    ReplayBackend,
    ScriptedBackend,
    cassette_name,
    write_cassette,
)

PV = "judge-v1"
QUESTION = [Message.system("Judge the app."), Message.user("<app>eldenring.exe</app>")]
TOOL = Tool(
    name="remember_verdict",
    description="Record a verdict.",
    parameters={
        "type": "object",
        "properties": {"app_id": {"type": "string"}, "verdict": {"type": "string"}},
    },
)
CALL = ToolCall(id="toolu_1", name="remember_verdict", arguments={"app_id": "a", "verdict": "off"})
VERDICT = Response(
    message=Message(role="assistant", tool_calls=[CALL]),
    stop_reason="tool_use",
    model="claude-opus-5-5",
)
SCHEMA = {"type": "object", "properties": {"minutes": {"type": "integer"}}}


def said(text):
    return Response(message=Message(role="assistant", content=text), model="claude-opus-5-5")


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    async def refuse(*args: object, **kwargs: object) -> httpx.Response:
        raise AssertionError("replay must not touch the network")

    monkeypatch.setattr(httpx.AsyncClient, "send", refuse)


async def record(directory, *answers, messages=QUESTION, tools=(TOOL,), schema=None):
    async with RecordingBackend(ScriptedBackend(answers), directory) as recorder:
        return await recorder.chat(messages, tools, schema, prompt_version=PV, kind="judge")


async def replay(directory, messages=QUESTION, tools=(TOOL,), schema=None, prompt_version=PV):
    async with ReplayBackend(directory) as llm:
        return await llm.chat(messages, tools, schema, prompt_version=prompt_version, kind="judge")


async def test_a_recorded_answer_replays_offline(tmp_path, no_network) -> None:
    recorded = await record(tmp_path, VERDICT)
    [cassette] = tmp_path.iterdir()
    assert cassette.name.startswith("judge-v1-")
    assert cassette.suffix == ".json"
    assert await replay(tmp_path) == recorded
    assert recorded.tool_calls == [CALL]


async def test_a_cassette_holds_the_request_and_the_answer(tmp_path) -> None:
    await record(tmp_path, said('{"minutes": 45}'), schema=SCHEMA)
    [cassette] = tmp_path.iterdir()
    stored = json.loads(cassette.read_text())
    assert stored["request"]["prompt_version"] == PV
    assert stored["request"]["messages"][1] == {
        "role": "user",
        "content": "<app>eldenring.exe</app>",
    }
    assert stored["request"]["output_schema"] == SCHEMA
    assert stored["response"]["message"] == {"role": "assistant", "content": '{"minutes": 45}'}
    assert "data" not in stored["response"]  # parsed again on replay, never stored
    assert (await replay(tmp_path, schema=SCHEMA)).data == {"minutes": 45}


async def test_a_hand_written_cassette_is_found_by_what_it_holds(tmp_path) -> None:
    # any file name, keys in any order, defaults left out
    (tmp_path / "game-during-physics.json").write_text(
        json.dumps(
            {
                "response": {
                    "stop_reason": "tool_use",
                    "message": {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "name": "remember_verdict",
                                "id": "toolu_1",
                                "arguments": {"verdict": "off", "app_id": "a"},
                            }
                        ],
                    },
                },
                "request": {
                    "tools": [TOOL.model_dump(mode="json")],
                    "prompt_version": PV,
                    "messages": [
                        {"content": "Judge the app.", "role": "system"},
                        {"role": "user", "content": "<app>eldenring.exe</app>"},
                    ],
                },
            }
        )
    )
    assert (await replay(tmp_path)).tool_calls == [CALL]


async def test_dict_key_order_never_changes_the_key(tmp_path) -> None:
    await record(tmp_path, VERDICT)
    reordered = Tool(
        name=TOOL.name,
        description=TOOL.description,
        parameters={
            "properties": {"verdict": {"type": "string"}, "app_id": {"type": "string"}},
            "type": "object",
        },
    )
    assert (await replay(tmp_path, tools=[reordered])).tool_calls == [CALL]


async def test_a_missing_cassette_is_an_error_to_fail_open_on(tmp_path, no_network) -> None:
    with pytest.raises(CassetteMissing) as raised:
        await replay(tmp_path)
    assert isinstance(raised.value, LLMError)
    assert f"prompt_version={PV}" in str(raised.value)
    assert str(tmp_path) in str(raised.value)


async def test_a_changed_prompt_says_the_prompt_changed(tmp_path) -> None:
    await record(tmp_path, VERDICT)
    with pytest.raises(CassetteMissing, match="re-record"):
        await replay(tmp_path, messages=[QUESTION[0], Message.user("<app>steam</app>")])
    with pytest.raises(CassetteMissing, match="record one"):
        await replay(tmp_path, prompt_version="judge-v2")


async def test_a_missing_cassette_dir_is_just_a_miss(tmp_path) -> None:
    with pytest.raises(CassetteMissing):
        await replay(tmp_path / "never-made")


async def test_a_conversation_replays_turn_by_turn(tmp_path) -> None:
    answers = [VERDICT, said("Recorded: off-task.")]
    async with RecordingBackend(ScriptedBackend(answers), tmp_path) as recorder:
        first = await recorder.chat(QUESTION, [TOOL], prompt_version=PV, kind="judge")
        follow_up = [*QUESTION, first.message, Message.tool_result(CALL, "saved")]
        second = await recorder.chat(follow_up, [TOOL], prompt_version=PV, kind="judge")
    assert len(list(tmp_path.iterdir())) == 2
    async with ReplayBackend(tmp_path) as llm:
        again = await llm.chat(QUESTION, [TOOL], prompt_version=PV, kind="judge")
        follow_up = [*QUESTION, again.message, Message.tool_result(CALL, "saved")]
        assert await llm.chat(follow_up, [TOOL], prompt_version=PV, kind="judge") == second


async def test_replay_sees_cassettes_recorded_after_it_started(tmp_path) -> None:
    async with ReplayBackend(tmp_path) as llm:
        with pytest.raises(CassetteMissing):
            await llm.chat(QUESTION, [TOOL], prompt_version=PV, kind="judge")
        await record(tmp_path, VERDICT)
        answer = await llm.chat(QUESTION, [TOOL], prompt_version=PV, kind="judge")
    assert answer.tool_calls == [CALL]


async def test_replayed_answers_are_copies(tmp_path) -> None:
    await record(tmp_path, VERDICT)
    async with ReplayBackend(tmp_path) as llm:
        first = await llm.chat(QUESTION, [TOOL], prompt_version=PV, kind="judge")
        first.tool_calls[0].arguments["verdict"] = "on"  # a caller scribbling on its answer
        second = await llm.chat(QUESTION, [TOOL], prompt_version=PV, kind="judge")
    assert second.tool_calls == [CALL]


async def test_re_recording_replaces_the_cassette(tmp_path) -> None:
    await record(tmp_path, said("first"))
    await record(tmp_path, said("second"))
    assert len(list(tmp_path.iterdir())) == 1
    assert (await replay(tmp_path)).text == "second"


async def test_a_failed_call_records_nothing(tmp_path) -> None:
    with pytest.raises(LLMError):
        await record(tmp_path, LLMError("HTTP 400: invalid_request_error"))
    assert list(tmp_path.iterdir()) == []


async def test_a_cassette_that_cant_be_written_doesnt_cost_the_answer(tmp_path, caplog) -> None:
    caplog.set_level(logging.WARNING, logger="warden.llm")
    not_a_dir = tmp_path / "cassettes"
    not_a_dir.write_text("")
    assert (await record(not_a_dir, VERDICT)).tool_calls == [CALL]
    assert "not recorded" in caplog.text
    assert f"prompt_version={PV}" in caplog.text


async def test_two_cassettes_answering_the_same_request_differently_is_an_error(tmp_path) -> None:
    await record(tmp_path, said("off-task"))
    [first] = tmp_path.iterdir()
    stored = json.loads(first.read_text())
    stored["response"]["message"]["content"] = "on-task"
    (tmp_path / "copy.json").write_text(json.dumps(stored))
    with pytest.raises(LLMError, match=re.escape("copy.json")):
        await replay(tmp_path)


async def test_a_broken_cassette_file_is_an_error(tmp_path) -> None:
    (tmp_path / "broken.json").write_text("{not json")
    with pytest.raises(LLMError, match=re.escape("broken.json")):
        await replay(tmp_path)


def test_cassette_names_start_with_the_prompt_version() -> None:
    request = ChatRequest(prompt_version="agent/warden v3", messages=QUESTION)
    assert cassette_name(request) == f"agent-warden-v3-{request.key()[:16]}.json"


def test_write_cassette_makes_the_directory(tmp_path) -> None:
    request = ChatRequest(prompt_version=PV, messages=QUESTION)
    path = write_cassette(tmp_path / "a" / "b", request, said("hi"))
    assert path.parent == tmp_path / "a" / "b"
    assert path.read_text().endswith("\n")


async def test_the_scripted_backend_answers_in_order_and_keeps_the_requests() -> None:
    fake = ScriptedBackend([said("one"), said("two")])
    assert (await fake.chat(QUESTION, prompt_version=PV, kind="chat")).text == "one"
    assert (await fake.chat(QUESTION, prompt_version="v2", kind="chat")).text == "two"
    assert [request.prompt_version for request in fake.requests] == [PV, "v2"]
    with pytest.raises(LLMError, match="no more answers"):
        await fake.chat(QUESTION, prompt_version=PV, kind="chat")


async def test_scripted_errors_go_through_the_retry() -> None:
    fake = ScriptedBackend([LLMTimeout("no answer within 3 s"), said("ok")])
    assert (await fake.chat(QUESTION, prompt_version=PV, kind="judge")).text == "ok"
    assert len(fake.requests) == 2
