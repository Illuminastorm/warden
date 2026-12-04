"""Is the model answering? ``warden.llm.health``: each failure named in a few fixed words, the
state the calls Warden already makes leave behind, and ``watch()`` reporting them without
changing what any call does."""

from collections.abc import Callable
from pathlib import Path

import pytest

from warden.llm import (
    AgentRun,
    ChatRequest,
    FallbackBackend,
    LLMError,
    LLMOutputError,
    LLMPrivacyError,
    LLMTimeout,
    LLMUnavailable,
    Message,
    RecordingBackend,
    Response,
    ScriptedBackend,
    ToolHandler,
)
from warden.llm.health import ModelHealth, backend_names, classify, watch

T0 = 1_796_212_200.0
ASK = [Message.system("Answer."), Message.user("hi")]
USAGE = LLMError("claude-code: Claude AI usage limit reached|1796212200")


def said(text: str = "ok") -> Response:
    return Response(message=Message(role="assistant", content=text), model="scripted")


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> float:
        return self.now


# --- naming a failure ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "cause", "reason"),
    [
        (USAGE, "usage", "Claude Code is out of usage"),
        (LLMError("claude-code: You've hit your limit · resets 3pm"), "usage", None),
        (LLMError("claude-code: 5-hour limit reached ∙ resets 3pm"), "usage", None),
        (LLMError("claude-code: Weekly limit reached"), "usage", None),
        (
            LLMError('claude-code: API Error: 429 {"type":"rate_limit_error"}'),
            "usage",
            "Claude Code is rate-limited",
        ),
        (
            LLMError("claude-code: exit 1: Invalid API key · Please run /login"),
            "login",
            "Claude Code is not logged in",
        ),
        (LLMError("claude-code: Not logged in · Please run /login"), "login", None),
        (
            LLMError("claude-code: OAuth token has expired. Please obtain a new token"),
            "login",
            None,
        ),
        (
            LLMError(
                "claude-code: 'claude' not found: install Claude Code, or set [llm.claude_code]"
            ),
            "missing",
            "Claude Code was not found",
        ),
        (
            LLMUnavailable("claude-code: can't start 'claude': [Errno 13] Permission denied"),
            "missing",
            "Claude Code couldn't be started",
        ),
        (LLMTimeout("claude-code: no answer within 15 s"), "timeout", "Claude Code timed out"),
        (LLMError("claude-code: API Error: Request timed out."), "timeout", None),
        (
            LLMError("claude-code: API Error: Connection error."),
            "unreachable",
            "Claude Code can't be reached",
        ),
        (LLMError("claude-code: API Error: 529 overloaded_error"), "unreachable", None),
        (LLMError("claude-code: exit 2: no output"), "error", "Claude Code gave an error"),
        (LLMError("claude-code: the output isn't a JSON object"), "error", None),
    ],
)
def test_each_claude_code_failure_gets_a_cause_and_a_short_reason(error, cause, reason):
    got_cause, got_reason = classify(error, "claude-code")
    assert got_cause == cause
    if reason is not None:
        assert got_reason == reason


def test_other_backends_are_named_too():
    down = LLMUnavailable("ollama: can't reach http://127.0.0.1:11434: ConnectError('refused')")
    assert classify(down, "ollama") == ("unreachable", "Ollama can't be reached")
    busy = LLMUnavailable('cloud: HTTP 429: {"type":"rate_limit_error"}')
    assert classify(busy, "cloud") == ("usage", "the Anthropic API is rate-limited")
    assert classify(LLMError("x: boom"), "scripted") == ("error", "scripted gave an error")


def test_a_reason_never_repeats_the_errors_own_text():
    """The error can quote what the model was sent (a title, the task): the reason is
    a fixed phrase, never the text."""
    leaky = LLMError("claude-code: exit 1: physics worksheet — Steam — someone@example.com")
    cause, reason = classify(leaky, "claude-code")
    assert (cause, reason) == ("error", "Claude Code gave an error")
    for word in ("physics", "Steam", "example.com", "exit"):
        assert word not in reason


# --- the state -----------------------------------------------------------------------------


def test_unknown_until_the_first_call():
    health = ModelHealth("claude-code", "ollama", clock=Clock())
    assert health.status() == {
        "state": "unknown",
        "since": None,
        "backend": "claude-code",
        "fallback": "ollama",
        "cause": None,
        "reason": None,
        "last_failure": None,
    }


