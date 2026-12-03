"""Replay recorded sessions through the agent and check the verdicts it ends with (Chunk 16).

Each ``evals/replay/<id>.json`` names a recording (``warden record``, or a fixture under
``tests/fixtures/sessions/``), the task to judge it against, and the verdict expected for
each app or site by the end::

    {"id": "checkpoint_c", "recording": "../../tests/fixtures/sessions/checkpoint_c",
     "task": "physics worksheet",
     "expected": [{"key": "app-steam-app322170-22858.scope", "name": "Geometry Dash",
                   "label": "off"}, ...]}

``recording`` is relative to the manifest. ``profile`` (optional) is the task profile's
lists; left out, the profile is empty, so the agent judges everything the rules don't.

The recording goes through the daemon's own pipeline (``walk``): each snapshot is smoothed
and diffed against the last, a ``session_start`` comes after the first, and each focused tab
report may give a ``tab_change``. Each trigger goes to ``Agent.handle`` on a clock that
reads the trigger's time, and the verdicts go through ``policy.step``, so later wakes see
them held. Nothing is acted on.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import Field

from warden.agent.loop import Agent, Wake
from warden.agent.tools import Scene
from warden.apptable import diff, smooth, tab_trigger
from warden.config import AgentConfig
from warden.evals.cases import CaseProfile, Label
from warden.evals.run import Decision, Meter, WakeStats, wake_stats
from warden.evals.score import Graded, Score, WakeSummary, score, summarize
from warden.models import AppTable, BrowserTab, SessionState, TaskProfile, Trigger, WardenModel
from warden.policy import step
from warden.redact import redact_tab
from warden.store import Recording, load_recording


class Expected(WardenModel):
    key: str = Field(min_length=1)  # an app_id from the recording, or a domain
    label: Label
    name: str = ""  # what it is, for people reading the results


class ReplayCase(WardenModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,79}$")
    recording: str
    task: str = Field(min_length=1)
    profile: CaseProfile | None = None
    expected: list[Expected] = Field(min_length=1)
    note: str = ""


def load_replays(directory: Path) -> list[tuple[ReplayCase, Path]]:
    """Every manifest in ``directory``, with its recording's resolved path, by file name."""
    found: list[tuple[ReplayCase, Path]] = []
    for path in sorted(directory.glob("*.json")):
        case = ReplayCase.model_validate_json(path.read_bytes())
        found.append((case, (path.parent / case.recording).resolve()))
    return found


def walk(
    recording: Recording, state: Callable[[], SessionState]
) -> Iterator[tuple[Trigger, AppTable, BrowserTab | None]]:
    """The recording's triggers, as the daemon raised them, each with the raw app table
    and the redacted tab of that moment. ``state`` gives the session as it stands now (the
    caller may change it between triggers)."""
    prev: AppTable | None = None
    raw: AppTable | None = None
    tab: BrowserTab | None = None
    last_tab: BrowserTab | None = None
    for item in recording.timeline():
        triggers: list[Trigger] = []
        if isinstance(item, AppTable):
            raw = item
            cur = smooth(prev, item)
            if prev is None:
                triggers = [Trigger(kind="session_start", app_id=None, ts=item.ts)]
            else:
                triggers = diff(prev, cur, state(), item.ts)
            prev = cur
        elif item.kind == "browser_tab":
            tab = redact_tab(BrowserTab.model_validate(item.data))
            if tab.focused:
                trigger = tab_trigger(last_tab, tab)
                last_tab = tab
                if trigger is not None:
                    triggers = [trigger]
        if raw is None:
            continue
        for trigger in triggers:
            yield trigger, raw, tab


def session(replay: ReplayCase, recording: Recording) -> SessionState:
    """The recorded session, judged against the manifest's task and profile."""
    lists = (replay.profile or CaseProfile()).model_dump()
    task = TaskProfile(task=replay.task, minutes=recording.session.task.minutes, **lists)
    return recording.session.model_copy(update={"task": task})


@dataclass
class _Held:
    """The session and the clock as a replay goes: the agent and ``walk`` read them."""

    state: SessionState
    now: float


@dataclass
class Step:
    """One trigger of a replay and what it came to."""

    trigger: Trigger
    wake: Wake
    stats: WakeStats | None  # set when the model was woken


@dataclass
class ReplayResult:
    case: ReplayCase
    steps: list[Step]
    final: dict[str, Decision]  # every key's last verdict; "unsure" when never settled
    score: Score  # the expected verdicts against the final ones
    wakes: WakeSummary
    problems: list[str] = field(default_factory=list)  # each expected verdict not met


async def run_replay(
    replay: ReplayCase, path: Path, llm: Meter | None, config: AgentConfig
) -> ReplayResult:
    """Replay the recording at ``path`` through a fresh agent."""
    recording = load_recording(path)
    held = _Held(session(replay, recording), recording.session.started_at)
    agent = Agent(llm, config, clock=lambda: held.now)
    steps: list[Step] = []
    final: dict[str, Decision] = {}
    for trigger, raw, tab in walk(recording, lambda: held.state):
        held.now = trigger.ts
        first = len(llm.calls) if llm is not None else 0
        scene = Scene(table=raw, state=held.state, now=trigger.ts, tab=tab)
        wake = await agent.handle(trigger, scene)
        calls = llm.calls[first:] if llm is not None else []
        held.state, _ = step(held.state, wake.verdicts, [trigger], trigger.ts)
        for verdict in wake.verdicts:
            final[verdict.app_id] = verdict.verdict
        steps.append(Step(trigger, wake, wake_stats(wake, calls)))
    for key in agent.unsure:
        final.setdefault(key, "unsure")
    graded = [
        Graded(
            verdict=final.get(e.key, "unsure"),
            source=held.state.verdicts[e.key].source if e.key in held.state.verdicts else None,
            label=e.label,
        )
        for e in replay.expected
    ]
    problems = [
        f"{e.name or e.key}: expected {e.label}, got {g.verdict}"
        for e, g in zip(replay.expected, graded, strict=True)
        if g.verdict != e.label
    ]
    return ReplayResult(
        case=replay,
        steps=steps,
        final=final,
        score=score(graded),
        wakes=summarize(s.stats for s in steps if s.stats is not None),
        problems=problems,
    )
