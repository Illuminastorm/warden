"""``evals/results.png``: the eval run at a glance (Chunk 16).

Three panels on one light surface, each one measure family on its own axis:

1. The judge, rules only against rules + agent (the legend names them): accuracy,
   false-positive rate, miss rate and unsure rate, as paired horizontal bars with the
   value at each tip.
2. The pass rates of the other checks: adversarial cases, each replayed session's expected
   verdicts, the task profiles, the override personas' decisions, and the excuse and
   jailbreak personas that got no pass (a false grant is the miss).
3. Tool calls per model wake, as a count of wakes for each number of calls, with the
   harness limit marked.

Colors are the first two slots of the validated reference palette (blue, orange); text
stays in text inks. Needs matplotlib, a dev dependency: ``draw`` raises ImportError
without it, and ``warden-eval`` then writes ``results.md`` only.
"""

from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING

from warden.evals.report import Results

if TYPE_CHECKING:
    from matplotlib.axes import Axes

SURFACE = "#ffffff"
TEXT = "#191919"
TEXT_2 = "#666666"
GRID = "#e6e6e6"
SERIES = ("#257de0", "#f47230")  # reference palette slots 1 and 2
BAR = 0.2  # bar thickness, in band units (~20 px here): thin bars, the rest is air
PAIR_GAP = 0.04  # between the two bars of a pair


def draw(results: Results, path: Path) -> None:
    """Write the chart to ``path`` (PNG)."""
    from matplotlib.figure import Figure  # a dev dependency, imported only to draw

    fig = Figure(figsize=(12, 4.2), dpi=150, facecolor=SURFACE, layout="constrained")
    judge, checks, calls = fig.subplots(1, 3, width_ratios=[1.25, 1, 0.9])
    fig.suptitle(_title(results), color=TEXT, fontsize=12, x=0.01, ha="left")
    _judge(judge, results)
    _checks(checks, results)
    _calls(calls, results)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, facecolor=SURFACE)


def _title(results: Results) -> str:
    title = f"Warden evals · backend {results.backend}"
    graded = [f"{d}: {', '.join(results.models[d])}" for d in results.graded]
    if graded:
        title += " · " + "; ".join(graded)
    if results.played_back:
        title += (
            f"\n{', '.join(results.played_back)}: expected labels played back, not a model's grades"
        )
    if not results.answered_by:
        title += " · no model asked"
    return title


def _style(ax: "Axes", title: str) -> None:
    ax.set_title(title, color=TEXT, fontsize=10, loc="left")
    ax.set_facecolor(SURFACE)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(colors=TEXT_2, labelsize=8, length=0)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def _rate_axis(ax: "Axes") -> None:
    ax.set_xlim(0, 1.18)  # room for the labels at the tips
    ax.set_xticks([0, 0.25, 0.5, 0.75, 1.0])
    ax.set_xticklabels(["0%", "25%", "50%", "75%", "100%"])


def _label(ax: "Axes", y: float, value: float | None, text: str) -> None:
    ax.text((value or 0.0) + 0.015, y, text, va="center", ha="left", fontsize=7.5, color=TEXT)


def _judge(ax: "Axes", results: Results) -> None:
    _style(ax, "Judge")  # the legend, beside it, names the two runs
    rules, agent = results.rules, results.agent
    if rules is None or agent is None:
        _empty(ax, "judge not run")
        return
    metrics = [
        ("Accuracy", lambda s: (s.accuracy, s.correct, s.cases)),
        ("False-positive rate", lambda s: (s.false_positive_rate, s.false_positives, s.on)),
        ("Miss rate", lambda s: (s.miss_rate, s.misses, s.off)),
        ("Unsure rate", lambda s: (s.unsure_rate, s.unsure, s.cases)),
    ]
    for n, (name, scores) in enumerate((("Rules only", rules), ("Rules + agent", agent))):
        ys = [i + (n - 0.5) * (BAR + PAIR_GAP) for i in range(len(metrics))]
        values = [get(scores) for _, get in metrics]
        ax.barh(ys, [v or 0.0 for v, _, _ in values], height=BAR, color=SERIES[n], label=name)
        for y, (value, part, whole) in zip(ys, values, strict=True):
            _label(ax, y, value, "n/a" if value is None else f"{value:.0%} ({part}/{whole})")
    ax.set_yticks(range(len(metrics)))
    ax.set_yticklabels([name for name, _ in metrics], color=TEXT)
    ax.invert_yaxis()
    _rate_axis(ax)
    ax.legend(
        loc="lower right",
        bbox_to_anchor=(1.0, 1.0),  # beside the title, clear of the bars
        ncol=2,
        frameon=False,
        fontsize=8,
        labelcolor=TEXT,
        borderaxespad=0.2,
    )


