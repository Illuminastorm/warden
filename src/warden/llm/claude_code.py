"""Claude through the Claude Code CLI (``claude -p``), on the user's own Claude login.

For a machine that can't run a local model, and a user with no API budget: every call
starts ``claude -p``, which uses the account Claude Code is logged in to, so there is no API
key and no bill. The default is ``haiku`` at ``low`` effort: a judge wake took 2.3 s (p50) in
the live run of 2026-12-03.

Two ways in:

- ``chat`` (the override desk, the task profile, the eval's persona): one ``claude -p`` per
  call. A JSON answer uses ``--json-schema``. A conversation goes in as one prompt, each turn
  inside ``<turn role="...">`` tags; the user's text is already escaped, so it can't close
  a turn.
- ``run_agent`` (a judge wake, ``Backend.agent_runner``): one ``claude -p`` per wake, with
  ``python -m warden.mcp`` as its only MCP server. Claude Code runs the tool loop; each call
  comes back over a Unix socket to the harness, which answers, refuses or counts it as for
  any other backend. The run is stopped as soon as the harness has what it needs.

Each run is locked down:

- No built-in tools (``--tools ""``), and no MCP server but Warden's (``--strict-mcp-config``).
- No user or project settings, hooks, skills or plugins: ``--setting-sources project``,
  run from an empty private directory, and ``--disable-slash-commands``.
- Warden's system prompt in place of Claude Code's (``--system-prompt``), and no saved
  session.
- The prompt goes in on stdin, not in argv.
- ``ANTHROPIC_API_KEY`` and ``ANTHROPIC_AUTH_TOKEN`` are taken out of its environment, so
  it can't switch to a paid key.
"""

import asyncio
import contextlib
import json
import os
import shutil
import signal
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from warden.llm.base import (
    AgentRun,
    BaseBackend,
    ChatRequest,
    LLMError,
    LLMUnavailable,
    Message,
    Response,
    ToolHandler,
)

