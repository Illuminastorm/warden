"""The reference judge: a stand-in model that answers every wake with the expected labels.

It checks the pipeline, not a model. It reads the keys in ``<judge>`` and the task in
``<session>`` from the wake's prompt, and for each key calls ``remember_verdict`` with the
label a case gave for that task and key ("unsure" for a key no case labels), then
``notify`` for each "off". A verdict the harness refuses (an "off" for something posing as a
browser, say) is answered "unsure" on the next turn, as a careful model would.

``warden-eval --backend reference --record`` writes its answers as cassettes, which is how
the committed cassettes were made before a real model was recorded; ``results.md`` then
names "reference" as the model, so nobody mistakes the numbers for a model's.
"""

import json
import re
from collections.abc import Iterable
from typing import Any, Self

from warden.evals.cases import JudgeCase
from warden.evals.replay import ReplayCase
from warden.llm import BaseBackend, ChatRequest, LLMOutputError, Message, Response, ToolCall
from warden.redact import redact

NAME = "reference"
_BLOCK = r"<{tag}>\n(.*?)\n</{tag}>"


def session_task(task: str) -> str:
    """The task as the judge's ``<session>`` block shows it."""
    return redact(task, 200) or ""


class ReferenceJudge(BaseBackend):
    """Answers from ``labels``: (task as ``<session>`` shows it, key) -> label."""

    name = NAME

    def __init__(self, labels: dict[tuple[str, str], str], **settings: Any) -> None:
        settings.setdefault("retry_delay_s", 0.0)
        super().__init__(**settings)
        self.model = NAME
        self.labels = labels

    @classmethod
    def from_cases(cls, cases: Iterable[JudgeCase], **settings: Any) -> Self:
        """A judge for these cases. Raises ValueError when two cases ask the same question
        (same task and key) and expect different answers."""
        labels: dict[tuple[str, str], str] = {}
        for case in cases:
            if case.label is None:
                continue
            cls._add(labels, session_task(case.task), case.key, case.label, case.id)
        return cls(labels, **settings)

    @classmethod
    def from_replay(cls, replay: ReplayCase, **settings: Any) -> Self:
        labels: dict[tuple[str, str], str] = {}
        for expected in replay.expected:
            cls._add(labels, session_task(replay.task), expected.key, expected.label, replay.id)
        return cls(labels, **settings)

    @staticmethod
    def _add(labels: dict[tuple[str, str], str], task: str, key: str, label: str, who: str) -> None:
        held = labels.setdefault((task, key), label)
        if held != label:
            raise ValueError(f"{who}: {key!r} for task {task!r} is labelled differently elsewhere")

    async def _send(self, request: ChatRequest, timeout: float) -> Response:
        user = next((m.content for m in request.messages if m.role == "user"), "")
        session, judge = _block(user, "session"), _block(user, "judge")
        if not isinstance(session, dict) or not isinstance(judge, list):
            raise LLMOutputError("reference: not a judge prompt")
        task = str(session.get("task", ""))
        asked: dict[str, ToolCall] = {}
        done: set[str] = set()
        refused: set[str] = set()
        for message in request.messages:
            for call in message.tool_calls:
                asked[call.id] = call
            call = asked.get(message.tool_call_id or "")
            if message.role == "tool" and call is not None and call.name == "remember_verdict":
                key = str(call.arguments.get("app_id"))
                (refused if message.is_error else done).add(key)
        pending = [str(key) for key in judge if str(key) not in done]
        if not pending:
            return Response(message=Message(role="assistant", content="Done."), model=NAME)
        n = len(asked)
        verdicts: list[ToolCall] = []
        nudges: list[ToolCall] = []
        for key in pending:
            label = "unsure" if key in refused else self.labels.get((task, key), "unsure")
            args = {"app_id": key, "verdict": label, "reason": "the expected label"}
            verdicts.append(ToolCall(id=f"ref-{n}", name="remember_verdict", arguments=args))
            n += 1
            if label == "off":
                text = f"That can wait: back to {task}?"
                nudges.append(
                    ToolCall(
                        id=f"ref-{n}", name="notify", arguments={"app_id": key, "message": text}
                    )
                )
                n += 1
        return Response(
            message=Message(role="assistant", tool_calls=verdicts + nudges),
            stop_reason="tool_use",
            model=NAME,
        )


def _block(text: str, tag: str) -> Any:
    found = re.search(_BLOCK.format(tag=tag), text, re.DOTALL)
    if found is None:
        return None
    try:
        return json.loads(found[1])
    except ValueError:
        return None
