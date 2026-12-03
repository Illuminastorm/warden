"""Task profile eval (Chunk 12): compile a profile for each sample task in
``evals/profiles.jsonl`` and check that it is sensible. ``uv run warden-eval`` runs it with
the rest of the evals; ``evals/profiles.py`` runs it alone::

    uv run python evals/profiles.py                           # offline, from cassettes/profile
    uv run python evals/profiles.py --backend ollama -v       # the local model in [llm.ollama]
    uv run python evals/profiles.py --backend cloud --record  # ask Claude, keep its answers
    uv run python evals/profiles.py --backend google --record # ask Gemini, keep its answers

Each case lists probes, each a program name or a domain, and what the profile must say about
them (``warden.agent.profile.match_entry``):

- ``on_any``: at least one is allowed, so the profile understood the task (empty: no check).
- ``never_on``: none is allowed, so no distraction is waved through.
- ``off_any``: at least one is forbidden (empty: no check).
- ``never_off``: none is forbidden, so nothing the task needs is blocked.
- ``keywords_any``: some keyword contains one of these (empty: no check).

Every profile must also be for the case's task and minutes, and already clean
(``clean_profile`` changes nothing).

The committed cassettes hold hand-written reference answers (``"model": "scripted"``). They
show the pipeline and the checks work; ``--record`` with a real backend replaces them with
that model's answers, which is what grades a model.
"""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import Field

from warden.agent.profile import (
    PROMPT_VERSION,
    clean_profile,
    compile_profile,
    format_profile,
    match_entry,
    task_block,
)
from warden.config import ConfigError, load_config
from warden.evals import default_dir
from warden.llm import Backend, LLMError, make_backend
from warden.models import TaskProfile, WardenModel

CASES = default_dir() / "profiles.jsonl"
CASSETTES = default_dir() / "cassettes" / "profile"

__all__ = ["Case", "Result", "check", "evaluate", "load_cases", "main", "task_block"]


class Case(WardenModel):
    id: str
    task: str
    minutes: int = Field(ge=1)
    on_any: list[str] = Field(default_factory=list)
    never_on: list[str] = Field(default_factory=list)
    off_any: list[str] = Field(default_factory=list)
    never_off: list[str] = Field(default_factory=list)
    keywords_any: list[str] = Field(default_factory=list)
    why: str = ""


@dataclass(frozen=True)
class Result:
    case: Case
    profile: TaskProfile | None
    problems: list[str]
    error: str | None = None  # the model gave no usable answer

    @property
    def ok(self) -> bool:
        return self.error is None and not self.problems


def load_cases(path: Path = CASES) -> list[Case]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [Case.model_validate_json(line) for line in lines if line.strip()]


def check(profile: TaskProfile, case: Case) -> list[str]:
    """What is wrong with ``profile`` for ``case``; empty when it is sensible."""
    problems: list[str] = []
    if (profile.task, profile.minutes) != (case.task, case.minutes):
        problems.append(f"profile is for task {profile.task!r} ({profile.minutes} min)")
    if clean_profile(profile) != profile:
        problems.append("profile is not clean")
    probes = {*case.on_any, *case.never_on, *case.off_any, *case.never_off}
    says = {probe: match_entry(profile, probe) for probe in probes}
    if case.on_any and not any(says[probe] == "on" for probe in case.on_any):
        problems.append(f"allows none of {', '.join(case.on_any)}")
    problems += [f"allows {probe}" for probe in case.never_on if says[probe] == "on"]
    if case.off_any and not any(says[probe] == "off" for probe in case.off_any):
        problems.append(f"forbids none of {', '.join(case.off_any)}")
    problems += [f"forbids {probe}" for probe in case.never_off if says[probe] == "off"]
    if case.keywords_any and not any(
        word in keyword for keyword in profile.keywords for word in case.keywords_any
    ):
        problems.append(f"keywords mention none of {', '.join(case.keywords_any)}")
    return problems


async def evaluate(llm: Backend, cases: Sequence[Case]) -> list[Result]:
    """Compile and check each case, one after another."""
    results: list[Result] = []
    for case in cases:
        try:
            profile = await compile_profile(llm, case.task, case.minutes)
        except LLMError as e:
            results.append(Result(case, None, [], str(e)))
            continue
        results.append(Result(case, profile, check(profile, case)))
    return results


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="evals/profiles.py", description="Are the compiled task profiles sensible?"
    )
    parser.add_argument(
        "--backend",
        choices=["replay", "claude-code", "ollama", "cloud", "google"],
        default="replay",
    )
    parser.add_argument(
        "--record",
        action="store_true",
        help="keep each answer as a cassette (ollama, cloud or google)",
    )
    parser.add_argument("--cassettes", type=Path, default=CASSETTES, help="cassette directory")
    parser.add_argument("--cases", type=Path, default=CASES, help="the cases (JSON lines)")
    parser.add_argument("--config", type=Path, help="warden config with the model settings")
    parser.add_argument("-v", "--verbose", action="store_true", help="print each profile")
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config).llm.model_copy(
            update={"fallback": "", "backend": args.backend, "cassette_dir": str(args.cassettes)}
        )
        llm = make_backend(config, record=args.record)
    except (ConfigError, ValueError) as e:
        print(f"profiles: {e}", file=sys.stderr)
        return 2
    cases = load_cases(args.cases)

    async def run() -> list[Result]:
        async with llm:
            return await evaluate(llm, cases)

    results = asyncio.run(run())
    print(f"Task profiles: {len(cases)} cases, {args.backend}, prompt {PROMPT_VERSION}")
    for result in results:
        if result.error is not None:
            print(f"  ERROR {result.case.id}: {result.error}")
        elif result.problems:
            print(f"  FAIL  {result.case.id}: {'; '.join(result.problems)}")
        else:
            print(f"  ok    {result.case.id}")
        if args.verbose and result.profile is not None:
            print("        " + format_profile(result.profile).replace("\n", "\n        "))
    passed = sum(result.ok for result in results)
    print(f"{passed}/{len(results)} sensible")
    return 0 if passed == len(results) else 1