def test_no_answer_is_unavailable_and_one_answer_brings_it_back():
    clock = Clock()
    health = ModelHealth("claude-code", None, clock=clock)
    health.answered("main")
    assert (health.state, health.since) == ("ok", T0)
    clock.now += 60
    health.failed("main", USAGE)
    status = health.status()
    assert (status["state"], status["since"]) == ("unavailable", T0 + 60)
    assert (status["cause"], status["reason"]) == ("usage", "Claude Code is out of usage")
    assert status["last_failure"] == {
        "at": T0 + 60,
        "backend": "claude-code",
        "cause": "usage",
        "reason": "Claude Code is out of usage",
    }
    clock.now += 60
    health.failed("main", LLMTimeout("claude-code: no answer within 15 s"))
    status = health.status()
    assert status["since"] == T0 + 60  # still not answering since the first failure
    assert status["reason"] == "Claude Code timed out"  # the latest reason
    clock.now += 60
    health.answered("main")
    status = health.status()
    assert (status["state"], status["since"], status["reason"]) == ("ok", T0 + 180, None)
    assert status["last_failure"]["at"] == T0 + 120  # kept, for warden doctor


def test_an_unusable_answer_or_a_privacy_refusal_is_not_unavailable():
    health = ModelHealth("claude-code", None, clock=Clock())
    health.failed("main", LLMOutputError("the answer isn't the JSON its schema asked for"))
    assert health.state == "ok"  # the model answered
    health.failed("main", USAGE)
    health.failed("main", LLMPrivacyError("message 1 (user) holds a URL query; not sent"))
    assert health.state == "unavailable"  # no model was asked: nothing learnt
    assert health.reason == "Claude Code is out of usage"


def test_a_run_warden_stopped_says_nothing_about_the_model():
    health = ModelHealth("claude-code", None, clock=Clock())
    health.answered("main")
    health.failed("main", LLMError("claude-code: stopped by Warden (the session ended)"))
    assert health.state == "ok" and health.last_failure is None


def test_the_fallback_answering_for_the_main_backend():
    clock = Clock()
    health = ModelHealth("claude-code", "ollama", clock=clock)
    health.answered("main")
    clock.now += 10
    health.failed("main", USAGE)
    assert health.state == "ok"  # the fallback is being asked: its answer decides
    health.answered("fallback")
    status = health.status()
    assert (status["state"], status["since"]) == ("fallback", T0 + 10)
    assert status["reason"] == "Claude Code is out of usage"  # why the fallback answers
    clock.now += 10
    health.failed("main", USAGE)
    health.failed("fallback", LLMOutputError("declined"))  # qwen answered, unusably
    assert health.state == "fallback"
    clock.now += 10
    health.failed("main", USAGE)
    health.failed("fallback", LLMUnavailable("ollama: can't reach http://127.0.0.1:11434"))
    status = health.status()
    assert (status["state"], status["since"]) == ("unavailable", T0 + 30)
    assert status["reason"] == "Claude Code is out of usage"  # the main backend's
    assert status["last_failure"]["backend"] == "ollama"
    assert status["last_failure"]["reason"] == "Ollama can't be reached"
    clock.now += 10
    health.answered("main")
    assert (health.state, health.reason) == ("ok", None)


def test_the_fallback_is_only_ever_a_stand_in():
    """An answer from the fallback with no failure of the main backend on record (Warden
    stopped the main one's run) isn't the fallback standing in."""
    health = ModelHealth("claude-code", "ollama", clock=Clock())
    health.answered("main")
    health.failed("main", LLMError("claude-code: stopped by Warden (the session ended)"))
    health.answered("fallback")
    assert health.state == "ok"


def test_a_callers_deadline_with_no_answer():
    clock = Clock()
    health = ModelHealth("claude-code", "ollama", clock=clock)
    health.timed_out()  # Claude Code hung: the fallback is only asked after an error
    assert (health.state, health.cause, health.reason) == (
        "unavailable",
        "timeout",
        "Claude Code timed out",
    )
    health.answered("main")
    health.failed("main", USAGE)
    health.timed_out()  # ...and here qwen was being asked when the deadline passed
    status = health.status()
    assert (status["state"], status["reason"]) == ("unavailable", "Claude Code is out of usage")
    assert status["last_failure"]["backend"] == "ollama"
    assert status["last_failure"]["reason"] == "Ollama timed out"


def test_reset_forgets_the_state_but_keeps_the_last_failure():
    health = ModelHealth("claude-code", None, clock=Clock())
    health.failed("main", USAGE)
    health.reset()
    status = health.status()
    assert (status["state"], status["since"], status["reason"]) == ("unknown", None, None)
    assert status["last_failure"]["reason"] == "Claude Code is out of usage"


# --- watch(): every call reports, and nothing else changes ---------------------------------


class Named(ScriptedBackend):
    def __init__(self, name: str, answers, model: str = "m") -> None:
        super().__init__(answers, retries=0)
        self.name = name  # type: ignore[misc]
        self.model = model
        self.released = 0

    async def release(self) -> None:
        self.released += 1


def test_backend_names():
    claude, qwen = Named("claude-code", []), Named("ollama", [])
    assert backend_names(None) == (None, None)
    assert backend_names(claude) == ("claude-code", None)
    assert backend_names(FallbackBackend(claude, qwen)) == ("claude-code", "ollama")
    recorded = RecordingBackend(FallbackBackend(claude, qwen), Path("/nonexistent"))
    assert backend_names(recorded) == ("claude-code", "ollama")