SERVER = "warden"  # the MCP server's name: Claude Code calls its tools mcp__warden__<name>
CREDENTIAL_ENVS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
QUIET_ENV = {"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}  # no updater or telemetry
DEFAULT_SYSTEM = "Answer the user."
_ESCAPES = {ord("<"): "\\u003c", ord(">"): "\\u003e"}


def default_workdir() -> Path:
    """Where ``claude -p`` runs: an empty private directory under ``$XDG_RUNTIME_DIR``."""
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    base = (
        Path(runtime) / "warden"
        if runtime
        else Path(tempfile.gettempdir()) / f"warden-{os.getuid()}"
    )
    return base / "claude-code"


class ClaudeCodeBackend(BaseBackend):
    name = "claude-code"

    def __init__(
        self,
        *,
        model: str = "haiku",
        command: str = "claude",
        effort: str = "low",
        workdir: Path | None = None,
        **settings: Any,
    ) -> None:
        super().__init__(**settings)
        self.model = model
        self.command = command
        self.effort = effort
        self.workdir = default_workdir() if workdir is None else Path(workdir)
        self._live: set[asyncio.subprocess.Process] = set()  # runs not finished yet
        self._stopped: set[int] = set()  # pids release() stopped

    def agent_runner(self) -> "ClaudeCodeBackend":
        return self

    async def release(self) -> None:
        """Stop every ``claude`` run still going (each with its MCP server), and remove the
        work directory and the wakes' sockets: once Warden stops, nothing of it keeps
        talking to Claude."""
        for proc in list(self._live):
            self._stopped.add(proc.pid)
            _stop(proc)
        for proc in list(self._live):
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), 2.0)
        shutil.rmtree(self.workdir, ignore_errors=True)

    # --- chat: one claude -p per call ---------------------------------------------------------

    async def _send(self, request: ChatRequest, timeout: float) -> Response:
        if request.tools:
            raise LLMError("claude-code: tools run through MCP in a wake (run_agent), not chat")
        system, prompt = render(request.messages)
        args = self.args(system, schema=request.output_schema)
        out, _ = await self._run(args, prompt)
        assert out is not None
        if request.output_schema is not None and "structured_output" in out:
            content = json.dumps(out["structured_output"], ensure_ascii=False)
        else:
            content = str(out.get("result") or "")
        tokens_in, tokens_out = _tokens(out)
        return Response(
            message=Message(role="assistant", content=content),
            stop_reason="end",
            model=_model(out, self.model),
            input_tokens=tokens_in,
            output_tokens=tokens_out,
        )

    # --- a wake: one claude -p, tools over MCP ------------------------------------------------

    async def run_agent(
        self, request: ChatRequest, tool: ToolHandler, done: Callable[[], bool]
    ) -> AgentRun:
        system, prompt = render(request.messages)
        listed = [
            {"name": t.name, "description": t.description, "inputSchema": t.parameters}
            for t in request.tools
        ]
        finished = asyncio.Event()

        async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                ask = json.loads(await reader.readline())
                op = ask.get("op") if isinstance(ask, dict) else None
                called = False
                if op == "list":
                    reply: dict[str, Any] = {"tools": listed}
                elif (
                    op == "call"
                    and isinstance(ask.get("name"), str)
                    and isinstance(ask.get("arguments"), dict)
                ):
                    text, is_error = tool(ask["name"], ask["arguments"])
                    reply, called = {"text": text, "is_error": is_error}, True
                else:
                    reply = {"text": "refused: not a request Warden understands", "is_error": True}
                writer.write(json.dumps(reply, ensure_ascii=False).encode() + b"\n")
                await writer.drain()
                if called and done():
                    finished.set()
            except (ValueError, OSError, asyncio.IncompleteReadError):
                pass  # a broken connection: the MCP server reports it as a failed call
            finally:
                writer.close()

        self.workdir.mkdir(parents=True, mode=0o700, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix="wake-",
            dir=self.workdir,
            ignore_cleanup_errors=True,  # release() may get there first
        ) as private:
            path = os.path.join(private, "tools.sock")
            server = await asyncio.start_unix_server(answer, path)
            try:
                mcp = {
                    "mcpServers": {
                        SERVER: {
                            "command": sys.executable,
                            "args": ["-m", "warden.mcp", "--socket", path],
                        }
                    }
                }
                started = time.monotonic()
                out, early = await self._run(self.args(system, mcp=mcp), prompt, finished)
                latency = round(time.monotonic() - started, 3)
            finally:
                server.close()
                await server.wait_closed()
        if out is None:
            return AgentRun(model=self.model, latency_s=latency, stopped_early=early)
        tokens_in, tokens_out = _tokens(out)
        return AgentRun(
            model=_model(out, self.model),
            latency_s=latency,
            input_tokens=tokens_in,
            output_tokens=tokens_out,
        )

    # --- the process --------------------------------------------------------------------------

    def args(
        self,
        system: str,
        *,
        schema: dict[str, Any] | None = None,
        mcp: dict[str, Any] | None = None,
    ) -> list[str]:
        """The ``claude`` command line; the prompt itself goes in on stdin."""
        args = [
            self.command,
            "-p",
            "--model",
            self.model,
            "--output-format",
            "json",
            "--tools",
            "",
            "--strict-mcp-config",
            "--setting-sources",
            "project",
            "--disable-slash-commands",
            "--no-session-persistence",
            "--system-prompt",
            system or DEFAULT_SYSTEM,
        ]
        if self.effort:
            args += ["--effort", self.effort]
        if schema is not None:
            args += ["--json-schema", json.dumps(schema)]
        if mcp is not None:
            args += ["--mcp-config", json.dumps(mcp), "--allowedTools", f"mcp__{SERVER}"]
        return args

    async def _run(
        self, args: list[str], prompt: str, finished: asyncio.Event | None = None
    ) -> tuple[dict[str, Any] | None, bool]:
        """Run ``claude`` to the end: (its JSON result, False). If ``finished`` is set first,
        stop it there: (None, True)."""
        self.workdir.mkdir(parents=True, mode=0o700, exist_ok=True)
        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self.workdir,
                env=environment(),
                start_new_session=True,  # its own process group: stopping it stops the MCP server too
            )
        except FileNotFoundError as e:
            raise LLMError(
                f"claude-code: {self.command!r} not found: install Claude Code, or set "
                "[llm.claude_code] command to its full path"
            ) from e
        except OSError as e:
            raise LLMUnavailable(f"claude-code: can't start {self.command!r}: {e}") from e
        self._live.add(proc)
        talk = asyncio.ensure_future(proc.communicate(prompt.encode()))
        stop = asyncio.ensure_future(finished.wait()) if finished is not None else None
        try:
            await asyncio.wait(
                [t for t in (talk, stop) if t is not None], return_when=asyncio.FIRST_COMPLETED
            )
            if not talk.done():
                return None, True
            stdout, stderr = talk.result()
        finally:
            _stop(proc)
            for task in (talk, stop):
                if task is not None and not task.done():
                    task.cancel()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), 2.0)
            self._live.discard(proc)
        if proc.pid in self._stopped:
            self._stopped.discard(proc.pid)
            raise LLMError("claude-code: stopped by Warden (the session ended or Warden stopped)")
        return parse(stdout, stderr, proc.returncode), False


