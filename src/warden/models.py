"""Shared data types: the contract between chunks (docs/BUILD_PLAN.md §1.3).

Every chunk speaks these types. Frozen after Wave 0 (git tag models-v1): a chunk that
needs a change stops and reports it, and the user decides.
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer


class WardenModel(BaseModel):
    """Base of every shared type: an unknown field is an error, not silently dropped."""

    model_config = ConfigDict(extra="forbid")


class ProcInfo(WardenModel):
    pid: int
    ppid: int
    uid: int
    name: str
    exe: str | None
    cmdline: list[str]  # raw; never sent to a model
    # e.g. "/user.slice/user-1000.slice/user@1000.service/app.slice/app-steam-1234.scope"
    cgroup: str | None
    cpu_pct: float
    rss_mb: float
    gpu_pct: float | None  # None = unknown
    started_at: float
    steam_app_id: int | None  # from environ / cmdline


class App(WardenModel):
    app_id: str  # stable within a session: cgroup scope name or root-pid key
    name: str  # human name, e.g. "steam", "Elden Ring", "discord"
    pids: list[int]
    cpu_pct: float
    rss_mb: float
    gpu_pct: float | None
    is_game_likely: bool
    game_markers: list[str]  # e.g. ["steam_app_id=1245620", "proton"]
    first_seen: float
    focused: bool = False
    title: str | None = None  # from focus adapter, redacted
    own_scope: bool  # True if the cgroup contains only this app (safe to freeze)


class AppTable(WardenModel):
    ts: float
    apps: list[App]  # system services already filtered out


class BrowserTab(WardenModel):
    ts: float
    domain: str
    path: str
    title: str
    tab_id: int
    focused: bool
    audible: bool = False  # playing sound: it counts even when the browser isn't in front


class Trigger(WardenModel):
    kind: Literal[
        "session_start",
        "new_app",
        "focus_change",
        "spike",
        "tab_change",
        "pass_expired",
        "periodic",
    ]
    app_id: str | None
    ts: float
    detail: dict[str, Any] = Field(default_factory=dict)


class Verdict(WardenModel):
    app_id: str
    ts: float  # when it was decided
    verdict: Literal["on", "off", "unsure"]
    reason: str
    source: Literal["rule", "profile", "memory", "agent", "user"]
    scope: Literal["exact", "domain", "app", "page"] = "app"  # page: one page of a site


class Action(WardenModel):
    kind: Literal["notify", "warn", "freeze", "thaw", "close", "redirect_tab", "ask_user"]
    app_id: str | None
    message: str | None = None
    tab_id: int | None = None


class Pass(WardenModel):
    app_id: str
    until: float
    reason: str


class TaskProfile(WardenModel):
    task: str
    minutes: int
    allowed_apps: list[str]
    allowed_domains: list[str]
    keywords: list[str]
    forbidden: list[str]


class SessionState(WardenModel):
    session_id: str
    task: TaskProfile
    started_at: float
    ends_at: float
    verdicts: dict[str, Verdict] = Field(default_factory=dict)  # remembered per app_id / domain
    offtask_since: dict[str, float] = Field(default_factory=dict)  # app_id -> first off-task ts
    strikes: dict[str, int] = Field(default_factory=dict)
    ladder: dict[str, Literal["notify", "warn", "freeze", "close"]] = Field(
        default_factory=dict
    )  # app_id -> highest rung sent in its open off-task episode
    frozen: set[str] = Field(default_factory=set)
    passes: list[Pass] = Field(default_factory=list)
    overrides_used: int = 0
    overrides_max: int = 3

    @field_serializer("frozen")
    def _sorted_frozen(self, frozen: set[str]) -> list[str]:
        # A set's order follows string hashes, which change with PYTHONHASHSEED;
        # sorted, the JSON is identical on every run.
        return sorted(frozen)