async def test_a_watched_backend_answers_and_fails_as_before():
    health = ModelHealth("claude-code", None, clock=Clock())
    inner = Named("claude-code", [said("hello"), USAGE], model="haiku")
    llm = watch(inner, health)
    assert (llm.name, llm.model) == ("claude-code", "haiku")
    answer = await llm.chat(ASK, prompt_version="t", kind="chat")
    assert answer.text == "hello" and health.state == "ok"
    with pytest.raises(LLMError) as caught:
        await llm.chat(ASK, prompt_version="t", kind="chat")
    assert caught.value is USAGE  # the very error: the caller fails open as before
    assert health.state == "unavailable"
    await llm.release()
    assert inner.released == 1


async def test_a_privacy_refusal_through_a_watched_backend_changes_nothing():
    health = ModelHealth("claude-code", None, clock=Clock())
    llm = watch(Named("claude-code", [said()]), health)
    with pytest.raises(LLMPrivacyError):
        await llm.chat(
            [Message.user("see https://example.com/?q=secret")], prompt_version="t", kind="chat"
        )
    assert health.state == "unknown"


async def test_a_watched_fallback_says_which_one_answered():
    health = ModelHealth("claude-code", "ollama", clock=Clock())
    claude = Named("claude-code", [USAGE, USAGE, said("back")])
    qwen = Named("ollama", [said("qwen here"), LLMUnavailable("ollama: can't reach it")])
    llm = watch(FallbackBackend(claude, qwen), health)
    assert isinstance(llm, FallbackBackend)
    assert (await llm.chat(ASK, prompt_version="t", kind="chat")).text == "qwen here"
    assert (health.state, health.reason) == ("fallback", "Claude Code is out of usage")
    with pytest.raises(LLMUnavailable):
        await llm.chat(ASK, prompt_version="t", kind="chat")
    assert health.state == "unavailable"
    assert (await llm.chat(ASK, prompt_version="t", kind="chat")).text == "back"
    assert health.state == "ok"
    await llm.release()
    assert (claude.released, qwen.released) == (1, 1)


async def test_recording_still_records_and_is_watched(tmp_path):
    health = ModelHealth("claude-code", None, clock=Clock())
    llm = watch(RecordingBackend(Named("claude-code", [said()]), tmp_path), health)
    assert isinstance(llm, RecordingBackend)
    await llm.chat(ASK, prompt_version="t", kind="chat")
    assert health.state == "ok"
    assert list(tmp_path.iterdir())  # the cassette


class Runner(Named):
    """A backend that runs a whole tool loop itself, as Claude Code does."""

    def __init__(self, name: str, *, calls: int = 0, error: LLMError | None = None) -> None:
        super().__init__(name, [])
        self.calls, self.error = calls, error

    def agent_runner(self):
        return self

    async def run_agent(
        self, request: ChatRequest, tool: ToolHandler, done: Callable[[], bool]
    ) -> AgentRun:
        for _ in range(self.calls):
            tool("list_apps", {})
        if self.error is not None:
            raise self.error
        return AgentRun(model="haiku", latency_s=0.1)


def request() -> ChatRequest:
    return ChatRequest(prompt_version="t", messages=ASK)


async def test_a_run_the_agent_drives_itself_reports_too():
    health = ModelHealth("claude-code", None, clock=Clock())
    seen: list[str] = []

    def tool(name: str, arguments: dict) -> tuple[str, bool]:
        seen.append(name)
        return "[]", False

    runner = watch(Runner("claude-code", calls=2), health).agent_runner()
    assert runner is not None
    run = await runner.run_agent(request(), tool, lambda: False)
    assert run.model == "haiku" and seen == ["list_apps", "list_apps"]  # every call went through
    assert health.state == "ok"
    runner = watch(Runner("claude-code", error=USAGE), health).agent_runner()
    assert runner is not None
    with pytest.raises(LLMError):
        await runner.run_agent(request(), tool, lambda: False)
    assert health.state == "unavailable"


async def test_a_wake_claude_code_cant_run_is_the_fallback_answering():
    health = ModelHealth("claude-code", "ollama", clock=Clock())
    qwen = Named("ollama", [said("Done.")])
    llm = watch(FallbackBackend(Runner("claude-code", error=USAGE), qwen), health)
    runner = llm.agent_runner()
    assert runner is not None
    await runner.run_agent(request(), lambda name, args: ("[]", False), lambda: False)
    assert (health.state, health.reason) == ("fallback", "Claude Code is out of usage")


def test_a_backend_without_a_runner_still_has_none():
    health = ModelHealth("scripted", None, clock=Clock())
    assert watch(Named("scripted", []), health).agent_runner() is None
