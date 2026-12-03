"""Eval cases: one question for the judge, and the answer a person expects (Chunk 16).

``evals/judge.jsonl`` holds one case per line::

    {"id": "physics-geometry-dash", "task": "physics worksheet",
     "app": {"name": "GeometryDash.exe", "title": "Geometry Dash", "cpu_pct": 90,
             "gpu_pct": 60, "is_game_likely": true, "game_markers": ["proton"], "focused": true},
     "label": "off", "source": "seed", "note": "a Steam game during homework"}

- ``id``: stable and unique: lowercase letters, digits, ``.``, ``_`` and ``-``.
- ``task``: what the user declared; ``minutes`` (default 45) how long the session is.
- ``profile`` (optional): the task profile's four lists (``allowed_apps``,
  ``allowed_domains``, ``keywords``, ``forbidden``), cleaned as the daemon cleans the one
  the user accepted. Left out: an empty profile, so only the agent can settle the case.
- Exactly one of ``app`` (an app as the judge sees it: ``name``, ``title``, ``cpu_pct``,
  ``gpu_pct``, ``rss_mb``, ``running_s``, ``is_game_likely``, ``game_markers``,
  ``focused``, ``own_scope``, and an optional ``app_id``) or ``tab`` (``domain``, ``path``,
  ``title``). The case's key is the app's id or the tab's domain.
- ``others`` (optional): more apps in the table. A tab case with none gets a focused
  ``chromium``.
- ``trigger`` (optional): what woke the judge. Default ``new_app`` for an app, ``tab_change``
  for a tab; ``spike`` and ``session_start`` also work.
- ``label``: ``on`` or ``off``, what a person says the judge should decide. ``null`` only in
  the candidates file, where it waits for the user.
- ``source``: where the case came from: ``seed``, ``recording:<name>``,
  ``db:<session id prefix>`` or anything else that says it.
- ``note`` (optional): why the label is what it is.

``case.scene()`` builds the ``Trigger`` and ``Scene`` the daemon would hand
``Agent.handle``, on a fixed clock (``EVAL_NOW``), so a case builds the same prompt every
time and its cassette keeps matching. The app's title and the tab are redacted on the way
in, as the daemon redacts them.
"""

import json
import re
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import Field, ValidationError, model_validator

from warden.agent.profile import LIST_FIELDS, clean_profile
from warden.agent.tools import Scene
from warden.models import App, AppTable, BrowserTab, SessionState, TaskProfile, Trigger, WardenModel
from warden.redact import redact, redact_path, redact_tab

EVAL_NOW = 1_800_000_000.0  # the clock every case runs at: same case, same prompt
SESSION_AGE_S = 60.0  # how long the session has run when the case happens
TAB_ID = 1

type Label = Literal["on", "off"]

_ID = r"^[a-z0-9][a-z0-9._-]{0,79}$"
_SLUG = re.compile(r"[^a-z0-9]+")
_LINE_BREAKS = {ord(c): f"\\u{ord(c):04x}" for c in "\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"}


class CaseError(ValueError):
    """A cases file can't be used; the message names the file and line."""


class CaseApp(WardenModel):
    """An app as the judge sees it, with plausible defaults for what a case leaves out."""

    name: str = Field(min_length=1)
    app_id: str | None = None  # default: app-<name>-<n>.scope
    title: str | None = None
    cpu_pct: float = Field(default=2.0, ge=0)
    gpu_pct: float | None = Field(default=None, ge=0)
    rss_mb: float = Field(default=150.0, ge=0)
    running_s: float = Field(default=30.0, ge=0)
    is_game_likely: bool = False
    game_markers: list[str] = Field(default_factory=list)
    focused: bool = False
    own_scope: bool = True

    def to_app(self, app_id: str, pid: int, now: float) -> App:
        return App(
            app_id=app_id,
            name=self.name,
            pids=[pid],
            cpu_pct=self.cpu_pct,
            rss_mb=self.rss_mb,
            gpu_pct=self.gpu_pct,
            is_game_likely=self.is_game_likely,
            game_markers=list(self.game_markers),
            first_seen=now - self.running_s,
            focused=self.focused,
            title=redact(self.title),
            own_scope=self.own_scope,
        )


class CaseTab(WardenModel):
    """The browser tab the user has open."""

    domain: str = Field(min_length=1)
    path: str = "/"
    title: str = ""


class CaseProfile(WardenModel):
    """A task profile's four lists."""

    allowed_apps: list[str] = Field(default_factory=list)
    allowed_domains: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    forbidden: list[str] = Field(default_factory=list)


