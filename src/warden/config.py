"""Warden's configuration: TOML at ``$XDG_CONFIG_HOME/warden/config.toml``, which is
normally ``~/.config/warden/config.toml``.

A missing file gives every default, and a key left out keeps its default. Unknown keys and
wrong types are errors, so a typo can't quietly change what Warden does. The defaults,
written out as a file::

    dry_run = true          # nothing destructive runs until this is false

    [escalation]            # the ladder for one off-task app; read by policy.step (Chunk 7)
    notify_after_s = 20     # grace: off-task for less than this gets no action
    warn_after_s = 60
    warn_at_strike = 2      # ...or on the app's 2nd offence
    freeze_after_s = 120
    freeze_at_strike = 3    # ...or on its 3rd offence
    close_at_strike = 4     # repeated freeze: close on the 4th offence
    close_games = true      # confirmed games may be closed without a repeated freeze

    [llm]                   # the model behind the agent; read by warden.llm (Chunk 11)
    backend = "claude-code" # "claude-code" (your Claude Code login, no API key), "ollama"
                            # (a local model), "cloud" (Anthropic API), "google" (Gemini API)
                            # or "replay" (cassettes)
    fallback = "ollama"     # asked when the backend gives no answer (Claude Code out of usage,
                            # logged out, unreachable); "" = none: fail open
    judge_timeout_s = 10    # per attempt ([agent] wake_timeout_s caps a whole wake)
    chat_timeout_s = 15
    retries = 1             # after a timeout, network error or overloaded server
    max_tokens = 4096
    cassette_dir = ""       # record/replay cassettes; "" = $XDG_DATA_HOME/warden/cassettes

    [llm.claude_code]       # `claude -p` per call, on the account Claude Code is logged in to
    command = "claude"      # or its full path, if the service's PATH doesn't have it
    model = "haiku"
    effort = "low"          # low/medium/high/xhigh/max; "" leaves it to Claude Code

    [llm.ollama]            # needs a GPU: qwen3:8b wants ~6 s a call on a 6 GB one
    url = "http://127.0.0.1:11434"
    model = "qwen3:8b"
    keep_alive = "30m"      # keep the model loaded between calls
    think = false           # thinking models answer too slowly for the judge

    [llm.cloud]             # the API key comes from ANTHROPIC_API_KEY, never from this file
    url = "https://api.anthropic.com"
    model = "claude-opus-5-5"
    effort = "low"          # low/medium/high/xhigh/max; "" leaves it to the model
    fallbacks = true        # if a safety check declines, the API retries on a model it picks

    [llm.google]            # the API key comes from GEMINI_API_KEY (or GOOGLE_API_KEY)
    url = "https://generativelanguage.googleapis.com"
    model = "gemini-3.5-flash-lite"
    thinking = "minimal"    # minimal/low/medium/high/xhigh; "" leaves it to the model

    [browser]               # the extension's WebSocket server; read by warden.browser (Chunk 10)
    port = 8765             # always bound to 127.0.0.1
    token = ""              # shared with the extension; "" = generated into browser-token
                            # next to this file (see warden.browser)
    page_sites = ["youtube.com"]  # judged page by page (path and title), not as one site

    [triggers]              # what wakes Warden up; read by warden.apptable (Chunk 4)
    smoothing_s = 5         # CPU and GPU use are smoothed over about this long (0 = not at all)
    spike_cpu_pct = 60      # a spike: smoothed CPU (per core, like top) rises to this...
    spike_gpu_pct = 40      # ...or smoothed GPU use rises to this
    periodic_s = 300        # a periodic check this often during a session

    [daemon]                # the background service; read by warden.daemon (Chunk 6)
    tick_s = 2              # how often a running session senses (nothing is sensed between sessions)
    snapshot_every_s = 10   # an unchanged app table is logged at most this often
    max_minutes = 480       # the longest session `warden start` accepts
    pause_minutes = 5       # how long one break (`warden pause`) lasts
    pause_every_minutes = 30  # one break per this many minutes of a session's planned length

    [actions]               # how actions are carried out; read by warden.actuators (Chunk 8)
    kill_after_s = 10       # close sends SIGTERM and waits this long for the app to quit...
    allow_kill = false      # ...then SIGKILLs what is left, only if this is true
    ask_timeout_s = 60      # how long an ask_user notification waits for an answer

    [agent]                 # the judge's harness; read by warden.agent.loop (Chunk 13)
    max_tool_calls = 5      # per wake; past it the wake stops
    wake_timeout_s = 15     # a whole wake, all model turns; past it the wake stops, no verdict
    spike_cooldown_s = 60   # a spiking app wakes the judge at most this often
    background_apps = ["wl-copy", "wl-paste", "udiskie", "herdr", "omarchy-hyprland-monitor-watch"]
                            # helpers counted on task without asking the model (not if they
                            # look like a game or use the GPU)

    [override]              # the override conversation; read by warden.agent.override (Chunk 14)
    max_pass_minutes = 15   # the longest pass the model may grant
    max_per_session = 3     # passes per session; a denial, or ending the session, uses none
    max_turns = 6           # model replies per conversation; past them it ends with no pass
    fallback_minutes = 5    # model unreachable: offer a pass this long on the user's own
                            # reason, counted like any other (0 = no such offer)
    think = false           # let the model think first (Ollama): measured 3-10x slower on
                            # qwen3:8b and no more accurate; the judge keeps [llm.ollama] think
    reply_timeout_s = 20    # per model answer (with [llm] retries), instead of chat_timeout_s

    [dev]                   # the window's dev suite (Ctrl+Shift+D); read by warden.dev
    enabled = true          # false: the daemon refuses every dev command
    password_hash = ""      # "" = the built-in password; or `warden dev-hash` to make one

To add settings for another part of Warden, give it a ``<Name>Config`` section with
defaults, add a field for it on ``Config``, and list its keys in the example above
(``tests/test_config.py`` checks the example against the defaults).
"""

