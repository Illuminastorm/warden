"""Deterministic replay backend keyed by prompt hash (Chunk 11).

A cassette is one recorded call: a JSON file holding the request and the answer::

    {"request": {"prompt_version": "judge-v3", "messages": [...], "tools": [...]},
     "response": {"message": {"role": "assistant", "tool_calls": [...]}, "stop_reason": "tool_use", ...}}

Replay finds a cassette by what it holds, not by its file name. The key is
``ChatRequest.key()``: the sha256 of the request's canonical JSON (prompt_version included,
keys sorted, defaults left out). So a hand-written cassette can have any name, and fields
can come in any order. Record mode names files ``<prompt_version>-<key prefix>.json``.

- **Record mode** (``RecordingBackend``) wraps a real backend. Each answer it gets is written as
  a cassette and then handed back unchanged; recording the same request again replaces the
  file.
- **Replay** (``ReplayBackend``) never touches the network. A request with no cassette raises
  ``CassetteMissing``, an ``LLMError``, so callers fail open just as they would on a timeout.
- ``ScriptedBackend`` is a fake model that gives the answers it was handed. Wrap it in record
  mode to make cassettes without a real model.

Cassettes live in ``$XDG_DATA_HOME/warden/cassettes`` unless ``[llm] cassette_dir`` says
otherwise; tests and evals point at their own directories.
"""

import json
import os
import re
from collections import deque
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from warden.llm.base import (
    AgentRunner,
    Backend,
    BaseBackend,
    CallKind,
    ChatRequest,
    LLMError,
    Response,
    log,
)
from warden.models import WardenModel


class CassetteMissing(LLMError):
    """Replay has no cassette for this request."""


class Cassette(WardenModel):
    request: ChatRequest
    response: Response


def default_cassette_dir() -> Path:
    """``$XDG_DATA_HOME/warden/cassettes``; ``~/.local/share`` stands in when the variable is
    unset, empty or relative, as the XDG base-directory spec says."""
    xdg = Path(os.environ.get("XDG_DATA_HOME", ""))
    base = xdg if xdg.is_absolute() else Path.home() / ".local" / "share"
    return base / "warden" / "cassettes"


def cassette_name(request: ChatRequest) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", request.prompt_version).strip("-.") or "prompt"
    return f"{stem}-{request.key()[:16]}.json"


def write_cassette(directory: Path, request: ChatRequest, response: Response) -> Path:
    """Write one call as a cassette, replacing any earlier recording of the same request."""
    cassette = {
        "request": request.model_dump(mode="json", exclude_defaults=True),
        # data is left out: replay parses the answer again, as a live call would
        "response": response.model_dump(mode="json", exclude_defaults=True, exclude={"data"}),
    }
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / cassette_name(request)
    partial = path.with_name(path.name + ".partial")  # never a half-written cassette
    partial.write_text(json.dumps(cassette, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    partial.replace(path)
    return path


def read_cassettes(directory: Path) -> dict[str, tuple[Path, Cassette]]:
    """Every cassette under ``directory``, by key. A file that isn't a cassette, or two
    cassettes giving different answers to the same request, is an ``LLMError``."""
    found: dict[str, tuple[Path, Cassette]] = {}
    for path in sorted(directory.rglob("*.json")):
        try:
            cassette = Cassette.model_validate_json(path.read_bytes())
        except (OSError, ValidationError) as e:
            raise LLMError(f"replay: {path} is not a cassette: {e}") from e
        key = cassette.request.key()
        if key in found and found[key][1].response != cassette.response:
            raise LLMError(
                f"replay: {found[key][0]} and {path} answer the same request differently"
            )
        found.setdefault(key, (path, cassette))
    return found


class ReplayBackend(BaseBackend):
    """Answers from cassettes alone: no network, the same answer every time."""

    name = "replay"

    def __init__(self, cassette_dir: Path, **settings: Any) -> None:
        super().__init__(**settings)
        self.model = "replay"
        self.cassette_dir = Path(cassette_dir)
        self._cassettes: dict[str, tuple[Path, Cassette]] | None = None

    async def _send(self, request: ChatRequest, timeout: float) -> Response:
        key = request.key()
        if self._cassettes is None or key not in self._cassettes:
            self._cassettes = read_cassettes(self.cassette_dir)  # it may have been recorded since
        if key not in self._cassettes:
            raise CassetteMissing(self._missing(request, key))
        _, cassette = self._cassettes[key]
        return cassette.response.model_copy(deep=True)  # a caller can't change the recording

    def _missing(self, request: ChatRequest, key: str) -> str:
        same_version = sum(
            cassette.request.prompt_version == request.prompt_version
            for _, cassette in (self._cassettes or {}).values()
        )
        if same_version:
            hint = (
                f"{same_version} cassette(s) there have this prompt_version, so the prompt "
                "itself changed: re-record it"
            )
        else:
            hint = "record one with the real backend in record mode"
        return (
            f"replay: no cassette for prompt_version={request.prompt_version} "
            f"(key {key[:16]}) in {self.cassette_dir}; {hint}"
        )


class RecordingBackend(Backend):
    """Record mode: ask the real backend, and keep each answer as a cassette."""

    name = "record"

    def __init__(self, inner: Backend, cassette_dir: Path) -> None:
        self.inner = inner
        self.model = inner.model
        self.cassette_dir = Path(cassette_dir)

    def agent_runner(self) -> AgentRunner | None:
        # A run the agent drives itself has no turns of Warden's to record: it runs live.
        return self.inner.agent_runner()

    async def complete(self, request: ChatRequest, *, kind: CallKind) -> Response:
        response = await self.inner.complete(request, kind=kind)
        try:
            path = write_cassette(self.cassette_dir, request, response)
        except OSError as e:
            # The call itself worked: the caller still gets its answer.
            log.warning(
                "llm call not recorded: prompt_version=%s dir=%s error=%s",
                request.prompt_version,
                self.cassette_dir,
                e,
            )
        else:
            log.info("llm call recorded: prompt_version=%s file=%s", request.prompt_version, path)
        return response

    async def release(self) -> None:
        await self.inner.release()

    async def aclose(self) -> None:
        await self.inner.aclose()


class ScriptedBackend(BaseBackend):
    """A fake model: gives the answers it was handed, in order, and keeps every request.
    An ``LLMError`` in the script is raised in its turn (a retryable one gets retried)."""

    name = "scripted"

    def __init__(self, answers: Iterable[Response | LLMError], **settings: Any) -> None:
        settings.setdefault("retry_delay_s", 0.0)
        super().__init__(**settings)
        self.model = "scripted"
        self.requests: list[ChatRequest] = []
        self._answers = deque(answers)

    async def _send(self, request: ChatRequest, timeout: float) -> Response:
        self.requests.append(request)
        if not self._answers:
            raise LLMError("scripted: no more answers")
        answer = self._answers.popleft()
        if isinstance(answer, LLMError):
            raise answer
        return answer
