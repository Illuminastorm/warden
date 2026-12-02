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

To add settings for another part of Warden, give it a ``<Name>Config`` section with
defaults, add a field for it on ``Config``, and list its keys in the example above
(``tests/test_config.py`` checks the example against the defaults).
"""

import itertools
import os
import tomllib
from pathlib import Path
from typing import Self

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


class Config(_Section):
    dry_run: bool = True
    escalation: EscalationConfig = Field(default_factory=EscalationConfig)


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