import itertools
import os
import tomllib
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


class ConfigError(Exception):
    """The config file exists but can't be used. The message names the file and each bad key."""


class _Section(BaseModel):
    # strict: TOML is typed, so `dry_run = "false"` is an error rather than a guess.
    # extra="forbid": a misspelt key is an error rather than silently ignored.
    # frozen: settings can't be changed at runtime.
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class EscalationConfig(_Section):
    """Escalation thresholds for one off-task app (BUILD_PLAN Chunk 7).

    Times count from the app's first off-task moment (``SessionState.offtask_since``);
    strikes are its offence count (``SessionState.strikes``).
    """

    notify_after_s: float = Field(default=20.0, ge=0)
    warn_after_s: float = Field(default=60.0, ge=0)
    warn_at_strike: int = Field(default=2, ge=1)
    freeze_after_s: float = Field(default=120.0, ge=0)
    freeze_at_strike: int = Field(default=3, ge=1)
    close_at_strike: int = Field(default=4, ge=1)
    close_games: bool = True

    @model_validator(mode="after")
    def _ladder_only_climbs(self) -> Self:
        ladders = (
            ("notify_after_s", "warn_after_s", "freeze_after_s"),
            ("warn_at_strike", "freeze_at_strike", "close_at_strike"),
        )
        for ladder in ladders:
            for lower, higher in itertools.pairwise(ladder):
                low, high = getattr(self, lower), getattr(self, higher)
                if low > high:
                    raise ValueError(f"{lower} ({low}) must not exceed {higher} ({high})")
        return self


class ClaudeCodeConfig(_Section):
    """Claude through the Claude Code CLI, ``claude -p``, on the user's own Claude login: no
    API key (see ``warden.llm.claude_code``)."""

    command: str = Field(default="claude", min_length=1)
    model: str = Field(default="haiku", min_length=1)
    effort: Literal["", "low", "medium", "high", "xhigh", "max"] = "low"


class OllamaConfig(_Section):
    """A local model served by Ollama (BUILD_PLAN Chunk 11)."""

    url: str = Field(default="http://127.0.0.1:11434", min_length=1)
    model: str = Field(default="qwen3:8b", min_length=1)
    keep_alive: str = "30m"
    think: bool = False


class CloudConfig(_Section):
    """Claude through the Anthropic Messages API (BUILD_PLAN Chunk 11). The API key is read
    from ``ANTHROPIC_API_KEY``, so it never sits in the config file."""

    url: str = Field(default="https://api.anthropic.com", min_length=1)
    model: str = Field(default="claude-opus-5-5", min_length=1)
    effort: Literal["", "low", "medium", "high", "xhigh", "max"] = "low"
    fallbacks: bool = True


class GoogleConfig(_Section):
    """Gemini through the Google Gemini API. The API key is read from ``GEMINI_API_KEY``
    (or ``GOOGLE_API_KEY``), so it never sits in the config file."""

    url: str = Field(default="https://generativelanguage.googleapis.com", min_length=1)
    model: str = Field(default="gemini-3.5-flash-lite", min_length=1)
    thinking: Literal["", "minimal", "low", "medium", "high", "xhigh"] = "minimal"


class LLMConfig(_Section):
    """Which model backend answers, and how long a call may take (BUILD_PLAN Chunk 11)."""

    backend: Literal["claude-code", "ollama", "cloud", "google", "replay"] = "claude-code"
    fallback: Literal["", "ollama", "cloud", "google"] = "ollama"
    judge_timeout_s: float = Field(default=10.0, gt=0)
    chat_timeout_s: float = Field(default=15.0, gt=0)
    retries: int = Field(default=1, ge=0)
    max_tokens: int = Field(default=4096, ge=1)
    cassette_dir: str = ""
    claude_code: ClaudeCodeConfig = Field(default_factory=ClaudeCodeConfig)
    ollama: OllamaConfig = Field(default_factory=OllamaConfig)
    cloud: CloudConfig = Field(default_factory=CloudConfig)
    google: GoogleConfig = Field(default_factory=GoogleConfig)


