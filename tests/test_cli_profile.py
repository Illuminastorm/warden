"""`warden profile TASK DURATION [--json]` (Chunk 19): compiles a task profile for the
window's Start tab and starts nothing. Every test uses the replay backend: a cassette that
answers, or an empty cassette folder, which fails like a model that can't be asked."""

import json
from pathlib import Path

import pytest

import warden.llm
from warden.agent.profile import compile_profile
from warden.cli import main
from warden.llm import Message, RecordingBackend, Response, ScriptedBackend

PHYSICS = {
    "allowed_apps": ["Zathura", "xournalpp"],
    "allowed_domains": ["https://www.khanacademy.org/science/physics", "desmos.com"],
    "keywords": ["physics", "kinematics"],
    "forbidden": ["steam", "youtube.com"],
}


@pytest.fixture(autouse=True)
def _no_real_model(monkeypatch):
    """Only the replay backend may be made here: never Claude Code, Ollama or an API."""

    def refuse(name, *args, **kwargs):
        raise AssertionError(f"a test asked for the real {name} backend")

    monkeypatch.setattr(warden.llm, "_one", refuse)


def replay_config(tmp_path: Path, cassettes: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(f'[llm]\nbackend = "replay"\ncassette_dir = "{cassettes}"\n')
    return path


@pytest.fixture
async def physics_config(tmp_path) -> Path:
    """A cassette for "physics worksheet", as the real backend in record mode writes it."""
    cassettes = tmp_path / "cassettes"
    answer = Response(
        message=Message(role="assistant", content=json.dumps(PHYSICS)), model="scripted"
    )
    await compile_profile(
        RecordingBackend(ScriptedBackend([answer]), cassettes), "physics worksheet", 45
    )
    return replay_config(tmp_path, cassettes)


@pytest.fixture
def no_model_config(tmp_path) -> Path:
    empty = tmp_path / "no-cassettes"
    empty.mkdir()
    return replay_config(tmp_path, empty)


def profile(config: Path, *argv: str, socket: Path | None = None) -> int:
    args = ["--config", str(config)]
    if socket is not None:
        args += ["--socket", str(socket)]
    return main([*args, "profile", *argv])


def test_json_prints_the_compiled_profile_and_nothing_else(physics_config, capsys):
    assert profile(physics_config, "physics worksheet", "45m", "--json") == 0
    out = capsys.readouterr().out
    assert json.loads(out) == {
        "profile": {
            "task": "physics worksheet",
            "minutes": 45,
            "allowed_apps": ["zathura", "xournalpp"],
            "allowed_domains": ["khanacademy.org", "desmos.com"],
            "keywords": ["physics", "kinematics"],
            "forbidden": ["steam", "youtube.com"],
        },
        "compiled": True,
        "error": None,
    }


def test_a_model_that_fails_gives_an_empty_profile_and_exit_0(no_model_config, capsys):
    assert profile(no_model_config, "physics worksheet", "45m", "--json") == 0
    out = json.loads(capsys.readouterr().out)  # stdout is the JSON alone
    assert out["compiled"] is False
    assert out["profile"] == {
        "task": "physics worksheet",
        "minutes": 45,
        "allowed_apps": [],
        "allowed_domains": [],
        "keywords": [],
        "forbidden": [],
    }
    assert isinstance(out["error"], str) and out["error"]
    assert "\n" not in out["error"] and len(out["error"]) <= 300


def test_a_broken_config_fails_open_too(tmp_path, capsys):
    config = tmp_path / "config.toml"
    config.write_text('[llm]\nbackend = "nonsense"\n')
    assert profile(config, "essay", "30m", "--json") == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["compiled"], out["profile"]["allowed_apps"]) == (False, [])
    assert out["error"]


def test_a_backend_that_prints_cannot_spoil_the_json(physics_config, monkeypatch, capsys):
    real = warden.llm.make_backend

    def chatty(config, **kwargs):
        print("a backend's chatter")
        return real(config, **kwargs)

    monkeypatch.setattr(warden.llm, "make_backend", chatty)
    assert profile(physics_config, "physics worksheet", "45m", "--json") == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["compiled"] is True
    assert "chatter" in captured.err


def test_the_duration_may_end_the_task_and_the_task_is_one_line(physics_config, capsys):
    assert profile(physics_config, "physics\n worksheet, 45 min", "--json") == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["profile"]["task"], out["profile"]["minutes"]) == ("physics worksheet", 45)
    assert out["compiled"] is True


def test_a_task_after_double_dash_may_start_with_a_dash(no_model_config, capsys):
    assert profile(no_model_config, "--json", "--", "--help me revise", "20m") == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["profile"]["task"], out["profile"]["minutes"]) == ("--help me revise", 20)


@pytest.mark.parametrize(
    ("argv", "says"),
    [
        (["essay"], "how long?"),
        (["  \n ", "30m"], "the task is empty"),
        (["x" * 201, "30m"], "too long"),
    ],
)
def test_usage_errors_exit_2_and_ask_no_model(no_model_config, capsys, argv, says):
    assert profile(no_model_config, *argv, "--json") == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert says in captured.err


def test_without_json_it_prints_the_profile_for_a_person(physics_config, capsys):
    assert profile(physics_config, "physics worksheet", "45m") == 0
    out = capsys.readouterr().out
    assert 'Task profile for "physics worksheet" (45 min):' in out
    assert "zathura, xournalpp" in out


def test_it_never_talks_to_the_daemon(physics_config, tmp_path, capsys):
    # No daemon listens on this socket: `profile` doesn't need one, and starts nothing.
    sock = tmp_path / "nobody.sock"
    assert profile(physics_config, "physics worksheet", "45m", "--json", socket=sock) == 0
    assert json.loads(capsys.readouterr().out)["compiled"] is True
    assert not sock.exists()
