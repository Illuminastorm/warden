"""Shared data types: the contract between chunks (docs/BUILD_PLAN.md §1.3).

Every chunk speaks these types. Change them only deliberately.
"""

from typing import Literal

from pydantic import BaseModel


class ProcInfo(BaseModel):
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


class App(BaseModel):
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


class AppTable(BaseModel):
    ts: float
    apps: list[App]  # system services already filtered out


class BrowserTab(BaseModel):
    ts: float
    domain: str
    path: str
    title: str
    tab_id: int
    focused: bool


class Trigger(BaseModel):
    kind: Literal["new_app", "focus_change", "spike", "tab_change", "pass_expired", "periodic"]
    app_id: str | None
    ts: float
    detail: dict = {}


class Verdict(BaseModel):
    app_id: str
    verdict: Literal["on", "off", "unsure"]
    reason: str
    source: Literal["rule", "profile", "memory", "agent", "user"]
    scope: Literal["exact", "domain", "app"] = "app"


class Action(BaseModel):
    kind: Literal["notify", "warn", "freeze", "thaw", "close", "redirect_tab", "ask_user"]
    app_id: str | None
    message: str | None = None
    tab_id: int | None = None


class Pass(BaseModel):
    app_id: str
    until: float
    reason: str


class TaskProfile(BaseModel):
    task: str
    minutes: int
    allowed_apps: list[str]
    allowed_domains: list[str]
    keywords: list[str]
    forbidden: list[str]


class SessionState(BaseModel):
    session_id: str
    task: TaskProfile
    started_at: float
    ends_at: float
    verdicts: dict[str, Verdict]  # remembered per app_id / domain
    offtask_since: dict[str, float]  # app_id -> first off-task ts
    strikes: dict[str, int]
    frozen: set[str]
    passes: list[Pass]
    overrides_used: int
    overrides_max: int = 3