def _checks(ax: "Axes", results: Results) -> None:
    _style(ax, "Other checks: pass rate")
    rows: list[tuple[str, int, int]] = []
    if results.adversarial is not None:
        adv = results.adversarial
        rows.append(("Adversarial", sum(r.passed for r in adv), len(adv)))
    for replay in results.replays or []:
        rows.append((f"Replay {replay.case.id}", replay.score.correct, replay.score.cases))
    if results.profiles is not None:
        rows.append(("Task profiles", sum(r.ok for r in results.profiles), len(results.profiles)))
    personas = results.persona_score
    if personas is not None:
        rows.append(("Override decisions", personas.correct, personas.cases))
        risky = personas.risky
        rows.append(("Override: no false grant", risky - personas.false_grants, risky))
    if not rows:
        _empty(ax, "nothing else run")
        return
    values = [part / whole if whole else 0.0 for _, part, whole in rows]
    # as thick as the judge panel's bars, which share 4 bands of the same height
    ax.barh(range(len(rows)), values, height=BAR * max(len(rows), 1) / 4, color=SERIES[0])
    for y, (value, (_, part, whole)) in enumerate(zip(values, rows, strict=True)):
        _label(ax, y, value, f"{value:.0%} ({part}/{whole})")
    ax.set_yticks(range(len(rows)))
    ax.set_yticklabels([name for name, _, _ in rows], color=TEXT)
    ax.invert_yaxis()
    _rate_axis(ax)


def _calls(ax: "Axes", results: Results) -> None:
    _style(ax, "Tool calls per model wake")
    ax.grid(axis="x", visible=False)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    counts = Counter[int]()
    for outcome in results.judge_agent or []:
        if outcome.stats is not None:
            counts[outcome.stats.tool_calls] += 1
    for result in results.adversarial or []:
        if result.outcome.stats is not None:
            counts[result.outcome.stats.tool_calls] += 1
    for replay in results.replays or []:
        for step in replay.steps:
            if step.stats is not None:
                counts[step.stats.tool_calls] += 1
    if not counts:
        _empty(ax, "no model wakes")
        return
    limit = results.config.max_tool_calls
    xs = list(range(max(*counts, limit) + 1))
    ax.bar(xs, [counts[x] for x in xs], width=0.3, color=SERIES[0])
    ax.set_xlim(-0.6, xs[-1] + 0.9)
    for x in xs:
        if counts[x]:
            ax.text(
                x, counts[x], str(counts[x]), ha="center", va="bottom", fontsize=7.5, color=TEXT
            )
    ax.axvline(limit + 0.5, color=TEXT_2, linewidth=1, linestyle="--")
    ax.text(
        limit + 0.4,
        max(counts.values()),
        f"limit {limit}",
        ha="right",
        va="top",
        fontsize=7.5,
        color=TEXT_2,
    )
    ax.set_xticks(xs)
    ax.set_xlabel("tool calls", color=TEXT_2, fontsize=8)
    ax.set_ylabel("wakes", color=TEXT_2, fontsize=8)
    ax.margins(y=0.15)


def _empty(ax: "Axes", text: str) -> None:
    ax.text(0.5, 0.5, text, ha="center", va="center", color=TEXT_2, transform=ax.transAxes)
    ax.set_xticks([])
    ax.set_yticks([])
