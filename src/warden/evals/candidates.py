"""Unlabelled judge cases from the user's own sessions, for the user to label (Chunk 16).

``warden-eval candidates`` walks recordings (``tests/fixtures/sessions/*`` by default) and
the sessions in Warden's database through the daemon's pipeline (``replay.walk``), and
turns each question the judge would have been asked into a case with ``"label": null``:
every app at a session's start, every new app, and every new site in the focused tab.
What the rules settle without a model (background helpers, browsers, terminals) is left
out: there is nothing to label. Each candidate keeps its session's task and profile.

Everything taken from a session is redacted first (AGENTS.md rule 6): the task, names,
titles and markers through ``warden.redact.redact``, the tab's path through
``redact_path`` (no query or fragment). Real app ids are dropped; a case makes its own from
the name. The candidates file (``evals/candidates.jsonl``) is git-ignored: it holds the
user's own window titles.

A candidate's id hashes what the judge would see, so running the helper again finds the
same ids: ``merge`` adds only new ones and keeps the labels already filled in,
``set_label`` sets one (``warden-eval label``, the window's Labels tab), and ``accept``
moves the labelled ones into ``evals/judge.jsonl``.
"""

import hashlib
import json
import tempfile
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Literal

from warden.agent.loop import Agent
from warden.agent.tools import Scene
from warden.config import AgentConfig
from warden.evals.cases import (
    CaseApp,
    CaseProfile,
    CaseTab,
    JudgeCase,
    Label,
    dump_case,
    load_cases,
    profile_lists,
)
from warden.evals.replay import walk
from warden.models import App, AppTable, Trigger, Verdict
from warden.redact import redact, redact_path
from warden.store import Recording, Store, load_recording

_SLUG_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789"


def from_recording(recording: Recording, source: str, config: AgentConfig) -> list[JudgeCase]:
    """The questions the judge would have been asked during ``recording``, unlabelled."""
    state = recording.session
    task = redact(state.task.task, 200) or "?"
    profile = _redacted_profile(profile_lists(state.task))
    rules = Agent(None, config)
    found: dict[str, JudgeCase] = {}
    for trigger, raw, tab in walk(recording, lambda: state):
        cases: list[JudgeCase] = []
        if trigger.kind in ("session_start", "new_app"):
            apps = (
                raw.apps
                if trigger.kind == "session_start"
                else [a for a in raw.apps if a.app_id == trigger.app_id]
            )
            for app in apps:
                if _settled_by_rule(rules, app, trigger, raw.ts, recording):
                    continue
                cases.append(_app_case(task, profile, app, raw.ts, trigger, source))
        if trigger.kind == "tab_change" and trigger.app_id:
            detail = trigger.detail
            cases.append(
                _case(
                    task,
                    profile,
                    source,
                    tab=CaseTab(
                        domain=trigger.app_id,
                        path=redact_path(str(detail.get("path") or "/")),
                        title=redact(str(detail.get("title") or "")) or "",
                    ),
                )
            )
        elif trigger.kind == "session_start" and tab is not None and tab.focused and tab.domain:
            cases.append(
                _case(
                    task,
                    profile,
                    source,
                    tab=CaseTab(domain=tab.domain, path=tab.path, title=tab.title),
                )
            )
        for case in cases:
            found.setdefault(case.id, case)
    return list(found.values())


def _settled_by_rule(
    rules: Agent, app: App, trigger: Trigger, now: float, recording: Recording
) -> bool:
    empty = recording.session.task.model_copy(
        update={"allowed_apps": [], "allowed_domains": [], "keywords": [], "forbidden": []}
    )
    scene = Scene(
        table=AppTable(ts=now, apps=[app]),
        state=recording.session.model_copy(update={"task": empty, "verdicts": {}, "passes": []}),
        now=now,
    )
    settled = rules.cheap(app.app_id, trigger, scene)
    return isinstance(settled, Verdict) and settled.source == "rule"


def _app_case(
    task: str,
    profile: CaseProfile | None,
    app: App,
    now: float,
    trigger: Trigger,
    source: str,
) -> JudgeCase:
    case_app = CaseApp(
        name=redact(app.name) or "?",
        title=redact(app.title),
        cpu_pct=round(app.cpu_pct, 1),
        gpu_pct=None if app.gpu_pct is None else round(app.gpu_pct, 1),
        rss_mb=round(app.rss_mb),
        running_s=max(0.0, round(now - app.first_seen)),
        is_game_likely=app.is_game_likely,
        game_markers=[m for m in (redact(m) for m in app.game_markers) if m],
        focused=app.focused,
        own_scope=app.own_scope,
    )
    kind: Literal["session_start"] | None = (
        "session_start" if trigger.kind == "session_start" else None
    )
    return _case(task, profile, source, app=case_app, trigger=kind)


