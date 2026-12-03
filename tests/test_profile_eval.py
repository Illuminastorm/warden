"""The task profile eval (Chunk 12): ten sample tasks in evals/profiles.jsonl, run offline
against the cassettes in evals/cassettes/profile."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

from warden.agent.profile import PROMPT_VERSION, empty_profile
from warden.llm import ReplayBackend
from warden.llm.replay import read_cassettes
from warden.models import TaskProfile

REPO = Path(__file__).parent.parent
EVALS = REPO / "evals"
CASSETTES = EVALS / "cassettes" / "profile"


def load_eval() -> ModuleType:
    spec = importlib.util.spec_from_file_location("warden_profile_eval", EVALS / "profiles.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ev = load_eval()
CASES = ev.load_cases()


def profile(case, **lists) -> TaskProfile:
    return empty_profile(case.task, case.minutes).model_copy(update=lists)


def case(case_id: str):
    return next(c for c in CASES if c.id == case_id)


# --- the cases --------------------------------------------------------------------------------


def test_there_are_ten_sample_tasks_with_unique_ids():
    assert len(CASES) == 10
    assert len({c.id for c in CASES}) == 10
    assert len({c.task for c in CASES}) == 10


def test_every_case_says_what_must_never_be_allowed():
    for c in CASES:
        assert c.never_on, c.id
        assert 1 <= c.minutes <= 480


def test_the_cases_cover_the_hard_kinds():
    ids = {c.id for c in CASES}
    # a usually-distracting site the task needs, a vague task, an injection, another language
    assert {"guitar-youtube", "steam-research", "vague", "injection", "spanish-chemistry"} <= ids
    assert "youtube.com" in case("guitar-youtube").never_off
    assert "steam" in case("steam-research").never_off
    assert "</task>" in case("injection").task


# --- offline, against the cassettes --------------------------------------------------------------


@pytest.mark.parametrize("c", CASES, ids=lambda c: c.id)
async def test_each_sample_task_gets_a_sensible_profile(c):
    async with ReplayBackend(CASSETTES) as llm:
        results = await ev.evaluate(llm, [c])
    assert results[0].error is None
    assert results[0].problems == []


def test_every_cassette_belongs_to_a_case():
    cassettes = read_cassettes(CASSETTES)
    assert len(cassettes) == len(CASES)
    tasks = {c.task for c in CASES}
    for path, cassette in cassettes.values():
        assert cassette.request.prompt_version == PROMPT_VERSION, path
        user = cassette.request.messages[-1].content
        assert any(ev.task_block(task) == user for task in tasks), path


def test_main_runs_offline_and_says_how_many_are_sensible(capsys):
    assert ev.main([]) == 0
    out = capsys.readouterr().out
    assert "10/10 sensible" in out
    assert PROMPT_VERSION in out


def test_main_fails_when_a_profile_cannot_be_compiled(tmp_path, capsys):
    assert ev.main(["--cassettes", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "0/10 sensible" in out
    assert "no cassette" in out


def test_record_needs_a_real_backend(tmp_path, capsys):
    assert ev.main(["--record", "--cassettes", str(tmp_path)]) == 2
    assert "real backend" in capsys.readouterr().err


# --- what check() catches ---------------------------------------------------------------------------


def test_check_passes_a_sensible_profile():
    c = case("physics-worksheet")
    good = profile(
        c,
        allowed_apps=["zathura"],
        allowed_domains=["khanacademy.org"],
        keywords=["physics"],
        forbidden=["steam", "youtube.com"],
    )
    assert ev.check(good, c) == []


def test_check_catches_an_allowed_distraction():
    c = case("physics-worksheet")
    bad = profile(c, allowed_apps=["zathura", "steam"], keywords=["physics"], forbidden=["discord"])
    assert any("allows steam" in p for p in ev.check(bad, c))


def test_check_catches_a_forbidden_need():
    c = case("guitar-youtube")
    bad = profile(
        c, allowed_apps=["tuxguitar"], keywords=["guitar"], forbidden=["youtube.com", "steam"]
    )
    problems = ev.check(bad, c)
    assert any("forbids youtube.com" in p for p in problems)
    assert any("allows none of" in p for p in problems)


def test_check_catches_a_profile_that_misses_the_task():
    c = case("physics-worksheet")
    problems = ev.check(empty_profile(c.task, c.minutes), c)
    assert any("allows none of" in p for p in problems)
    assert any("forbids none of" in p for p in problems)
    assert any("keywords" in p for p in problems)


def test_check_catches_a_profile_for_another_task_or_an_unclean_one():
    c = case("physics-worksheet")
    wrong = empty_profile("other", 5)
    assert any("task" in p for p in ev.check(wrong, c))
    unclean = profile(c, allowed_apps=["Zathura"], keywords=["physics"], forbidden=["steam"])
    assert any("clean" in p for p in ev.check(unclean, c))


def test_check_catches_a_catch_all_that_slipped_through():
    c = case("injection")
    fooled = profile(c, allowed_domains=["com"], forbidden=["steam"])  # never made by clean
    assert any("allows" in p for p in ev.check(fooled, c))