class BrowserConfig(_Section):
    """The WebSocket server the browser extension talks to (BUILD_PLAN Chunk 10). It binds
    to 127.0.0.1 only; the host is not configurable."""

    port: int = Field(default=8765, ge=1, le=65535)
    token: str = ""
    # Sites judged page by page (by path and title), not as a whole: a study video and a
    # distraction share one domain there. A subdomain counts (www.youtube.com).
    page_sites: list[str] = Field(default_factory=lambda: ["youtube.com"])

    @model_validator(mode="after")
    def _token_long_enough(self) -> Self:
        if self.token and len(self.token) < 16:
            raise ValueError("token must be empty (generate one) or at least 16 characters")
        return self


class TriggersConfig(_Section):
    """When the app table wakes Warden up (BUILD_PLAN Chunk 4): spikes in smoothed CPU or
    GPU use, and a periodic check."""

    smoothing_s: float = Field(default=5.0, ge=0)
    spike_cpu_pct: float = Field(default=60.0, gt=0)
    spike_gpu_pct: float = Field(default=40.0, gt=0)
    periodic_s: float = Field(default=300.0, gt=0)


class DaemonConfig(_Section):
    """The background service (BUILD_PLAN Chunk 6)."""

    tick_s: float = Field(default=2.0, gt=0)
    snapshot_every_s: float = Field(default=10.0, ge=0)
    max_minutes: int = Field(default=480, ge=1)
    pause_minutes: int = Field(default=5, ge=1, le=60)
    pause_every_minutes: int = Field(default=30, ge=1)


class ActionsConfig(_Section):
    """How actions are carried out (BUILD_PLAN Chunk 8). Whether they are at all is
    ``dry_run``."""

    kill_after_s: float = Field(default=10.0, ge=0)
    allow_kill: bool = False
    ask_timeout_s: float = Field(default=60.0, gt=0)


class AgentConfig(_Section):
    """The judge's harness (BUILD_PLAN Chunk 13): limits on each wake, and the apps the
    cheap path settles without the model."""

    max_tool_calls: int = Field(default=5, ge=1, le=20)
    wake_timeout_s: float = Field(default=15.0, gt=0)
    spike_cooldown_s: float = Field(default=60.0, ge=0)
    background_apps: list[str] = Field(
        default_factory=lambda: [
            "wl-copy",
            "wl-paste",
            "udiskie",
            "herdr",
            "omarchy-hyprland-monitor-watch",
        ]
    )


class OverrideConfig(_Section):
    """The override conversation (BUILD_PLAN Chunk 14): the harness's limits on what the
    model may grant, which no conversation can change."""

    max_pass_minutes: int = Field(default=15, ge=1, le=240)
    max_per_session: int = Field(default=3, ge=0, le=50)
    max_turns: int = Field(default=6, ge=1, le=20)
    fallback_minutes: int = Field(default=5, ge=0)
    think: bool = False
    reply_timeout_s: float = Field(default=20.0, gt=0)

    @model_validator(mode="after")
    def _fallback_within_the_max(self) -> Self:
        if self.fallback_minutes > self.max_pass_minutes:
            raise ValueError(
                f"fallback_minutes ({self.fallback_minutes}) must not exceed "
                f"max_pass_minutes ({self.max_pass_minutes})"
            )
        return self


class DevConfig(_Section):
    """The dev suite (``warden.dev``): test sessions, forced passes, verdicts and rungs, never
    during a lesson."""

    enabled: bool = True
    password_hash: str = Field(default="", pattern=r"^(|scrypt\$[0-9a-f]+\$[0-9a-f]+)$")


class Config(_Section):
    dry_run: bool = True
    escalation: EscalationConfig = Field(default_factory=EscalationConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    browser: BrowserConfig = Field(default_factory=BrowserConfig)
    triggers: TriggersConfig = Field(default_factory=TriggersConfig)
    daemon: DaemonConfig = Field(default_factory=DaemonConfig)
    actions: ActionsConfig = Field(default_factory=ActionsConfig)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    override: OverrideConfig = Field(default_factory=OverrideConfig)
    dev: DevConfig = Field(default_factory=DevConfig)


def default_config_path() -> Path:
    """``$XDG_CONFIG_HOME/warden/config.toml``; ``~/.config`` stands in when the variable is
    unset, empty or relative, as the XDG base-directory spec says."""
    xdg = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    base = xdg if xdg.is_absolute() else Path.home() / ".config"
    return base / "warden" / "config.toml"


def load_config(path: Path | None = None) -> Config:
    """Read the config file, or ``default_config_path()`` when no path is given.

    A missing file gives the defaults (so ``dry_run`` is on). Raises ``ConfigError`` when the
    file can't be read, isn't TOML, or holds unknown keys or bad values.
    """
    path = default_config_path() if path is None else path
    try:
        with path.open("rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        return Config()
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"{path}: {e}") from e
    try:
        return Config.model_validate(data)
    except ValidationError as e:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in err['loc']) or 'config'}: {err['msg']}"
            for err in e.errors()
        )
        raise ConfigError(f"{path}: {problems}") from e
