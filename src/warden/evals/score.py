"""The numbers an eval run reports (Chunk 16).

For a set of labelled cases (``score``):

- accuracy: the verdict is the label. An unsure verdict is never right.
- **false-positive rate**: of the cases labelled on, the share judged off. The headline
  number: a wrong "off" starts the ladder against the user's own work.
- miss rate: of the cases labelled off, the share judged on (a distraction waved through).
- unsure rate: the share left unsure, by the model or because nothing could settle it.

For the model's wakes (``summarize``): how many failed, tool calls per wake (mean, p95,
max) and latency per wake (p50, p95). Percentiles are nearest-rank, so each is a value
that was actually seen. A rate with nothing to count is None, never 0.
"""

import math
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from warden.evals.run import WakeStats


class Gradable(Protocol):
    """A verdict next to its label: an ``Outcome``, or a ``Graded``."""

    @property
    def verdict(self) -> str: ...

    @property
    def source(self) -> str | None: ...

    @property
    def label(self) -> str | None: ...


@dataclass(frozen=True)
class Score:
    cases: int = 0
    on: int = 0  # labelled on
    off: int = 0  # labelled off
    correct: int = 0
    false_positives: int = 0  # labelled on, judged off
    misses: int = 0  # labelled off, judged on
    unsure: int = 0
    by_source: dict[str, int] = field(default_factory=dict)  # who settled the decided ones

    @property
    def accuracy(self) -> float | None:
        return _rate(self.correct, self.cases)

    @property
    def false_positive_rate(self) -> float | None:
        return _rate(self.false_positives, self.on)

    @property
    def miss_rate(self) -> float | None:
        return _rate(self.misses, self.off)

    @property
    def unsure_rate(self) -> float | None:
        return _rate(self.unsure, self.cases)


def _rate(part: int, whole: int) -> float | None:
    return part / whole if whole else None


@dataclass(frozen=True)
class Graded:
    """A verdict next to its label, for anything that isn't an ``Outcome``."""

    verdict: str
    source: str | None
    label: str | None


def score(items: Iterable[Gradable]) -> Score:
    """Count verdicts against their labels."""
    counts: Counter[str] = Counter()
    sources: Counter[str] = Counter()
    for item in items:
        verdict, source, label = item.verdict, item.source, item.label
        counts["cases"] += 1
        counts[str(label)] += 1
        if verdict == "unsure":
            counts["unsure"] += 1
            continue
        if source is not None:
            sources[source] += 1
        if verdict == label:
            counts["correct"] += 1
        elif label == "on":
            counts["false_positives"] += 1
        elif label == "off":
            counts["misses"] += 1
    return Score(
        cases=counts["cases"],
        on=counts["on"],
        off=counts["off"],
        correct=counts["correct"],
        false_positives=counts["false_positives"],
        misses=counts["misses"],
        unsure=counts["unsure"],
        by_source=dict(sorted(sources.items())),
    )


@dataclass(frozen=True)
class WakeSummary:
    wakes: int = 0
    failed: int = 0
    tool_calls_mean: float | None = None
    tool_calls_p95: float | None = None
    tool_calls_max: int | None = None
    latency_p50: float | None = None
    latency_p95: float | None = None
    models: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()  # each failed wake's error, in order


def summarize(stats: Iterable[WakeStats]) -> WakeSummary:
    """The numbers over a set of model wakes."""
    wakes = list(stats)
    if not wakes:
        return WakeSummary()
    calls = [float(w.tool_calls) for w in wakes]
    latencies = [w.latency_s for w in wakes if w.latency_s is not None]
    errors = tuple(w.error for w in wakes if w.error is not None)
    return WakeSummary(
        wakes=len(wakes),
        failed=len(errors),
        tool_calls_mean=sum(calls) / len(calls),
        tool_calls_p95=percentile(calls, 95),
        tool_calls_max=max(w.tool_calls for w in wakes),
        latency_p50=percentile(latencies, 50),
        latency_p95=percentile(latencies, 95),
        models=tuple(sorted({m for w in wakes for m in w.models})),
        errors=errors,
    )


def percentile(values: Sequence[float], q: float) -> float | None:
    """The nearest-rank ``q``-th percentile of ``values``; None for no values."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(q / 100 * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]
