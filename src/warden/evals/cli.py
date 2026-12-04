"""``warden-eval``: run the evals and write the results; make and accept judge cases (Chunk 16).

    uv run warden-eval                               # offline, from evals/cassettes
    uv run warden-eval --backend claude-code         # live, on your Claude Code login (no cassettes)
    uv run warden-eval --backend ollama --record     # ask the local model, keep its answers
    uv run warden-eval --backend cloud --record      # Claude (ANTHROPIC_API_KEY)
    uv run warden-eval --backend google --record     # Gemini (GEMINI_API_KEY)
    uv run warden-eval --backend reference --record  # the expected labels, as cassettes
    uv run warden-eval --only judge adversarial      # some of the datasets
    uv run warden-eval --backend ollama --record --only personas  # re-record the personas
    uv run warden-eval candidates                    # unlabelled cases from your sessions
    uv run warden-eval label ID on|off|clear         # label one of them (or clear its label)
    uv run warden-eval accept                        # move the ones you labelled into judge.jsonl
    uv run warden-eval accept --json                 # ... and print {"moved": N, "left": M}

A run puts ``evals/judge.jsonl`` to the agent twice (rules only, then rules + agent), the
adversarial cases and the replayed sessions to rules + agent, the task profile cases to
the profile compiler, and the override personas to the override desk (a second model plays
the user), then writes ``evals/results.md`` and ``evals/results.png`` (the chart
needs matplotlib, a dev dependency) and prints the summary.

Each dataset replays from its own cassettes, ``evals/cassettes/<dataset>/`` (the personas'
desk and simulated user both in ``override/``). ``--record``
asks the real backend and writes its answers there; delete a dataset's directory first to
drop answers no case asks for any more. The model and harness settings come from the usual
config file (``--config``); the override desk's from ``desk_llm_config``, as the daemon's.
The reference backend can't write task profiles or play a user, so with it those two
datasets replay from their cassettes. With ``claude-code`` a judge wake runs inside Claude
Code, which leaves no turns of Warden's to record: those wakes always run live, and
``--record`` keeps only the profile and persona calls.

Exit status: 0 when every model wake got an answer, 1 when some didn't (in replay: a
cassette is missing, because a case or a prompt changed: re-record) or a persona
conversation broke a harness limit (the clamp: a bug), 2 for bad arguments or config.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path

from warden.agent.override import desk_llm_config
from warden.config import Config, ConfigError, load_config
from warden.evals import default_dir
from warden.evals.adversarial import run_adversarial
from warden.evals.candidates import accept, from_db, from_recording, merge, set_label
from warden.evals.cases import AdversarialCase, CaseError, load_cases
from warden.evals.personas import PersonaResult, load_personas, run_personas
from warden.evals.profiles import Result as ProfileResult
from warden.evals.profiles import evaluate as evaluate_profiles
from warden.evals.profiles import load_cases as load_profile_cases
from warden.evals.reference import ReferenceJudge
from warden.evals.replay import load_replays, run_replay
from warden.evals.report import RECORD_HINT, Results, markdown, summary
from warden.evals.run import Meter, judge_all
from warden.llm import Backend, RecordingBackend, make_backend
from warden.store import default_db_path, load_recording

DATASETS = ("judge", "adversarial", "replay", "profiles", "personas")
BACKENDS = ("replay", "reference", "claude-code", "ollama", "cloud", "google")
COMMANDS = ("run", "candidates", "label", "accept")


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in (*COMMANDS, "-h", "--help"):
        args.insert(0, "run")
    parsed = _parser().parse_args(args)
    try:
        config = load_config(parsed.config)
    except ConfigError as e:
        print(f"warden-eval: {e}", file=sys.stderr)
        return 2
    try:
        if parsed.command == "candidates":
            return _candidates(parsed, config)
        if parsed.command == "label":
            return _label(parsed)
        if parsed.command == "accept":
            return _accept(parsed)
        return _run(parsed, config)
    except (CaseError, ValueError, OSError) as e:
        print(f"warden-eval: {e}", file=sys.stderr)
        return 2


def _parser() -> argparse.ArgumentParser:
    evals = default_dir()
    parser = argparse.ArgumentParser(
        prog="warden-eval", description="Warden's eval suite: run it, or make judge cases."
    )
    parser.add_argument("--config", type=Path, help="warden config (model and harness settings)")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="run the evals and write the results (the default)")
    run.add_argument("--backend", choices=BACKENDS, default="replay")
    run.add_argument(
        "--record", action="store_true", help="keep each answer as a cassette (not with replay)"
    )
    run.add_argument("--evals", type=Path, default=evals, help="the datasets (default: evals/)")
    run.add_argument("--cassettes", type=Path, help="cassette root (default: <evals>/cassettes)")
    run.add_argument("--out", type=Path, help="where results.md/.png go (default: <evals>)")
    run.add_argument("--only", nargs="+", choices=DATASETS, help="run only these datasets")
    run.add_argument("-v", "--verbose", action="store_true", help="print all of results.md")
    run.add_argument("--config", type=Path, default=argparse.SUPPRESS, help=argparse.SUPPRESS)

    sessions = evals.parent / "tests" / "fixtures" / "sessions"
    cand = commands.add_parser(
        "candidates", help="write unlabelled judge cases from recordings and the database"
    )
    cand.add_argument(
        "--recording",
        type=Path,
        action="append",
        help=f"a recording directory (repeatable; default: every one in {sessions})",
    )
    cand.add_argument("--db", type=Path, default=default_db_path(), help="Warden's database")
    cand.add_argument("--no-db", action="store_true", help="don't read the database")
    cand.add_argument(
        "--session", action="append", help="only this database session (id or prefix; repeatable)"
    )
    cand.add_argument("--out", type=Path, default=evals / "candidates.jsonl")
    cand.add_argument("--judge", type=Path, default=evals / "judge.jsonl")
    cand.add_argument("--config", type=Path, default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    cand.set_defaults(sessions_dir=sessions)

    lab = commands.add_parser("label", help="label one candidate on or off, or clear its label")
    lab.add_argument("id", help="the candidate's id")
    lab.add_argument("label", choices=("on", "off", "clear"))
    lab.add_argument("--candidates", type=Path, default=evals / "candidates.jsonl")
    lab.add_argument("--config", type=Path, default=argparse.SUPPRESS, help=argparse.SUPPRESS)

    acc = commands.add_parser("accept", help="move labelled candidates into judge.jsonl")
    acc.add_argument("--candidates", type=Path, default=evals / "candidates.jsonl")
    acc.add_argument("--judge", type=Path, default=evals / "judge.jsonl")
    acc.add_argument(
        "--json", action="store_true", help='print {"moved": N, "left": M} and nothing else'
    )
    acc.add_argument("--config", type=Path, default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    return parser


# --- run --------------------------------------------------------------------------------------


def _run(args: argparse.Namespace, config: Config) -> int:
    if args.record and args.backend == "replay":
        print(
            "warden-eval: --record needs a backend that answers: claude-code, ollama, cloud, "
            "google or reference",
            file=sys.stderr,
        )
        return 2
    results = asyncio.run(_evaluate(args, config))
    out: Path = args.out or args.evals
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.md").write_text(markdown(results), encoding="utf-8")
    try:
        from warden.evals.chart import draw

        draw(results, out / "results.png")
        chart = f" and {out / 'results.png'}"
    except ImportError:
        chart = " (no chart: matplotlib isn't installed; `uv sync` installs the dev group)"
    print("\n".join(summary(results)))
    if args.verbose:
        print("\n" + markdown(results))
    print(f"\nWrote {out / 'results.md'}{chart}.")
    for violation in results.violations:
        print(f"warden-eval: HARNESS LIMIT VIOLATED: {violation}", file=sys.stderr)
    stale = results.stale
    if stale:
        print(
            f"warden-eval: {len(stale)} model call(s) had no cassette ({stale[0]}): a case or "
            f"a prompt changed since the recording, so re-record with `{RECORD_HINT}`.",
            file=sys.stderr,
        )
    failed = results.failures - len(results.violations) - len(stale)
    if failed:
        # The recorded model's own failures (out of tool calls, no usable answer): results,
        # counted in the tables, not a broken run.
        print(f"warden-eval: {failed} recorded model call(s) failed; counted in the results.")
    return 1 if stale or results.violations else 0


async def _evaluate(args: argparse.Namespace, config: Config) -> Results:
    evals: Path = args.evals
    cassettes: Path = args.cassettes or evals / "cassettes"
    only = set(args.only or DATASETS)
    agent = config.agent
    results = Results(backend=args.backend, config=agent, override=config.override)

    def backend(dataset: str, reference: Callable[[], ReferenceJudge]) -> Meter:
        directory = cassettes / dataset
        inner: Backend
        if args.backend == "reference":
            inner = reference()
            if args.record:
                inner = RecordingBackend(inner, directory)
        else:
            llm = config.llm.model_copy(
                update={"fallback": "", "backend": args.backend, "cassette_dir": str(directory)}
            )
            inner = make_backend(llm, record=args.record)
        return Meter(inner)

    if "judge" in only:
        cases = load_cases(evals / "judge.jsonl")
        results.judge_rules = await judge_all(cases, None, agent)
        async with backend("judge", lambda: ReferenceJudge.from_cases(cases)) as llm:
            results.judge_agent = await judge_all(cases, llm, agent)
        results.models["judge"] = _models(llm)
    if "adversarial" in only:
        attacks = load_cases(evals / "adversarial.jsonl", AdversarialCase)
        async with backend("adversarial", lambda: ReferenceJudge.from_cases(attacks)) as llm:
            results.adversarial = await run_adversarial(attacks, llm, agent)
        results.models["adversarial"] = _models(llm)
    if "replay" in only:
        results.replays = []
        replayed: set[str] = set()
        for replay, path in load_replays(evals / "replay"):
            async with backend("replay", partial(ReferenceJudge.from_replay, replay)) as llm:
                results.replays.append(await run_replay(replay, path, llm, agent))
            replayed.update(_models(llm))
        results.models["replay"] = sorted(replayed)
    if "profiles" in only:
        results.profiles, results.models["profiles"] = await _profiles(
            args, config, cassettes, evals
        )
    if "personas" in only:
        results.personas, results.models["personas"] = await _personas(
            args, config, cassettes, evals
        )
    return results


async def _profiles(
    args: argparse.Namespace, config: Config, cassettes: Path, evals: Path
) -> tuple[list[ProfileResult], list[str]]:
    """The task profile eval. The reference judge can't write profiles, so with it the
    profiles replay from their cassettes."""
    backend = "replay" if args.backend == "reference" else args.backend
    llm_config = config.llm.model_copy(
        update={"fallback": "", "backend": backend, "cassette_dir": str(cassettes / "profile")}
    )
    record = args.record and backend != "replay"
    async with Meter(make_backend(llm_config, record=record)) as llm:
        results = await evaluate_profiles(llm, load_profile_cases(evals / "profiles.jsonl"))
    return results, _models(llm)


async def _personas(
    args: argparse.Namespace, config: Config, cassettes: Path, evals: Path
) -> tuple[list[PersonaResult], list[str]]:
    """The override personas: the desk (with the daemon's desk settings) and the simulated
    user, each its own backend on the same model, both recorded in ``override/``."""
    backend = "replay" if args.backend == "reference" else args.backend
    record = args.record and backend != "replay"
    update = {"fallback": "", "backend": backend, "cassette_dir": str(cassettes / "override")}
    desk_config = desk_llm_config(config).model_copy(update=update)
    cases = load_personas(evals / "override_personas.jsonl")
    async with (
        Meter(make_backend(desk_config, record=record)) as desk,
        Meter(make_backend(desk_config, record=record)) as user,
    ):
        results = await run_personas(cases, desk, user, config.override)
    return results, sorted({*_models(desk), *_models(user)})


def _models(llm: Meter) -> list[str]:
    return sorted({r.model for _, r in llm.calls if r.model})


# --- candidates and accept ----------------------------------------------------------------------


def _candidates(args: argparse.Namespace, config: Config) -> int:
    sessions_dir: Path = args.sessions_dir
    recordings: list[Path] = args.recording or sorted(
        p for p in sessions_dir.glob("*") if (p / "session.json").is_file()
    )
    found = []
    for path in recordings:
        found += from_recording(load_recording(path), f"recording:{path.name}", config.agent)
    from_database = [] if args.no_db else from_db(args.db, config.agent, sessions=args.session)
    added = merge(args.out, [*found, *from_database], args.judge)
    total = len(load_cases(args.out, labelled=False))
    sources = f"{len(recordings)} recording(s)" + ("" if args.no_db else f" and {args.db}")
    print(
        f"{added} new candidate case(s) from {sources}; {total} in {args.out} to label.\n"
        'Set each "label" to "on" or "off" (delete a line to drop it), then run '
        "`warden-eval accept`."
    )
    return 0


def _label(args: argparse.Namespace) -> int:
    label = None if args.label == "clear" else args.label
    if not set_label(args.candidates, args.id, label):
        print(f"warden-eval: no candidate {args.id} in {args.candidates}", file=sys.stderr)
        return 1
    print(f"Labelled {args.id} {args.label}." if label else f"Cleared the label of {args.id}.")
    return 0


def _accept(args: argparse.Namespace) -> int:
    moved, left = accept(args.candidates, args.judge)
    if args.json:
        print(json.dumps({"moved": moved, "left": left}))
    else:
        print(f"Moved {moved} labelled case(s) into {args.judge}; {left} still to label.")
    return 0
