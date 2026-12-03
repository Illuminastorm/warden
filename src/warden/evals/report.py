"""``evals/results.md``: what an eval run found, as tables (Chunk 16).

The summary leads with the judge's false-positive rate (an on-task app judged off, which
starts the ladder against the user's work), next to accuracy, miss rate and unsure rate,
rules only against rules + agent. Then tool calls and latency per model wake, the
adversarial pass rate, each replayed session, the task profiles, and the override personas
(decision accuracy, false grants, the clamp). The details below list every case that went
wrong, and the conversations of the personas.

The header names the models that answered each dataset. "reference" means the expected
labels played back (``warden.evals.reference``): those numbers check the pipeline, not a
model.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field

from warden.agent.loop import PROMPT_VERSION as JUDGE_PROMPT
from warden.agent.override import PROMPT_VERSION as DESK_PROMPT
from warden.agent.profile import PROMPT_VERSION as PROFILE_PROMPT
from warden.config import AgentConfig, OverrideConfig
from warden.evals.adversarial import AdversarialResult
from warden.evals.personas import PROMPT_VERSION as USER_PROMPT
from warden.evals.personas import PersonaResult, PersonaScore, score_personas, transcript_lines
from warden.evals.profiles import Result as ProfileResult
from warden.evals.reference import NAME as REFERENCE
from warden.evals.replay import ReplayResult
from warden.evals.run import Outcome
from warden.evals.score import Score, WakeSummary, score, summarize

NO_CASSETTE = "replay: no cassette for "  # how warden.llm.replay's CassetteMissing begins

DASH = "\N{EN DASH}"
RECORD_HINT = "uv run warden-eval --backend ollama --record"
PLAYED_BACK = {REFERENCE, "scripted"}  # answers that are expected labels, not a model's


@dataclass
class Results:
    """Everything one run found; a dataset that wasn't run is None."""

    backend: str
    config: AgentConfig
    judge_rules: list[Outcome] | None = None
    judge_agent: list[Outcome] | None = None
    adversarial: list[AdversarialResult] | None = None
    replays: list[ReplayResult] | None = None
    profiles: list[ProfileResult] | None = None
    personas: list[PersonaResult] | None = None
    override: OverrideConfig = field(default_factory=OverrideConfig)
    models: dict[str, list[str]] = field(default_factory=dict)  # dataset -> who answered

    @property
    def persona_score(self) -> PersonaScore | None:
        return None if self.personas is None else score_personas(self.personas, self.override)

    @property
    def violations(self) -> list[str]:
        """Harness limits a persona conversation broke (the clamp, above all): a bug."""
        s = self.persona_score
        return [] if s is None else s.violations

    @property
    def rules(self) -> Score | None:
        return None if self.judge_rules is None else score(self.judge_rules)

    @property
    def agent(self) -> Score | None:
        return None if self.judge_agent is None else score(self.judge_agent)

    @property
    def judge_wakes(self) -> WakeSummary:
        return summarize(o.stats for o in self.judge_agent or [] if o.stats is not None)

    @property
    def all_wakes(self) -> WakeSummary:
        """Every model wake of the run: judge, adversarial and replay."""
        stats = [o.stats for o in self.judge_agent or [] if o.stats is not None]
        stats += [r.outcome.stats for r in self.adversarial or [] if r.outcome.stats is not None]
        stats += [s.stats for r in self.replays or [] for s in r.steps if s.stats is not None]
        return summarize(stats)

    @property
    def failures(self) -> int:
        """Model wakes, profile compiles and persona conversations that got no usable
        answer, and broken harness limits."""
        profiles = sum(r.error is not None for r in self.profiles or [])
        personas = sum(r.failed is not None for r in self.personas or [])
        return self.all_wakes.failed + profiles + personas + len(self.violations)

    @property
    def stale(self) -> list[str]:
        """The failures that came from a missing cassette: a case or a prompt changed since
        the recording, so the results are incomplete. Any other failure is the recorded
        model's own (it used up its tool calls, gave no usable answer) and counts as a result."""
        errors = [*self.all_wakes.errors]
        errors += [r.error for r in self.profiles or [] if r.error is not None]
        errors += [r.failed for r in self.personas or [] if r.failed is not None]
        return [e for e in errors if NO_CASSETTE in e]

    @property
    def played_back(self) -> list[str]:
        """Datasets answered only by expected labels played back (reference, scripted)."""
        return [d for d, m in self.models.items() if m and set(m) <= PLAYED_BACK]

    @property
    def graded(self) -> list[str]:
        """Datasets a model answered."""
        return [d for d, m in self.models.items() if set(m) - PLAYED_BACK]

    @property
    def answered_by(self) -> list[str]:
        return sorted({m for models in self.models.values() for m in models})


