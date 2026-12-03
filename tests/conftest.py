"""Shared test setup."""

import pytest


@pytest.fixture(autouse=True)
def _private_xdg_dirs(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Point the XDG config, data, state and cache homes at fresh temp dirs for every test,
    so no test reads the user's real config or writes to their real database.
    XDG_RUNTIME_DIR stays real: `systemctl --user` and the session bus need it."""
    root = tmp_path_factory.mktemp("xdg")
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        home = root / var.removeprefix("XDG_").lower()
        home.mkdir()
        monkeypatch.setenv(var, str(home))


@pytest.fixture(autouse=True)
def _private_freeze_ledger(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Warden's freeze ledger lives in the real XDG_RUNTIME_DIR, which tests keep (see
    above). Point it at a temp file, so no test can read, or thaw, a real daemon's freezes."""
    import warden.actuators

    ledger = tmp_path_factory.mktemp("ledger") / "frozen.json"
    monkeypatch.setattr(warden.actuators, "default_ledger_path", lambda: ledger)
