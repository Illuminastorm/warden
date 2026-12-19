"""The judge's tools, and the harness that constrains them (Chunk 13).

The model judges; the policy ladder (``warden.policy``) acts. So the model gets tools to look
at the desktop and to record verdicts, plus two gentle acts, and nothing that freezes,
closes or redirects anything:

- observe: ``list_apps()``, ``inspect_app(app_id)``, ``get_focus()``, ``get_browser_tab()``,
  ``get_session()``.
- decide: ``remember_verdict(app_id, verdict, reason)``.
- act: ``notify(app_id, message)`` sets the wording of the ladder's nudges for an app judged
  off (the ladder still decides when they go out), and ``thaw_app(app_id, reason)`` lets a
  frozen app go (it records an "on" verdict, so the ladder thaws it).

The harness, not the prompt, enforces the rules: an allowlist of tools, at most
``max_tool_calls`` calls per wake (past that every call is refused and the wake ends), keys
the model may judge (an app in the table or the open tab's domain), one verdict and one
message per key, and an act only where it makes sense (a message only for an app judged off,
a thaw only for a frozen app). Every string the model sends back is redacted and capped.

``Harness`` is pure: it reads a ``Scene`` (what the daemon knew when the wake started) and
returns tool results as text. Everything it says about the desktop is redacted data inside
JSON, with ``<`` and ``>`` escaped, so a window title or process name can't pose as an
instruction or close a delimiter (AGENTS.md rules 5 and 6).
"""

import json
import math
from dataclasses import dataclass, field
from typing import Any, Literal

from warden.agent.profile import SHELL_APPS, app_key
from warden.apptable import PAGE_SITES, is_page_key, to_prompt, web_key
from warden.llm import Tool, ToolCall
from warden.models import Action, App, AppTable, BrowserTab, SessionState, Verdict
from warden.redact import alias_map, redact

MAX_REASON = 120
MAX_MESSAGE = 140

_ESCAPES = {ord(c): f"\\u{ord(c):04x}" for c in ("<", ">", "\u2028", "\u2029")}

type Outcome = tuple[str, bool]  # (what the model reads, whether it was an error)