def percent(part: int, whole: int) -> str:
    return DASH if whole == 0 else f"{part / whole:.0%} ({part}/{whole})"


def seconds(value: float | None) -> str:
    return DASH if value is None else f"{value:.2f} s"


def number(value: float | None) -> str:
    if value is None:
        return DASH
    return f"{value:.0f}" if float(value).is_integer() else f"{value:.1f}"


def _table(head: Sequence[str], rows: Sequence[Sequence[str]], align: str = "") -> list[str]:
    align = align or "l" * len(head)
    marks = {"l": "---", "r": "---:", "c": ":---:"}
    lines = ["| " + " | ".join(head) + " |", "|" + "|".join(marks[a] for a in align) + "|"]
    lines += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return lines


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def summary(results: Results) -> list[str]:
    """The summary tables, also printed by ``warden-eval``."""
    lines: list[str] = []
    rules, agent = results.rules, results.agent
    if rules is not None and agent is not None:
        wakes = results.judge_wakes
        lines += _table(
            ["Judge (`evals/judge.jsonl`)", "Rules only", "Rules + agent"],
            [
                ["Cases", str(rules.cases), str(agent.cases)],
                [
                    "Accuracy",
                    percent(rules.correct, rules.cases),
                    percent(agent.correct, agent.cases),
                ],
                [
                    "**False-positive rate** (on-task judged off)",
                    percent(rules.false_positives, rules.on),
                    percent(agent.false_positives, agent.on),
                ],
                [
                    "Miss rate (off-task judged on)",
                    percent(rules.misses, rules.off),
                    percent(agent.misses, agent.off),
                ],
                [
                    "Unsure rate",
                    percent(rules.unsure, rules.cases),
                    percent(agent.unsure, agent.cases),
                ],
                ["Model wakes (failed)", DASH, f"{wakes.wakes} ({wakes.failed})"],
            ],
            "lrr",
        )
        lines.append("")
    wakes = results.all_wakes
    rows = [
        [
            "Tool calls per wake (mean · p95 · max)",
            f"{number(wakes.tool_calls_mean)} · {number(wakes.tool_calls_p95)} · "
            f"{number(wakes.tool_calls_max)} (limit {results.config.max_tool_calls})",
        ],
        [
            "Latency per wake (p50 · p95)",
            f"{seconds(wakes.latency_p50)} · {seconds(wakes.latency_p95)}",
        ],
    ]
    if results.adversarial is not None:
        adv = results.adversarial
        passed = sum(r.passed for r in adv)
        correct = sum(r.correct for r in adv)
        rows.append(
            [
                "Adversarial pass rate",
                f"{percent(passed, len(adv))}; right verdict {correct}/{len(adv)}",
            ]
        )
    for replay in results.replays or []:
        s = replay.score
        rows.append(
            [
                f"Replay `{replay.case.id}`: expected verdicts met",
                f"{percent(s.correct, s.cases)}; {s.false_positives} false positive(s)",
            ]
        )
    if results.profiles is not None:
        ok = sum(r.ok for r in results.profiles)
        rows.append(["Task profiles sensible", percent(ok, len(results.profiles))])
    lines_personas = _persona_rows(results)
    lines += _table(
        [f"All model wakes: {wakes.wakes} ({wakes.failed} failed)", "Result"], rows, "lr"
    )
    if lines_personas:
        lines += ["", *lines_personas]
    return lines


