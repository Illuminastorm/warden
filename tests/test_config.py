"""Config loading: safe defaults, partial files, and a clear error for every bad file."""

import textwrap
import tomllib
from pathlib import Path

import pytest

from warden import config
from warden.config import Config, ConfigError, EscalationConfig, default_config_path, load_config


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text))
    return path


def test_missing_file_gives_safe_defaults(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "absent.toml")
    assert cfg == Config()
    assert cfg.dry_run is True
    ladder = cfg.escalation
    assert (ladder.notify_after_s, ladder.warn_after_s, ladder.freeze_after_s) == (20, 60, 120)
    assert (ladder.warn_at_strike, ladder.freeze_at_strike, ladder.close_at_strike) == (2, 3, 4)
    assert ladder.close_games is True


def test_file_overrides_only_the_keys_it_sets(tmp_path: Path) -> None:
    path = write(
        tmp_path / "config.toml",
        """
        dry_run = false

        [escalation]
        warn_after_s = 90
        """,
    )
    cfg = load_config(path)
    assert cfg.dry_run is False
    assert cfg.escalation == EscalationConfig(warn_after_s=90)


def test_documented_defaults_match_the_code() -> None:
    assert config.__doc__ is not None
    block = []
    for line in config.__doc__.split("::\n", 1)[1].splitlines():
        if line and not line.startswith(" "):  # the example ends at the first unindented line
            break
        block.append(line)
    assert tomllib.loads(textwrap.dedent("\n".join(block))) == Config().model_dump()


@pytest.mark.parametrize(
    ("text", "complaint"),
    [
        pytest.param('dry_run = "false"', "dry_run", id="string-for-bool"),
        pytest.param("dryrun = false", "dryrun", id="misspelt-key"),
        pytest.param("[escalation]\nwarn_after = 90", "warn_after", id="misspelt-section-key"),
        pytest.param("[escalation]\nwarn_after_s = -1", "warn_after_s", id="negative-time"),
        pytest.param("[escalation]\nwarn_at_strike = 0", "warn_at_strike", id="zero-strike"),
        pytest.param("[escalation]\nwarn_at_strike = 2.5", "warn_at_strike", id="float-strike"),
        pytest.param("[escalation]\nnotify_after_s = 90", "notify_after_s", id="notify-after-warn"),
        pytest.param(
            "[escalation]\nfreeze_at_strike = 1", "freeze_at_strike", id="freeze-before-warn"
        ),
        pytest.param("[browser]\nport = 0", "port", id="port-zero"),
        pytest.param("[browser]\nport = 70000", "port", id="port-too-big"),
        pytest.param('[browser]\nport = "8765"', "port", id="string-port"),
        pytest.param('[browser]\ntoken = "short"', "token", id="short-token"),
        pytest.param('[browser]\nhost = "0.0.0.0"', "host", id="no-host-key"),
        pytest.param("[triggers]\nspike_cpu_pct = 0", "spike_cpu_pct", id="zero-spike"),
        pytest.param("[triggers]\nperiodic_s = -5", "periodic_s", id="negative-period"),
        pytest.param("[triggers]\nsmoothing_s = -1", "smoothing_s", id="negative-smoothing"),
        pytest.param("[daemon]\ntick_s = 0", "tick_s", id="zero-tick"),
        pytest.param("[daemon]\nmax_minutes = 0", "max_minutes", id="zero-max-minutes"),
        pytest.param("[actions]\nallow_kill = 1", "allow_kill", id="int-for-bool"),
        pytest.param("[actions]\nask_timeout_s = 0", "ask_timeout_s", id="zero-ask-timeout"),
        pytest.param("dry_run =", "Invalid", id="not-toml"),
    ],
)
def test_bad_file_is_a_config_error(tmp_path: Path, text: str, complaint: str) -> None:
    path = write(tmp_path / "config.toml", text)
    with pytest.raises(ConfigError, match=complaint) as excinfo:
        load_config(path)
    assert str(path) in str(excinfo.value)


def test_unreadable_path_is_a_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=str(tmp_path)):
        load_config(tmp_path)  # a directory, not a file


def test_default_path_follows_xdg_config_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert default_config_path() == tmp_path / "warden" / "config.toml"


@pytest.mark.parametrize("xdg", [None, "", "relative/dir"], ids=["unset", "empty", "relative"])
def test_default_path_falls_back_to_dot_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, xdg: str | None
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    if xdg is None:
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    else:
        monkeypatch.setenv("XDG_CONFIG_HOME", xdg)
    assert default_config_path() == tmp_path / ".config" / "warden" / "config.toml"


def test_load_config_reads_the_default_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    write(tmp_path / "warden" / "config.toml", "dry_run = false\n")
    assert load_config().dry_run is False


def test_browser_defaults_and_override(tmp_path: Path) -> None:
    assert Config().browser.port == 8765
    assert Config().browser.token == ""
    path = write(
        tmp_path / "config.toml",
        """
        [browser]
        port = 9000
        token = "0123456789abcdef"
        """,
    )
    cfg = load_config(path)
    assert (cfg.browser.port, cfg.browser.token) == (9000, "0123456789abcdef")
