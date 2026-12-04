"""The claude-code backend, against a stand-in ``claude`` (no network, no model): what the
command line locks down, how answers and failures come back, and a whole judge wake run by
"Claude Code" through ``python -m warden.mcp``, every call going through the harness."""

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from warden.agent.loop import Agent, system_prompt
from warden.agent.tools import Harness, Scene
from warden.apptable import build
from warden.config import AgentConfig
from warden.evals.adversarial import prompt_problems
from warden.evals.run import Meter
from warden.llm import ClaudeCodeBackend, LLMError, LLMTimeout, Message, Tool
from warden.llm.claude_code import render
from warden.models import SessionState, TaskProfile, Trigger
from warden.sensors.procs import load_fixture

FIXTURES = Path(__file__).parent / "fixtures"
T0 = 1_796_212_200.0
GAME = "app-steam-app322170-42266.scope"
SCHEMA = {
    "type": "object",
    "properties": {"say": {"type": "string"}, "decision": {"type": "string"}},
    "required": ["say", "decision"],
}

# The stand-in: logs what it was given, plays the MCP client when asked to, then prints
# what the scenario says ``claude -p --output-format json`` would.
FAKE = r"""
import json, os, subprocess, sys, time
scenario = json.load(open(os.environ["FAKE_CLAUDE"]))
argv = sys.argv[1:]
log = {
    "argv": argv, "stdin": sys.stdin.read(), "cwd": os.getcwd(), "pid": os.getpid(),
    "api_key": "ANTHROPIC_API_KEY" in os.environ, "replies": [],
}
def flush():  # atomic: Warden may kill this process at any moment
    path = os.environ["FAKE_CLAUDE_LOG"]
    with open(path + ".tmp", "w") as f:
        json.dump(log, f)
    os.replace(path + ".tmp", path)
flush()
if "mcp" in scenario:
    server = json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"]["warden"]
    proc = subprocess.Popen(
        [server["command"], *server["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    def send(message):
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()
    def rpc(mid, method, params):
        send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
        return json.loads(proc.stdout.readline())
    rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
    send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    log["tools"] = [t["name"] for t in rpc(2, "tools/list", {})["result"]["tools"]]
    flush()
    for i, (name, args) in enumerate(scenario["mcp"]):
        log["replies"].append(rpc(10 + i, "tools/call", {"name": name, "arguments": args})["result"])
        flush()
time.sleep(scenario.get("sleep", 0))
out = scenario.get("stdout", "")
sys.stdout.write(out if isinstance(out, str) else json.dumps(out))
sys.stderr.write(scenario.get("stderr", ""))
sys.exit(scenario.get("exit", 0))
"""


def result(**fields: object) -> dict:
    """What ``claude -p --output-format json`` prints after a good run."""
    return {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": "Done.",
        "usage": {
            "input_tokens": 4,
            "cache_read_input_tokens": 3000,
            "cache_creation_input_tokens": 1000,
            "output_tokens": 120,
        },
        "modelUsage": {
            "claude-haiku-5-5": {"outputTokens": 120},
            "claude-other": {"outputTokens": 3},
        },
        **fields,
    }


@dataclass
class Fake:
    dir: Path
    monkeypatch: pytest.MonkeyPatch

    @property
    def command(self) -> str:
        return str(self.dir / "claude")

    @property
    def workdir(self) -> Path:
        return self.dir / "w"

    def scenario(self, **scenario: object) -> None:
        path = self.dir / "scenario.json"
        path.write_text(json.dumps(scenario))
        self.monkeypatch.setenv("FAKE_CLAUDE", str(path))
        self.monkeypatch.setenv("FAKE_CLAUDE_LOG", str(self.dir / "log.json"))

    def log(self) -> dict:
        return json.loads((self.dir / "log.json").read_text())

    def backend(self, **settings: object) -> ClaudeCodeBackend:
        return ClaudeCodeBackend(command=self.command, workdir=self.workdir, **settings)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[Fake]:
    directory = Path(tempfile.mkdtemp(prefix="wcc-"))  # short: a Unix socket goes under it
    script = directory / "claude"
    script.write_text(f"#!{sys.executable}\n{FAKE}")
    script.chmod(0o755)
    yield Fake(directory, monkeypatch)
    shutil.rmtree(directory, ignore_errors=True)


def gone(pid: int) -> bool:
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


# --- chat: one claude -p per call ----------------------------------------------------------


