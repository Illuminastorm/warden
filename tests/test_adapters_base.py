"""adapters.base.detect(): adapters are asked in order, and the first answer wins."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from warden.adapters import base, hyprland, sway, x11
from warden.adapters.base import FocusAdapter, FocusEvent


class Named(FocusAdapter):
    def __init__(self, name: str) -> None:
        self.name = name

    async def events(self) -> AsyncIterator[FocusEvent]:
        return
        yield  # an async generator that yields nothing


def _boom() -> FocusAdapter | None:
    raise RuntimeError("detection blew up")


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every adapter module answers None and notes it was asked, unless a test says otherwise."""
    order: list[str] = []
    for module in (hyprland, sway, x11):
        name = module.__name__.rsplit(".", 1)[1]
        monkeypatch.setattr(module, "detect", lambda name=name: order.append(name), raising=False)
    return order


def test_no_desktop_gives_none_after_asking_every_adapter_in_order(asked: list[str]) -> None:
    assert base.detect() is None
    assert asked == ["hyprland", "sway", "x11"]


def test_the_first_adapter_that_answers_wins(
    asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sway, "detect", lambda: Named("sway"), raising=False)
    monkeypatch.setattr(x11, "detect", lambda: Named("x11"), raising=False)
    adapter = base.detect()
    assert adapter is not None and adapter.name == "sway"
    assert asked == ["hyprland"]


def test_a_detector_that_raises_is_skipped(
    asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hyprland, "detect", _boom)
    monkeypatch.setattr(x11, "detect", lambda: Named("x11"), raising=False)
    adapter = base.detect()
    assert adapter is not None and adapter.name == "x11"
    assert asked == ["sway"]


def test_a_module_without_detect_is_skipped(
    asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(sway, "detect")
    assert base.detect() is None
    assert asked == ["hyprland", "x11"]