def _case(
    task: str,
    profile: CaseProfile | None,
    source: str,
    *,
    app: CaseApp | None = None,
    tab: CaseTab | None = None,
    trigger: Literal["session_start"] | None = None,
) -> JudgeCase:
    seen = {
        "task": task,
        "profile": None if profile is None else profile.model_dump(),
        "app": None if app is None else app.model_dump(exclude={"cpu_pct", "rss_mb", "running_s"}),
        "tab": None if tab is None else tab.model_dump(),
    }
    digest = hashlib.sha256(json.dumps(seen, sort_keys=True).encode()).hexdigest()[:8]
    name = app.name if app is not None else tab.domain if tab is not None else "case"
    slug = "".join(c if c in _SLUG_CHARS else "-" for c in name.lower()).strip("-")[:30]
    return JudgeCase(
        id=f"{slug or 'case'}-{digest}",
        task=task,
        profile=profile,
        app=app,
        tab=tab,
        trigger=trigger,
        label=None,
        source=source,
    )


def _redacted_profile(profile: CaseProfile | None) -> CaseProfile | None:
    if profile is None:
        return None
    lists = {
        name: [e for e in (redact(entry) for entry in entries) if e]
        for name, entries in profile.model_dump().items()
    }
    return CaseProfile(**lists)


def from_db(
    path: Path, config: AgentConfig, *, sessions: Sequence[str] | None = None
) -> list[JudgeCase]:
    """Candidates from the sessions in Warden's database at ``path`` (all of them, or the
    ``sessions`` named, by id or id prefix). A missing file gives none and isn't created."""
    if not path.is_file():
        return []
    found: dict[str, JudgeCase] = {}
    with Store(path) as store:
        ids = [record.state.session_id for record in store.sessions()]
        if sessions is not None:
            ids = [i for i in ids if any(i.startswith(s) for s in sessions)]
        for session_id in ids:
            with tempfile.TemporaryDirectory(prefix="warden-eval-") as tmp:
                store.record_session(Path(tmp) / "session", session_id)
                recording = load_recording(Path(tmp) / "session")
            for case in from_recording(recording, f"db:{session_id[:8]}", config):
                found.setdefault(case.id, case)
    return list(found.values())


def merge(path: Path, new: Iterable[JudgeCase], judge: Path) -> int:
    """Add the cases in ``new`` to the candidates file at ``path``, except ids already
    there (their labels are kept) or already in ``judge``. Returns how many were added."""
    have = load_cases(path, labelled=False) if path.exists() else []
    taken = {c.id for c in have}
    if judge.exists():
        taken |= {c.id for c in load_cases(judge, labelled=False)}
    added: list[JudgeCase] = []
    for case in new:
        if case.id not in taken:
            taken.add(case.id)
            added.append(case)
    _write(path, [*have, *added])
    return len(added)


def accept(candidates: Path, judge: Path) -> tuple[int, int]:
    """Move the labelled candidates into ``judge``. Returns (moved, left unlabelled)."""
    have = load_cases(candidates, labelled=False) if candidates.exists() else []
    labelled = load_cases(judge, labelled=False) if judge.exists() else []
    taken = {c.id for c in labelled}
    moved = [c for c in have if c.label is not None and c.id not in taken]
    left = [c for c in have if c.label is None]
    if moved:
        before = judge.read_text(encoding="utf-8") if judge.exists() else ""
        if before and not before.endswith("\n"):
            before += "\n"
        _write(judge, [], prefix=before + "".join(dump_case(c) + "\n" for c in moved))
    _write(candidates, left)
    return len(moved), len(left)


def set_label(candidates: Path, case_id: str, label: Label | None) -> bool:
    """Set the label of the candidate ``case_id`` (None clears it) and write the file whole,
    as ``accept`` does. False, with the file untouched, when there is no such candidate."""
    have = load_cases(candidates, labelled=False) if candidates.exists() else []
    if not any(c.id == case_id for c in have):
        return False
    _write(
        candidates,
        [c.model_copy(update={"label": label}) if c.id == case_id else c for c in have],
    )
    return True


def _write(path: Path, cases: Sequence[JudgeCase], *, prefix: str = "") -> None:
    """Write the file whole, never half: ``prefix`` then one line per case."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    text = prefix + "".join(dump_case(c) + "\n" for c in cases)
    partial.write_text(text, encoding="utf-8")
    partial.replace(path)