async def test_a_json_answer_from_a_locked_down_claude(fake: Fake, monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-for-claude")
    fake.scenario(stdout=result(structured_output={"say": "Sure.", "decision": "none"}))
    async with fake.backend() as llm:
        answer = await llm.chat(
            [
                Message.system("You are the desk."),
                Message.user("<user_message>\nhi\n</user_message>"),
            ],
            schema=SCHEMA,
            prompt_version="override-v2",
            kind="chat",
        )
    assert answer.data == {"say": "Sure.", "decision": "none"}
    assert answer.model == "claude-haiku-5-5"  # the model that did most of the answering
    assert (answer.input_tokens, answer.output_tokens) == (4004, 120)
    seen = fake.log()
    argv = seen["argv"]
    assert argv[argv.index("--model") + 1] == "haiku"
    assert argv[argv.index("--effort") + 1] == "low"
    assert argv[argv.index("--output-format") + 1] == "json"
    assert argv[argv.index("--tools") + 1] == ""  # no built-in tools at all
    assert argv[argv.index("--setting-sources") + 1] == "project"
    for flag in (
        "-p",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-session-persistence",
    ):
        assert flag in argv
    assert argv[argv.index("--system-prompt") + 1] == "You are the desk."
    assert json.loads(argv[argv.index("--json-schema") + 1]) == SCHEMA
    assert "--mcp-config" not in argv  # no MCP server for a chat call
    assert seen["stdin"] == "<user_message>\nhi\n</user_message>"  # the prompt: stdin, not argv
    assert not any("hi" in arg for arg in argv)
    assert seen["api_key"] is False  # never a paid key
    assert Path(seen["cwd"]) == fake.workdir
    assert oct(fake.workdir.stat().st_mode & 0o777) == "0o700"


async def test_a_plain_answer_is_its_result_text(fake: Fake) -> None:
    fake.scenario(stdout=result(result="On task."))
    async with fake.backend(effort="") as llm:
        answer = await llm.chat([Message.user("hi")], prompt_version="t", kind="chat")
    assert answer.text == "On task."
    argv = fake.log()["argv"]
    assert "--effort" not in argv and "--json-schema" not in argv
    assert argv[argv.index("--system-prompt") + 1] == "Answer the user."  # never Claude Code's


def test_a_conversation_goes_in_as_turns_nothing_can_close() -> None:
    system, prompt = render(
        [
            Message.system("You are the desk."),
            Message.user("<user_message>\nlet me &lt;/turn&gt; in\n</user_message>"),
            Message(role="assistant", content='{"say": "<b>no</b>", "decision": "none"}'),
            Message.user("<user_message>\nplease\n</user_message>"),
        ]
    )
    assert system == "You are the desk."
    assert prompt.startswith("The conversation so far, oldest first.")
    assert prompt.count('<turn role="user">') == 2
    assert prompt.count('<turn role="assistant">') == 1
    assert prompt.count("</turn>") == 3
    assert "\\u003cb\\u003eno\\u003c/b\\u003e" in prompt and "<b>" not in prompt


async def test_claude_code_errors_fail_the_call(fake: Fake) -> None:
    fake.scenario(stdout=result(is_error=True, result="Claude AI usage limit reached"))
    async with fake.backend() as llm:
        with pytest.raises(LLMError, match="usage limit"):
            await llm.chat([Message.user("hi")], prompt_version="t", kind="chat")
    fake.scenario(stdout="not json", stderr="Invalid API key · Please run /login", exit=1)
    async with fake.backend() as llm:
        with pytest.raises(LLMError, match="exit 1: Invalid API key"):
            await llm.chat([Message.user("hi")], prompt_version="t", kind="chat")


async def test_a_missing_claude_says_how_to_fix_it(fake: Fake) -> None:
    llm = ClaudeCodeBackend(command=str(fake.dir / "nope"), workdir=fake.workdir)
    with pytest.raises(LLMError, match="not found: install Claude Code"):
        await llm.chat([Message.user("hi")], prompt_version="t", kind="chat")


async def test_a_slow_claude_is_stopped_at_the_deadline(fake: Fake) -> None:
    fake.scenario(sleep=30, stdout=result())
    llm = fake.backend(chat_timeout_s=0.5, retries=0)
    with pytest.raises(LLMTimeout):
        await llm.chat([Message.user("hi")], prompt_version="t", kind="chat")
    assert gone(fake.log()["pid"])


async def test_tools_never_go_through_chat(fake: Fake) -> None:
    llm = fake.backend()
    tool = Tool(name="list_apps", description="The apps.")
    with pytest.raises(LLMError, match="MCP"):
        await llm.chat([Message.user("hi")], [tool], prompt_version="t", kind="judge")


# --- a wake: Claude Code runs the loop, the harness answers --------------------------------


def game_scene() -> Scene:
    table = build(load_fixture(FIXTURES / "game.json"), None, None, T0)
    task = TaskProfile(
        task="physics worksheet",
        minutes=45,
        allowed_apps=[],
        allowed_domains=[],
        keywords=[],
        forbidden=[],
    )
    state = SessionState(session_id="s1", task=task, started_at=T0 - 60, ends_at=T0 + 44 * 60)
    return Scene(table=table, state=state, now=T0)


NEW_GAME = Trigger(kind="new_app", app_id=GAME, ts=T0)
OFF = ["remember_verdict", {"app_id": GAME, "verdict": "off", "reason": "a Steam game"}]
WORDED = ["notify", {"app_id": GAME, "message": "Geometry Dash can wait: physics first?"}]


async def test_a_wake_runs_in_claude_code_and_every_call_goes_through_the_harness(
    fake: Fake,
) -> None:
    fake.scenario(
        mcp=[["inspect_app", {"app_id": GAME}], ["freeze_app", {"app_id": GAME}], OFF, WORDED],
        sleep=30,  # it would go on talking: Warden stops it once it has what it needs
        stdout=result(),
    )
    started = time.monotonic()
    wake = await Agent(fake.backend()).handle(NEW_GAME, game_scene())
    assert time.monotonic() - started < 10
    [off] = wake.verdicts
    assert (off.app_id, off.verdict, off.source) == (GAME, "off", "agent")
    assert wake.messages == {GAME: "Geometry Dash can wait: physics first?"}
    trace = wake.trace
    assert trace is not None and trace.error is None
    assert [c.name for c in trace.tool_calls] == [
        "inspect_app",
        "freeze_app",
        "remember_verdict",
        "notify",
    ]
    assert trace.action is not None and trace.action.kind == "notify"
    seen = fake.log()
    assert "freeze_app" not in seen["tools"] and "remember_verdict" in seen["tools"]
    refused = seen["replies"][1]
    assert refused["isError"] is True and "no tool" in refused["content"][0]["text"]
    argv = seen["argv"]
    assert argv[argv.index("--system-prompt") + 1] == system_prompt()  # Warden's, not Claude Code's
    assert argv[argv.index("--allowedTools") + 1] == "mcp__warden"
    assert "--tools" in argv and argv[argv.index("--tools") + 1] == ""
    assert "<judge>" in seen["stdin"] and GAME in seen["stdin"]
    assert gone(seen["pid"])
    assert list(fake.workdir.iterdir()) == []  # the wake's socket went with it


async def test_an_on_verdict_ends_the_run_at_once(fake: Fake) -> None:
    on = ["remember_verdict", {"app_id": GAME, "verdict": "on", "reason": "a physics sim"}]
    fake.scenario(mcp=[on], sleep=30, stdout=result())
    started = time.monotonic()
    wake = await Agent(fake.backend()).handle(NEW_GAME, game_scene())
    assert time.monotonic() - started < 10
    assert [v.verdict for v in wake.verdicts] == ["on"]
    assert wake.trace is not None and wake.trace.error is None


async def test_a_run_that_ends_by_itself_keeps_what_it_decided(fake: Fake) -> None:
    fake.scenario(mcp=[OFF], stdout=result())  # judged off, no wording: Claude Code just stops
    wake = await Agent(fake.backend()).handle(NEW_GAME, game_scene())
    assert [v.verdict for v in wake.verdicts] == ["off"]
    assert wake.messages == {}
    assert wake.trace is not None and wake.trace.error is None


async def test_claude_code_failing_means_no_verdicts(fake: Fake) -> None:
    fake.scenario(mcp=[OFF], stdout=result(is_error=True, result="Claude AI usage limit reached"))
    agent = Agent(fake.backend())
    wake = await agent.handle(NEW_GAME, game_scene())
    assert wake.verdicts == []  # fail open: nothing from the run is used
    assert wake.trace is not None and "usage limit" in (wake.trace.error or "")
    assert GAME in agent.unsure  # checked again at the next periodic trigger


async def test_a_run_past_the_wake_deadline_is_stopped(fake: Fake) -> None:
    fake.scenario(mcp=[], sleep=30, stdout=result())
    agent = Agent(fake.backend(), AgentConfig(wake_timeout_s=1.5))
    wake = await agent.handle(NEW_GAME, game_scene())
    assert wake.verdicts == []
    assert wake.trace is not None and wake.trace.error == "no verdict within 1.5 s"
    assert gone(fake.log()["pid"])


async def test_the_call_limit_ends_the_run(fake: Fake) -> None:
    look = ["inspect_app", {"app_id": GAME}]
    fake.scenario(mcp=[look] * 7, sleep=30, stdout=result())
    wake = await Agent(fake.backend()).handle(NEW_GAME, game_scene())
    assert wake.verdicts == []
    assert wake.trace is not None and wake.trace.error == "used all 5 tool calls"
    assert len(wake.trace.tool_calls) == 5


async def test_a_tool_result_holding_private_detail_is_never_sent(fake: Fake, monkeypatch) -> None:
    def leaky(self: Harness, call) -> tuple[str, bool]:
        self.calls.append((call, "mail me at someone@example.com", False))
        return "mail me at someone@example.com", False

    monkeypatch.setattr(Harness, "run", leaky)
    fake.scenario(mcp=[["list_apps", {}]], sleep=30, stdout=result())
    wake = await Agent(fake.backend()).handle(NEW_GAME, game_scene())
    assert wake.verdicts == []
    assert wake.trace is not None and "private detail" in (wake.trace.error or "")
    await asyncio.sleep(0.2)
    replies = fake.log()["replies"]
    assert all("example.com" not in json.dumps(reply) for reply in replies)


async def test_the_eval_meter_sees_what_claude_code_was_sent(fake: Fake) -> None:
    fake.scenario(mcp=[["inspect_app", {"app_id": GAME}], OFF], stdout=result())
    meter = Meter(fake.backend())
    await Agent(meter).handle(NEW_GAME, game_scene())
    [(request, answer)] = meter.calls
    roles = [m.role for m in request.messages]
    assert roles[:2] == ["system", "user"]
    assert roles.count("tool") == 2
    assert prompt_problems([request]) == []  # Warden's prompt, desktop text kept as data
    assert answer.model == "claude-haiku-5-5" and answer.latency_s is not None


# --- release: once Warden stops, nothing of it keeps talking to Claude -----------------------


async def started(fake: Fake) -> int:
    for _ in range(200):
        if (fake.dir / "log.json").exists():
            return fake.log()["pid"]
        await asyncio.sleep(0.05)
    raise AssertionError("the stand-in claude never started")


async def test_release_stops_a_call_in_flight_and_clears_the_work_dir(fake: Fake) -> None:
    fake.scenario(sleep=30, stdout=result())
    llm = fake.backend()
    call = asyncio.create_task(llm.chat([Message.user("hi")], prompt_version="t", kind="chat"))
    pid = await started(fake)
    await llm.release()
    with pytest.raises(LLMError, match="stopped by Warden"):
        await call
    assert gone(pid)
    assert not fake.workdir.exists()
    fake.scenario(stdout=result(result="Still here."))  # and it works again afterwards
    answer = await llm.chat([Message.user("hi")], prompt_version="t", kind="chat")
    assert answer.text == "Still here."


async def test_release_stops_a_wake_and_its_mcp_server(fake: Fake) -> None:
    look = ["inspect_app", {"app_id": GAME}]
    fake.scenario(mcp=[look], sleep=30, stdout=result())
    llm = fake.backend()
    wake = asyncio.create_task(Agent(llm).handle(NEW_GAME, game_scene()))
    pid = await started(fake)
    for _ in range(200):  # until the MCP server has answered its first call
        if fake.log()["replies"]:
            break
        await asyncio.sleep(0.05)
    await llm.release()
    done = await wake
    assert done.verdicts == []
    assert done.trace is not None and "stopped by Warden" in (done.trace.error or "")
    assert gone(pid)
    assert not fake.workdir.exists()


# --- what the status bar is told when Claude Code gives no answer --------------------------


@pytest.mark.parametrize(
    ("scenario", "cause", "reason"),
    [
        (
            {"stdout": result(is_error=True, result="Claude AI usage limit reached|1796212200")},
            "usage",
            "Claude Code is out of usage",
        ),
        (
            {"stdout": result(is_error=True, result="You've hit your limit · resets 3pm")},
            "usage",
            "Claude Code is out of usage",
        ),
        (
            {"stdout": "not json", "stderr": "Invalid API key · Please run /login", "exit": 1},
            "login",
            "Claude Code is not logged in",
        ),
        (
            {"stdout": result(is_error=True, result="API Error: Connection error.")},
            "unreachable",
            "Claude Code can't be reached",
        ),
        (
            {"stdout": "", "stderr": "physics worksheet: something odd", "exit": 3},
            "error",
            "Claude Code gave an error",
        ),
    ],
)
async def test_each_claude_code_failure_is_named_in_fixed_words(
    fake: Fake, scenario, cause, reason
):
    from warden.llm.health import classify

    fake.scenario(**scenario)
    with pytest.raises(LLMError) as caught:
        await fake.backend().chat([Message.user("hi")], prompt_version="t", kind="chat")
    assert classify(caught.value, "claude-code") == (cause, reason)


async def test_a_missing_or_slow_claude_is_named_too(fake: Fake) -> None:
    from warden.llm.health import classify

    missing = ClaudeCodeBackend(command=str(fake.dir / "nope"), workdir=fake.workdir)
    with pytest.raises(LLMError) as caught:
        await missing.chat([Message.user("hi")], prompt_version="t", kind="chat")
    assert classify(caught.value, "claude-code") == ("missing", "Claude Code was not found")
    fake.scenario(sleep=30, stdout=result())
    slow = fake.backend(chat_timeout_s=0.5, retries=0)
    with pytest.raises(LLMTimeout) as timed:
        await slow.chat([Message.user("hi")], prompt_version="t", kind="chat")
    assert classify(timed.value, "claude-code") == ("timeout", "Claude Code timed out")


async def test_the_daemon_shows_claude_code_out_of_usage_and_back(fake: Fake, tmp_path) -> None:
    """A session's wakes run on the stand-in claude: out of usage, the status and the bar say
    so and nothing is acted on; one good run later, they don't."""
    from warden.actuators import Host
    from warden.config import Config
    from warden.daemon import Daemon
    from warden.status import waybar
    from warden.store import Store

    class NoHost(Host):
        async def run(self, argv, timeout):
            return 0, ""

        def signal(self, pid, sig):
            return True

    clock = [T0]
    desktop = {"procs": load_fixture(FIXTURES / "idle.json")}
    fake.scenario(stdout=result(is_error=True, result="Claude AI usage limit reached|1796212200"))
    with Store(tmp_path / "w.db") as store:
        daemon = Daemon(
            Config(),
            store,
            socket_path=fake.dir / "w.sock",
            sense=lambda: (desktop["procs"], {}),
            focus_detect=lambda: None,
            browser=None,
            clock=lambda: clock[0],
            host=NoHost(ledger=fake.dir / "frozen.json"),
            autotick=False,
            llm=fake.backend(),
        )
        try:
            state = await daemon.start_session("physics worksheet", 45)
            assert daemon.status()["model"]["state"] == "unknown"
            clock[0] += 2
            await daemon.tick()  # session_start: one wake, which Claude Code can't run
            await daemon.drain()
            model = daemon.status()["model"]
            assert model["state"] == "unavailable" and model["since"] == T0 + 2
            assert (model["backend"], model["fallback"]) == ("claude-code", None)
            assert model["reason"] == "Claude Code is out of usage"
            bar = waybar(daemon.status())
            assert bar["text"] == "45 min · physics worksheet"  # the text stays as it is
            assert "nomodel" in bar["class"]
            assert "Claude Code is out of usage" in bar["tooltip"]
            assert store.actions(state.session_id) == []  # failed open: nothing acted on

            fake.scenario(stdout=result())  # the usage is back: the next run ends well
            desktop["procs"] = load_fixture(FIXTURES / "game.json")
            clock[0] += 2
            await daemon.tick()  # new_app: the game, and one wake for it
            await daemon.drain()
            model = daemon.status()["model"]
            assert (model["state"], model["since"], model["reason"]) == ("ok", T0 + 4, None)
            assert model["last_failure"]["reason"] == "Claude Code is out of usage"
            assert "nomodel" not in waybar(daemon.status())["class"]
        finally:
            await daemon.shutdown()