def data(value: Any) -> str:
    """``value`` as one line of JSON a model reads as data: ``<``/``>`` escaped."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True).translate(_ESCAPES)


@dataclass(frozen=True)
class Scene:
    """What the daemon knew when a wake started."""

    table: AppTable
    state: SessionState
    now: float
    tab: BrowserTab | None = None  # the last tab the extension reported, redacted
    focus_adapter: bool = True  # False: nothing reports which window is focused
    page_sites: tuple[str, ...] = PAGE_SITES  # sites judged page by page ([browser])

    @property
    def site(self) -> str:
        """The key of the page the open tab shows (``web_key``); "" for none."""
        return web_key(self.tab, self.page_sites) if self.tab is not None else ""

    def app(self, app_id: str) -> App | None:
        return next((app for app in self.table.apps if app.app_id == app_id), None)

    def known(self) -> set[str]:
        """What a verdict may be about: the apps in the table and the open tab's page
        (its domain, or on a page site the page: ``site``)."""
        keys = {app.app_id for app in self.table.apps}
        if self.site:
            keys.add(self.site)
        return keys

    def to_model(self, text: str) -> str:
        """``text`` with each app id that needs one replaced by its alias (``prompt_id``)."""
        for real, alias in alias_map(app.app_id for app in self.table.apps).items():
            text = text.replace(real, alias)
        return text

    def from_model(self, key: str) -> str:
        """The real app id behind an alias the model used; anything else unchanged."""
        back = {alias: real for real, alias in alias_map(a.app_id for a in self.table.apps).items()}
        return back.get(key, key)

    def scope(self, key: str) -> Literal["app", "domain", "page"]:
        if key and key == self.site and self.app(key) is None:
            return "page" if is_page_key(key) else "domain"
        return "app"


def _key(**extra: Any) -> dict[str, Any]:
    return {
        "app_id": {"type": "string", "description": "an app_id from <apps>, or the <tab>'s key"},
        **extra,
    }


TOOLS: list[Tool] = [
    Tool(
        name="list_apps",
        description="The running apps, busiest first, as in <apps>.",
    ),
    Tool(
        name="inspect_app",
        description=(
            "One app in detail: game markers, resource use, how long it has run, its "
            "redacted window title, and what Warden already holds about it."
        ),
        parameters={"type": "object", "properties": _key(), "required": ["app_id"]},
    ),
    Tool(name="get_focus", description="The app the user is looking at, if Warden can tell."),
    Tool(
        name="get_browser_tab",
        description="The browser tab the user has open: domain, redacted path and title.",
    ),
    Tool(
        name="get_session",
        description="The task, minutes left, and each app's strikes, freezes and passes.",
    ),
    Tool(
        name="remember_verdict",
        description=(
            "Record whether an app or site is part of the task. 'off' starts the escalation "
            "ladder (nudge, warning, freeze); 'on' leaves it alone; 'unsure' leaves it alone "
            "for now and has it checked again later. Once per app per wake."
        ),
        parameters={
            "type": "object",
            "properties": _key(
                verdict={"type": "string", "enum": ["on", "off", "unsure"]},
                reason={"type": "string", "description": "one short sentence, for the log"},
            ),
            "required": ["app_id", "verdict", "reason"],
        },
    ),
    Tool(
        name="notify",
        description=(
            "Word the nudges for an app you judged 'off': one short, kind sentence that "
            "names the task. Warden decides when it is shown."
        ),
        parameters={
            "type": "object",
            "properties": _key(message={"type": "string"}),
            "required": ["app_id", "message"],
        },
    ),
    Tool(
        name="thaw_app",
        description="Let a frozen app run again because it is part of the task after all.",
        parameters={
            "type": "object",
            "properties": _key(reason={"type": "string"}),
            "required": ["app_id", "reason"],
        },
    ),
]
TOOL_NAMES = frozenset(tool.name for tool in TOOLS)


def is_shell(app: App) -> bool:
    """A browser, terminal, desktop shell or Warden: never judged off as a whole."""
    return app_key(app.name) in SHELL_APPS


@dataclass
class Harness:
    """The tools for one wake, and what the model decided through them."""

    scene: Scene
    max_calls: int = 5
    calls: list[tuple[ToolCall, str, bool]] = field(default_factory=list)
    verdicts: dict[str, Verdict] = field(default_factory=dict)
    messages: dict[str, str] = field(default_factory=dict)

    @property
    def exhausted(self) -> bool:
        return len(self.calls) >= self.max_calls

    def run(self, call: ToolCall) -> Outcome:
        """Answer one tool call; refusals come back as errors the model can read."""
        if self.exhausted:
            outcome: Outcome = ("refused: no tool calls left in this wake", True)
        elif call.name not in TOOL_NAMES:
            outcome = (f"refused: there is no tool {data(call.name)}", True)
        else:
            args = dict(call.arguments)
            if isinstance(args.get("app_id"), str):
                args["app_id"] = self.scene.from_model(args["app_id"])
            try:
                text, is_error = getattr(self, f"_{call.name}")(**args)
                outcome = (self.scene.to_model(text), is_error)
            except TypeError:
                outcome = ("refused: wrong arguments for this tool", True)
        self.calls.append((call, *outcome))
        return outcome

    def action(self) -> Action | None:
        """The wake's act, for its trace: a thaw, else a nudge it worded, else None."""
        thawed = [
            k
            for k, v in self.verdicts.items()
            if k in self.scene.state.frozen and v.verdict == "on"
        ]
        if thawed:
            return Action(kind="thaw", app_id=thawed[0])
        if self.messages:
            key, text = next(iter(self.messages.items()))
            return Action(kind="notify", app_id=key, message=text)
        return None

    # --- observe ------------------------------------------------------------------------

    def _list_apps(self) -> Outcome:
        return to_prompt(self.scene.table), False

    def _inspect_app(self, app_id: str) -> Outcome:
        app = self.scene.app(app_id)
        if app is None:
            if app_id and app_id == self.scene.site:
                return self._get_browser_tab()
            return "refused: no such app_id; see list_apps", True
        state, now = self.scene.state, self.scene.table.ts
        held = state.verdicts.get(app_id)
        info: dict[str, Any] = {
            "app_id": app.app_id,
            "name": redact(app.name),
            "cpu": app.cpu_pct,
            "gpu": app.gpu_pct,
            "mem_mb": round(app.rss_mb),
            "running_s": max(0, math.floor(now - app.first_seen)),
            "processes": len(app.pids),
            "game_likely": app.is_game_likely,
            "game_markers": [redact(m) for m in app.game_markers],
            "focused": app.focused,
            "title": redact(app.title),
            "held_verdict": None
            if held is None
            else {"verdict": held.verdict, "source": held.source},
            "strikes": state.strikes.get(app_id, 0),
            "frozen": app_id in state.frozen,
        }
        return data(info), False

    def _get_focus(self) -> Outcome:
        if not self.scene.focus_adapter:
            return data({"focused": None, "note": "no focus adapter: Warden can't tell"}), False
        app = next((a for a in self.scene.table.apps if a.focused), None)
        if app is None:
            return data({"focused": None}), False
        return data(
            {"focused": app.app_id, "name": redact(app.name), "title": redact(app.title)}
        ), False

    def _get_browser_tab(self) -> Outcome:
        tab = self.scene.tab
        if tab is None or not tab.domain:
            return data({"tab": None}), False
        info = {
            "key": self.scene.site,
            "domain": tab.domain,
            "path": tab.path,
            "title": redact(tab.title),
            "focused": tab.focused,
            "playing_sound": tab.audible,
        }
        return data(info), False

    def _get_session(self) -> Outcome:
        state, now = self.scene.state, self.scene.now
        info = {
            "task": redact(state.task.task, 200),
            "minutes_left": max(0, math.ceil((state.ends_at - now) / 60)),
            "strikes": state.strikes,
            "frozen": sorted(state.frozen),
            "passes": {
                p.app_id: math.ceil((p.until - now) / 60) for p in state.passes if p.until > now
            },
        }
        return data(info), False

    # --- decide and act -----------------------------------------------------------------

    def _remember_verdict(self, app_id: str, verdict: str, reason: str) -> Outcome:
        if app_id not in self.scene.known():
            return "refused: no such app_id; see list_apps", True
        if verdict not in ("on", "off", "unsure"):
            return "refused: verdict must be on, off or unsure", True
        if app_id in self.verdicts:
            return "refused: this wake already has a verdict for it", True
        app = self.scene.app(app_id)
        if verdict == "off" and app is not None and is_shell(app):
            return (
                "refused: a browser, terminal or desktop shell is judged by what it shows; "
                "judge the site's domain instead",
                True,
            )
        self.verdicts[app_id] = Verdict(
            app_id=app_id,
            ts=self.scene.now,
            verdict=verdict,  # type: ignore[arg-type]  # checked above
            reason=redact(str(reason), MAX_REASON) or "no reason given",
            source="agent",
            scope=self.scene.scope(app_id),
        )
        return f"recorded: {verdict}", False

    def _notify(self, app_id: str, message: str) -> Outcome:
        verdict = self.verdicts.get(app_id) or self.scene.state.verdicts.get(app_id)
        if verdict is None or verdict.verdict != "off":
            return "refused: only an app judged off gets nudges", True
        if app_id in self.messages:
            return "refused: already worded in this wake", True
        text = redact(str(message), MAX_MESSAGE)
        if not text:
            return "refused: empty message", True
        self.messages[app_id] = text
        return "recorded: the ladder will use this wording", False

    def _thaw_app(self, app_id: str, reason: str) -> Outcome:
        if app_id not in self.scene.state.frozen:
            return "refused: Warden hasn't frozen it", True
        if app_id in self.verdicts:
            return "refused: this wake already has a verdict for it", True
        self.verdicts[app_id] = Verdict(
            app_id=app_id,
            ts=self.scene.now,
            verdict="on",
            reason=redact(str(reason), MAX_REASON) or "thawed by the judge",
            source="agent",
            scope=self.scene.scope(app_id),
        )
        return "recorded: it will be thawed", False
