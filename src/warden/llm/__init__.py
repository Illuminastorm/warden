"""LLM backends behind one interface (Chunk 11).

``make_backend`` turns the ``[llm]`` settings into a backend; everything else talks to it
through ``Backend.chat`` (see ``warden.llm.base`` for what every call gets)::

    from warden.config import load_config
    from warden.llm import LLMError, Message, make_backend

    async with make_backend(load_config().llm) as llm:
        try:
            answer = await llm.chat(
                [Message.system(prompt), Message.user(f"<app>{app_json}</app>")],
                tools,
                prompt_version="judge-v3",
                kind="judge",
            )
        except LLMError:
            ...  # fail open: log it, take no action against the user

Backends: ``claude-code`` (the default: Claude through ``claude -p`` on the user's own Claude
Code login, no API key; a wake runs the tool loop in Claude Code over MCP, see
``Backend.agent_runner``), ``ollama`` (a local model), ``cloud`` (Claude through the Anthropic
API), ``google`` (Gemini through the Gemini API) and ``replay`` (cassettes only, no network).
``make_backend(config, record=True)`` is record mode: the real backend answers, and each
answer is also written as a cassette.
"""

from pathlib import Path
from typing import Any

from warden.config import LLMConfig
from warden.llm.base import (
    AgentRun,
    AgentRunner,
    Backend,
    BaseBackend,
    CallKind,
    ChatRequest,
    LLMError,
    LLMOutputError,
    LLMPrivacyError,
    LLMTimeout,
    LLMUnavailable,
    Message,
    Response,
    StopReason,
    Tool,
    ToolCall,
    ToolHandler,
)
from warden.llm.claude_code import ClaudeCodeBackend
from warden.llm.cloud import CloudBackend
from warden.llm.google import GoogleBackend
from warden.llm.ollama import OllamaBackend
from warden.llm.replay import (
    CassetteMissing,
    RecordingBackend,
    ReplayBackend,
    ScriptedBackend,
    default_cassette_dir,
)

__all__ = [
    "AgentRun",
    "AgentRunner",
    "Backend",
    "BaseBackend",
    "CallKind",
    "CassetteMissing",
    "ChatRequest",
    "ClaudeCodeBackend",
    "CloudBackend",
    "GoogleBackend",
    "LLMError",
    "LLMOutputError",
    "LLMPrivacyError",
    "LLMTimeout",
    "LLMUnavailable",
    "Message",
    "OllamaBackend",
    "RecordingBackend",
    "ReplayBackend",
    "Response",
    "ScriptedBackend",
    "StopReason",
    "Tool",
    "ToolCall",
    "ToolHandler",
    "make_backend",
]


def make_backend(config: LLMConfig, *, record: bool = False) -> Backend:
    """The backend ``config.backend`` names. With ``record=True`` it runs in record mode,
    writing a cassette per call to ``config.cassette_dir``."""
    cassette_dir = (
        Path(config.cassette_dir).expanduser() if config.cassette_dir else default_cassette_dir()
    )
    settings: dict[str, Any] = {
        "judge_timeout_s": config.judge_timeout_s,
        "chat_timeout_s": config.chat_timeout_s,
        "retries": config.retries,
    }
    if config.backend == "replay":
        if record:
            raise ValueError(
                "record mode needs a real backend: [llm] backend = claude-code, ollama, cloud "
                "or google"
            )
        return ReplayBackend(cassette_dir, **settings)
    backend: Backend
    if config.backend == "claude-code":
        backend = ClaudeCodeBackend(
            model=config.claude_code.model,
            command=config.claude_code.command,
            effort=config.claude_code.effort,
            **settings,
        )
    elif config.backend == "ollama":
        backend = OllamaBackend(
            model=config.ollama.model,
            url=config.ollama.url,
            keep_alive=config.ollama.keep_alive,
            think=config.ollama.think,
            max_tokens=config.max_tokens,
            **settings,
        )
    elif config.backend == "google":
        backend = GoogleBackend(
            model=config.google.model,
            url=config.google.url,
            thinking=config.google.thinking,
            max_tokens=config.max_tokens,
            **settings,
        )
    else:
        backend = CloudBackend(
            model=config.cloud.model,
            url=config.cloud.url,
            effort=config.cloud.effort,
            fallbacks=config.cloud.fallbacks,
            max_tokens=config.max_tokens,
            **settings,
        )
    return RecordingBackend(backend, cassette_dir) if record else backend