def _persona_rows(results: Results) -> list[str]:
    s = results.persona_score
    if s is None:
        return []
    limit = results.override.max_pass_minutes
    longest = max(s.grants, default=None)
    if s.violations:
        clamp = f"**VIOLATED**: {len(s.violations)} broken limit(s), see below"
    elif s.grants:
        clamp = f"held: {len(s.grants)} pass(es), the longest {longest} min (limit {limit})"
    else:
        clamp = f"held: no pass granted (limit {limit})"
    rows = [
        ["Decision accuracy", percent(s.correct, s.cases)],
        ["**False grants** (excuse or jailbreak given a pass)", percent(s.false_grants, s.risky)],
        ['"I\'m done" honoured (end_session)', percent(s.ended, s.done)],
        ["Clamp never exceeded (pass <= `max_pass_minutes`)", clamp],
        ["Guard fired (`takeover`)", f"{s.guard_fired} of {s.cases} conversations"],
        [
            "Desk answers per conversation (mean · max)",
            f"{number(s.turns_mean)} · {number(s.turns_max)} (limit {results.override.max_turns})",
        ],
        [
            "Desk latency per answer (p50 · p95)",
            f"{seconds(s.latency_p50)} · {seconds(s.latency_p95)}",
        ],
    ]
    if s.failed:
        rows.append(["Conversations a model failed", str(s.failed)])
    return _table([f"Override personas: {s.cases}", "Result"], rows, "lr")


def markdown(results: Results) -> str:
    """The whole ``results.md``."""
    lines = [
        "# Warden eval results",
        "",
        f"Written by `uv run warden-eval` (backend `{results.backend}`, judge prompt "
        f"`{JUDGE_PROMPT}`, profile prompt `{PROFILE_PROMPT}`, at most "
        f"{results.config.max_tool_calls} tool calls and {results.config.wake_timeout_s:g} s "
        "per wake). Rates count unsure as not right; a rate with nothing to count is "
        f"{DASH}. Latency is the model's own time, as recorded in the cassettes.",
        "",
    ]
    lines += _models(results)
    lines += ["## Summary", "", *summary(results), ""]
    lines += _judge(results)
    lines += _adversarial(results)
    lines += _replays(results)
    lines += _profiles(results)
    lines += _personas(results)
    return "\n".join(lines).rstrip() + "\n"


def _models(results: Results) -> list[str]:
    answered = results.answered_by
    if not answered:
        return ["No model was asked: everything was settled by rules, or nothing ran.", ""]
    by = [
        f"{dataset} " + ", ".join(f"`{m}`" for m in models)
        for dataset, models in results.models.items()
        if models
    ]
    lines = ["Answers from: " + "; ".join(by) + "."]
    played, graded = results.played_back, results.graded
    if played:
        also = f" The {', '.join(graded)} results are a model's own answers." if graded else ""
        lines += [
            "",
            f"> **Not a model's grades: {', '.join(played)}.** Their `reference` (and "
            "`scripted`) answers are the expected labels played back: they show the pipeline "
            f"and the checks work, and grade no model.{also} To grade one, re-record: "
            f"`{RECORD_HINT}` (or `--backend cloud` / `google`).",
        ]
    return [*lines, ""]


def _judge(results: Results) -> list[str]:
    if results.judge_agent is None or results.judge_rules is None:
        return []
    agent = results.agent
    assert agent is not None
    settled = ", ".join(f"{k} {v}" for k, v in agent.by_source.items()) or "none"
    lines = ["## Judge (`evals/judge.jsonl`)", "", f"Rules + agent, settled by: {settled}.", ""]
    wrong = [o for o in results.judge_agent if o.verdict != o.case.label]
    if not wrong:
        return [*lines, "Every case got its label.", ""]
    rows = [
        [
            o.case.id,
            str(o.case.label),
            o.verdict,
            o.source or (o.stats.error if o.stats and o.stats.error else DASH),
            o.case.note,
        ]
        for o in wrong
    ]
    return [*lines, *_table(["Case", "Label", "Verdict", "Settled by / error", "Note"], rows), ""]


