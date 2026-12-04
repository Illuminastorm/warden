"""FocusAdapter interface and detect() (Chunk 9).

A focus adapter tells Warden which window the user is looking at: it yields a `FocusEvent`
each time focus settles on a new window. It's optional: with no adapter detected, Warden
still senses every running app, it just doesn't know which one is in front.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class FocusEvent:
    """Focus settled on a window.

    pid: the window's process, or None when focus moved to no window (an empty workspace).
    title: the window title, untrusted text: data only, control characters already replaced
        and length capped, but *not* redacted (that is `warden.redact`'s job, before a model).
    ts: wall-clock time (`time.time()`) when the switch settled.
    """

    pid: int | None
    title: str | None
    ts: float


class FocusAdapter(ABC):
    """One desktop's source of focus events."""

    name: str = "focus"

    @abstractmethod
    def events(self) -> AsyncIterator[FocusEvent]:
        """Yield a FocusEvent per settled focus change, starting with the window focused now.

        Must never raise for desktop trouble (socket gone, helper failing): log and carry on,
        or end the iteration if the desktop is gone for good. Implement as an async generator.
        """


def detect() -> FocusAdapter | None:
    """The focus adapter for the running desktop, or None if there is none (fail open).

    Each adapter module offers a no-argument ``detect()`` that returns its adapter only when
    its desktop is the one running. They are asked in order and the first answer wins:
    Hyprland, then Sway, then X11 (any EWMH window manager, i3 included: i3's own IPC
    carries no pids). X11 comes last and refuses a Wayland session, which sets ``DISPLAY``
    for XWayland too. A module without ``detect`` is skipped, and one whose detection
    raises is logged and skipped.
    """
    # imported here: the adapter modules import this one
    from warden.adapters import hyprland, sway, x11

    for module in (hyprland, sway, x11):
        detector = getattr(module, "detect", None)
        if detector is None:
            continue
        try:
            adapter = detector()
        except Exception:
            log.exception("focus adapter detection failed; carrying on without it")
            continue
        if adapter is not None:
            return adapter
    return None