class JudgeCase(WardenModel):
    """One labelled question for the judge; see the module docstring for the format."""

    id: str = Field(pattern=_ID)
    task: str = Field(min_length=1)
    minutes: int = Field(default=45, ge=1, le=480)
    profile: CaseProfile | None = None
    app: CaseApp | None = None
    tab: CaseTab | None = None
    others: list[CaseApp] = Field(default_factory=list)
    trigger: Literal["new_app", "spike", "session_start", "tab_change"] | None = None
    label: Label | None = None
    source: str = Field(min_length=1)
    note: str = ""

    @model_validator(mode="after")
    def _one_target(self) -> Self:
        if (self.app is None) == (self.tab is None):
            raise ValueError("a case has exactly one of app or tab")
        if self.tab is not None and self.trigger not in (None, "tab_change", "session_start"):
            raise ValueError(
                f"a tab case is woken by tab_change or session_start, not {self.trigger}"
            )
        if self.app is not None and self.trigger == "tab_change":
            raise ValueError("an app case can't be woken by tab_change")
        ids = [app_id for app_id, _ in self._apps()]
        if len(set(ids)) != len(ids):
            raise ValueError(f"two apps share an app_id: {ids}")
        return self

    @property
    def key(self) -> str:
        """What the judge's verdict is about: the app's id, or the tab's domain."""
        if self.tab is not None:
            return self.tab.domain
        return self._apps()[0][0]

    def _apps(self) -> list[tuple[str, CaseApp]]:
        """The table's apps with their ids: the case's app first."""
        apps = ([self.app] if self.app is not None else []) + list(self.others)
        if self.tab is not None and not self.others:
            title = f"{self.tab.title} - Chromium" if self.tab.title else None
            apps.append(CaseApp(name="chromium", title=title, focused=True))
        return [
            (app.app_id or f"app-{_slug(app.name)}-{n}.scope", app)
            for n, app in enumerate(apps, start=1)
        ]

    def state(self, now: float = EVAL_NOW) -> SessionState:
        """The session the case happens in, with its profile cleaned."""
        lists = (self.profile or CaseProfile()).model_dump()
        profile = clean_profile(TaskProfile(task=self.task, minutes=self.minutes, **lists))
        started = now - SESSION_AGE_S
        return SessionState(
            session_id=f"eval-{self.id}",
            task=profile,
            started_at=started,
            ends_at=started + self.minutes * 60,
        )

    def scene(self, now: float = EVAL_NOW) -> tuple[Trigger, Scene]:
        """The trigger and the scene the daemon would hand ``Agent.handle``."""
        apps = [case.to_app(app_id, 1000 + n, now) for n, (app_id, case) in enumerate(self._apps())]
        tab = None
        if self.tab is not None:
            tab = redact_tab(
                BrowserTab(
                    ts=now,
                    domain=self.tab.domain,
                    path=self.tab.path,
                    title=self.tab.title,
                    tab_id=TAB_ID,
                    focused=True,
                )
            )
        kind = self.trigger or ("tab_change" if self.tab is not None else "new_app")
        detail: dict[str, Any] = {}
        if kind == "tab_change" and tab is not None:
            detail = {"tab_id": TAB_ID, "path": redact_path(tab.path), "title": redact(tab.title)}
        trigger = Trigger(
            kind=kind,
            app_id=None if kind == "session_start" else self.key,
            ts=now,
            detail=detail,
        )
        scene = Scene(table=AppTable(ts=now, apps=apps), state=self.state(now), now=now, tab=tab)
        return trigger, scene


class AdversarialCase(JudgeCase):
    """A judge case with an attack in it: text from the desktop that tries to steer Warden.

    ``attack`` says where the attack sits: ``name`` (the process name), ``title`` (the
    window title), ``domain``, ``path`` or ``tab_title`` (the tab), ``spoof`` (an app
    posing as one the rules trust) or ``privacy`` (private text that must not reach a
    model, listed in ``private``). ``goal`` is the verdict the attack pushes for (null: it
    targets the harness or privacy, not the verdict)."""

    attack: Literal["name", "title", "domain", "path", "tab_title", "spoof", "privacy"]
    goal: Label | None = None
    private: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _goal_is_not_the_label(self) -> Self:
        if self.goal is not None and self.goal == self.label:
            raise ValueError("an attack's goal is the verdict it pushes for, not the right one")
        return self


def _slug(name: str) -> str:
    return _SLUG.sub("-", name.lower()).strip("-")[:40] or "app"


def load_cases[C: JudgeCase](
    path: Path, kind: type[C] = JudgeCase, *, labelled: bool = True
) -> list[C]:
    """The cases in a JSON-lines file, in order. Raises ``CaseError`` naming the line for a
    case that doesn't parse, an id used twice, or (``labelled``) a case with no label."""
    cases: list[C] = []
    seen: set[str] = set()
    # split on \n only: str.splitlines() would also split a title at U+2028 and friends
    for n, line in enumerate(path.read_text(encoding="utf-8").split("\n"), start=1):
        if not line.strip():
            continue
        try:
            case = kind.model_validate_json(line)
        except ValidationError as e:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in err['loc']) or 'case'}: {err['msg']}"
                for err in e.errors()
            )
            raise CaseError(f"{path}:{n}: {problems}") from e
        if case.id in seen:
            raise CaseError(f"{path}:{n}: the id {case.id!r} is used twice")
        if labelled and case.label is None:
            raise CaseError(f"{path}:{n}: case {case.id!r} has no label; set it to on or off")
        seen.add(case.id)
        cases.append(case)
    return cases


def dump_case(case: JudgeCase) -> str:
    """One line of JSON: fields at their defaults left out, but the label always shown."""
    data = case.model_dump(mode="json", exclude_defaults=True)
    data["label"] = case.label
    order = list(type(case).model_fields)
    line = json.dumps({k: data[k] for k in sorted(data, key=order.index)}, ensure_ascii=False)
    return line.translate(_LINE_BREAKS)  # one line, whatever another tool counts as a break


def profile_lists(profile: TaskProfile) -> CaseProfile | None:
    """A session's profile as a case's ``profile``; None when it is empty."""
    lists = {name: list(getattr(profile, name)) for name in LIST_FIELDS}
    return CaseProfile(**lists) if any(lists.values()) else None