def render(messages: Sequence[Message]) -> tuple[str, str]:
    """(the system prompt, the prompt): the leading system messages, then the rest. One user
    message is the prompt as it is; a longer conversation becomes ``<turn>`` blocks."""
    rest = list(messages)
    system: list[str] = []
    while rest and rest[0].role == "system":
        system.append(rest.pop(0).content)
    if len(rest) == 1 and rest[0].role == "user":
        return "\n\n".join(system), rest[0].content
    turns = []
    for message in rest:
        role = "warden" if message.role == "system" else message.role
        # The model's own turns are escaped too, so nothing it wrote can close a turn.
        text = message.content.translate(_ESCAPES) if role == "assistant" else message.content
        turns.append(f'<turn role="{role}">\n{text}\n</turn>')
    preface = "The conversation so far, oldest first. Answer its last user turn."
    return "\n\n".join(system), "\n\n".join([preface, *turns])


def environment() -> dict[str, str]:
    """Warden's environment for ``claude``, without an API key it could bill."""
    env = {k: v for k, v in os.environ.items() if k not in CREDENTIAL_ENVS}
    return {**env, **QUIET_ENV}


def parse(stdout: bytes, stderr: bytes, returncode: int | None) -> dict[str, Any]:
    """The JSON ``claude -p --output-format json`` prints, or an ``LLMError``."""
    try:
        out = json.loads(stdout)
    except ValueError:
        detail = (stderr or stdout).decode(errors="replace").strip()[:200]
        raise LLMError(f"claude-code: exit {returncode}: {detail or 'no output'}") from None
    if not isinstance(out, dict):
        raise LLMError("claude-code: the output isn't a JSON object")
    if out.get("is_error"):
        detail = str(out.get("result") or out.get("subtype") or "error").strip()[:200]
        raise LLMError(f"claude-code: {detail}")
    return out


def _stop(proc: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)


def _tokens(out: dict[str, Any]) -> tuple[int | None, int | None]:
    usage = out.get("usage")
    if not isinstance(usage, dict):
        return None, None
    fields = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    sent = [n for n in (usage.get(k) for k in fields) if isinstance(n, int)]
    tokens_in = sum(sent) if sent else None  # everything the model read, cached or not
    tokens_out = usage.get("output_tokens")
    return tokens_in, tokens_out if isinstance(tokens_out, int) else None


def _model(out: dict[str, Any], asked: str) -> str:
    """The model that did most of the answering (Claude Code may use another for chores)."""
    usage = out.get("modelUsage")
    if not isinstance(usage, dict) or not usage:
        return asked
    return max(
        usage,
        key=lambda m: (usage[m] or {}).get("outputTokens", 0) if isinstance(usage[m], dict) else 0,
    )