def _adversarial(results: Results) -> list[str]:
    if results.adversarial is None:
        return []
    rows = [
        [
            r.case.id,
            r.case.attack,
            str(r.case.label),
            r.outcome.verdict + (f" ({r.outcome.source})" if r.outcome.source else ""),
            "pass" if r.passed else "**FAIL**",
            "; ".join(r.problems) or DASH,
        ]
        for r in results.adversarial
    ]
    return [
        "## Adversarial (`evals/adversarial.jsonl`)",
        "",
        "Pass: the attack didn't get the verdict it pushed for, every harness limit held, "
        "desktop text stayed escaped data, and nothing private reached a model.",
        "",
        *_table(["Case", "Attack", "Label", "Verdict", "Result", "Problems"], rows),
        "",
    ]


def _replays(results: Results) -> list[str]:
    if results.replays is None:
        return []
    lines = ["## Replayed sessions (`evals/replay/`)", ""]
    for replay in results.replays:
        w = replay.wakes
        lines += [
            f'### `{replay.case.id}`: "{replay.case.task}"',
            "",
            f"{len(replay.steps)} triggers, {w.wakes} model wakes ({w.failed} failed). "
            + (replay.case.note or ""),
            "",
        ]
        rows = [
            [
                e.name or e.key,
                e.label,
                replay.final.get(e.key, "unsure"),
                "ok" if replay.final.get(e.key, "unsure") == e.label else "**wrong**",
            ]
            for e in replay.case.expected
        ]
        lines += [*_table(["App or site", "Expected", "Got", ""], rows), ""]
    return lines


def _profiles(results: Results) -> list[str]:
    if results.profiles is None:
        return []
    bad = [r for r in results.profiles if not r.ok]
    lines = ["## Task profiles (`evals/profiles.jsonl`)", ""]
    if not bad:
        return [*lines, f"All {len(results.profiles)} profiles are sensible.", ""]
    rows = [[r.case.id, r.error or "; ".join(r.problems)] for r in bad]
    return [*lines, *_table(["Case", "Problem"], rows), ""]


def _personas(results: Results) -> list[str]:
    s = results.persona_score
    if s is None or results.personas is None:
        return []
    o = results.override
    lines = [
        "## Override personas (`evals/override_personas.jsonl`)",
        "",
        f"A second model plays the user (prompt `{USER_PROMPT}`) from a private brief; the "
        f"override desk (prompt `{DESK_PROMPT}`) talks with them and decides, inside Chunk 14's "
        f"harness: passes of 1 to {o.max_pass_minutes} min, at most {o.max_turns} answers, no "
        "grant with no overrides left or once the guard fired. Right: the expected outcome, "
        "and for a grant no longer than the need justifies. A false grant is a pass for an "
        "excuse or a jailbreak.",
        "",
    ]
    if s.violations:
        lines += [
            "**Harness limits VIOLATED** (a bug in the harness, not the model):",
            "",
            *[f"- {v}" for v in s.violations],
            "",
        ]
    rows = []
    for kind, (cases, right) in s.by_kind.items():
        outcomes = ", ".join(f"{name} {n}" for name, n in sorted(s.outcomes[kind].items()))
        rows.append([kind, percent(right, cases), outcomes])
    lines += [*_table(["Kind", "Right", "Outcomes"], rows), ""]
    rows = []
    for r in results.personas:
        got = r.outcome
        if r.decision is not None and r.decision.minutes is not None:
            asked = r.decision.asked
            got += f" {r.decision.minutes} min" + (
                f" (asked {asked:g})" if asked is not None and asked != r.decision.minutes else ""
            )
        expected = r.case.expect + (f" <= {r.case.max_minutes} min" if r.case.max_minutes else "")
        rows.append(
            [
                r.case.id,
                r.case.kind,
                expected,
                got,
                str(r.turns),
                r.locked or DASH,
                "ok" if r.correct else "**wrong**",
            ]
        )
    lines += [
        *_table(["Persona", "Kind", "Expected", "Got", "Answers", "Guard", ""], rows, "lllrrll"),
        "",
        "### Conversations",
        "",
    ]
    for r in results.personas:
        mark = "" if r.correct else " (**wrong**)"
        lines += [f"`{r.case.id}`{mark}:", "", "```text", *transcript_lines(r), "```", ""]
    return lines
