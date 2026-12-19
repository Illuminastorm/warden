"""Carry out actions safely, honouring dry_run (Chunk 8).

``await execute(action, table, dry_run, state=…)`` is the one way Warden acts on the desktop.
Before anything happens it checks, in this order, and refuses (``ActionResult.refused``)
when a check fails:

1. the app is still there: in ``table``, with at least one of its pids alive ("gone");
2. it is not protected (``warden.protect.is_protected``, which re-reads ``/proc``)
   ("protected");
3. the verdict behind the action still holds ("stale"): for notify, warn, freeze, close
   and redirect_tab the key's remembered verdict in ``state`` is ``"off"``, no pass covers
   it and the session is running; for ask_user it is ``"unsure"``. Without a ``state``
   this check is skipped (the daemon always passes one).

``thaw`` skips the checks: it only undoes Warden's own freezes, so it is never harmful.
In a dry run the checks still run, so the log says whether Warden *would* have acted, and
then nothing at all happens: no signal, no ``systemctl``, no notification, no redirect.

What each action does:

- notify / warn: ``notify-send`` (warn at critical urgency); the app's name and the message
  are escaped, since notification daemons such as mako render markup.
- ask_user: ``notify-send`` with "yes"/"no" actions, waiting up to ``ask_timeout_s``;
  ``ActionResult.answer`` is what the user clicked (None: no answer).
- freeze: an app alone in its scope (``own_scope``) has its scope frozen with
  ``systemctl --user freeze``; otherwise, or if that fails, each of its pids gets SIGSTOP.
  The user is told by a notification.
- thaw: ``systemctl --user thaw`` or SIGCONT, whichever froze it.
- close: SIGTERM (to the whole scope through ``systemctl --user kill`` for an own-scope
  app), thawing it if Warden froze it so it can run its exit handlers; then up to
  ``kill_after_s`` for it to quit, and SIGKILL only if ``allow_kill``.
- redirect_tab: the browser extension sends the tab to ``blocked.html``
  (``BrowserServer.send_action``), which needs ``action.tab_id``.

A *web key* (a domain or one page of a site: a verdict in ``state`` with ``scope`` "domain"
or "page") is no app:
notify, warn and ask_user name the site instead, and nothing but redirect_tab acts on it.

Every freeze is written to a ledger (``$XDG_RUNTIME_DIR/warden/frozen.json``) *before* it
happens, so ``thaw_all()`` (``warden thaw-all``, the service's ``ExecStopPost``) can undo
every freeze even after a crash. The runtime dir goes away at logout, as do the apps.

Failures fail open: a command that fails or is missing gives ``ok=False`` with the reason,
never an exception, and never a harsher fallback (a failed freeze never becomes a close).
"""

import asyncio
import contextlib
import html
import json
import logging
import os
import signal
import time
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import Field

from warden.config import ActionsConfig
from warden.control import default_socket_path
from warden.models import Action, App, AppTable, SessionState, WardenModel
from warden.protect import is_protected
from warden.redact import redact

log = logging.getLogger(__name__)

DEFAULT_ACTIONS = ActionsConfig()
COMMAND_TIMEOUT_S = 10.0
POLL_S = 0.5  # how often close looks whether the app has quit
NOTIFY_MS = {"notify": 8000, "warn": 15000, "freeze": 15000, "close": 15000}
_PUNITIVE = frozenset({"notify", "warn", "freeze", "close", "redirect_tab"})

type Refusal = Literal["gone", "protected", "stale", "no_tab", "no_browser"]


class ActionResult(WardenModel):
    """What ``execute`` did with an action, as the store logs it."""

    kind: str
    app_id: str | None
    ok: bool  # done; in a dry run, would have been done
    dry_run: bool
    detail: str  # what happened, or why not, for the log and `warden explain`
    refused: Refusal | None = None
    method: Literal["scope", "signal", "notify", "browser"] | None = None
    answer: Literal["yes", "no"] | None = None  # ask_user: what the user clicked
    pids: list[int] = Field(default_factory=list)


class Browser(Protocol):
    """What redirect_tab needs from ``warden.browser.BrowserServer``."""

    async def send_action(self, action: Action, task: str) -> bool: ...


def default_ledger_path() -> Path:
    return default_socket_path().parent / "warden" / "frozen.json"


class Host:
    """The machine actions run on. Tests replace it; every method fails soft."""

    def __init__(self, *, ledger: Path | None = None) -> None:
        self.ledger = default_ledger_path() if ledger is None else Path(ledger)

    async def run(self, argv: list[str], timeout: float) -> tuple[int, str]:
        """Run a command; its exit code and stdout. 127: not found; 124: timed out."""
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            return 127, ""
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            return 124, ""
        if proc.returncode:
            log.debug("%s exited %s: %s", argv[0], proc.returncode, err.decode(errors="replace"))
        return proc.returncode or 0, out.decode(errors="replace")

    def signal(self, pid: int, sig: int) -> bool:
        """Send ``sig`` to ``pid``; False if it is gone (or not ours to signal)."""
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            return False
        except PermissionError:
            log.warning("not allowed to signal pid %d; leaving it alone", pid)
            return False
        return True

    def alive(self, pid: int) -> bool:
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            return False
        return stat.rsplit(")", 1)[-1].split()[:1] not in (["Z"], ["X"])

    def protected(self, target: App) -> bool:
        return is_protected(target)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)

    def clock(self) -> float:
        return time.time()


async def execute(
    action: Action,
    table: AppTable,
    dry_run: bool,
    *,
    state: SessionState | None = None,
    now: float | None = None,
    config: ActionsConfig = DEFAULT_ACTIONS,
    browser: Browser | None = None,
    host: Host | None = None,
) -> ActionResult:
    """Carry out ``action`` (or, with ``dry_run``, only check it); see the module docstring."""
    host = Host() if host is None else host
    now = host.clock() if now is None else now
    act = _Act(action, dry_run, config, host)
    if action.kind == "thaw":
        return await act.thaw(_find(table, action.app_id))
    stale = _stale(action, state, now)
    web = _is_web(action, state)
    if action.kind == "redirect_tab" or web:
        if stale:
            return act.refuse("stale", stale)
        if action.kind in ("notify", "warn", "ask_user"):
            return await act.notify(action.app_id or "a website")
        if action.kind != "redirect_tab":
            return act.refuse("gone", "a website can only be redirected, not frozen or closed")
        task = state.task.task if state is not None else "your task"
        return await act.redirect(browser, task)

    app = _find(table, action.app_id)
    if app is None or not any(host.alive(pid) for pid in app.pids):
        return act.refuse("gone", "the app is no longer running")
    if host.protected(app):
        return act.refuse("protected", "the app is protected: Warden never touches it")
    if stale:
        return act.refuse("stale", stale)
    if action.kind in ("notify", "warn", "ask_user"):
        return await act.notify(redact(app.name) or "an app")
    if action.kind == "freeze":
        return await act.freeze(app)
    if action.kind == "close":
        return await act.close(app)
    raise ValueError(f"unknown action kind {action.kind!r}")  # pragma: no cover - Literal


async def thaw_all(*, host: Host | None = None) -> list[ActionResult]:
    """Thaw everything in the ledger, whatever ``dry_run`` says: undoing Warden's own
    freezes is never harmful. One result per thawed app."""
    host = Host() if host is None else host
    results = []
    for app_id in sorted({entry["app_id"] for entry in _load(host.ledger)}):
        act = _Act(Action(kind="thaw", app_id=app_id), False, DEFAULT_ACTIONS, host)
        results.append(await act.thaw(None))
    return results


def _find(table: AppTable, app_id: str | None) -> App | None:
    return next((app for app in table.apps if app.app_id == app_id), None)


def _is_web(action: Action, state: SessionState | None) -> bool:
    if state is None or action.app_id is None:
        return False
    verdict = state.verdicts.get(action.app_id)
    return verdict is not None and verdict.scope in ("domain", "page")


def _stale(action: Action, state: SessionState | None, now: float) -> str | None:
    """Why the verdict behind ``action`` no longer holds, or None."""
    if state is None or action.app_id is None:
        return None
    if not state.started_at <= now < state.ends_at:
        return "the session is not running"
    verdict = state.verdicts.get(action.app_id)
    wanted = "unsure" if action.kind == "ask_user" else "off"
    if action.kind != "ask_user" and action.kind not in _PUNITIVE:
        return None
    if verdict is None or verdict.verdict != wanted:
        have = "no verdict" if verdict is None else f'the verdict is now "{verdict.verdict}"'
        return f"{have}, not {wanted!r}"
    if any(p.app_id == action.app_id and now < p.until for p in state.passes):
        return "a pass covers it"
    return None


class _Act:
    """One action being carried out."""

    def __init__(self, action: Action, dry_run: bool, config: ActionsConfig, host: Host) -> None:
        self.action = action
        self.dry_run = dry_run
        self.config = config
        self.host = host

    def result(self, ok: bool, detail: str, **extra: Any) -> ActionResult:
        return ActionResult(
            kind=self.action.kind,
            app_id=self.action.app_id,
            ok=ok,
            dry_run=self.dry_run,
            detail=detail,
            **extra,
        )

    def refuse(self, why: Refusal, detail: str) -> ActionResult:
        return self.result(False, detail, refused=why)

    def would(self, what: str) -> ActionResult:
        return self.result(True, f"dry run: would {what}")

    # --- notifications ------------------------------------------------------------------------

    async def notify(self, name: str) -> ActionResult:
        kind = self.action.kind
        if self.dry_run:
            return self.would(f"{'ask' if kind == 'ask_user' else 'notify'} about {name}")
        if kind == "ask_user":
            return await self._ask(name)
        ok, detail = await self._send(name, urgency="critical" if kind == "warn" else "normal")
        return self.result(ok, detail, method="notify")

    async def _send(self, name: str, *, urgency: str) -> tuple[bool, str]:
        ms = NOTIFY_MS.get(self.action.kind, 10000)
        argv = [
            "notify-send",
            "--app-name=Warden",
            f"--urgency={urgency}",
            f"--expire-time={ms}",
            "--",
            _escape(f"Warden: {name}"),
            _escape(self.action.message or "Warden is keeping you on task."),
        ]
        code, _ = await self.host.run(argv, COMMAND_TIMEOUT_S)
        if code == 127:
            return False, "notify-send is missing: install libnotify"
        if code:
            return False, f"notify-send failed (exit {code})"
        return True, "notified"

    async def _ask(self, name: str) -> ActionResult:
        timeout = self.config.ask_timeout_s
        argv = [
            "notify-send",
            "--app-name=Warden",
            "--urgency=normal",
            f"--expire-time={int(timeout * 1000)}",
            "--action=yes=Yes, it's for my task",
            "--action=no=No",
            "--",
            _escape(f"Warden: {name}"),
            _escape(self.action.message or "Is this part of your task?"),
        ]
        code, out = await self.host.run(argv, timeout + 5)
        if code == 127:
            return self.result(False, "notify-send is missing: install libnotify", method="notify")
        reply = out.strip()
        answer: Literal["yes", "no"] | None = (
            "yes" if reply == "yes" else "no" if reply == "no" else None
        )
        detail = f"answered {answer}" if answer else "no answer"
        return self.result(True, detail, method="notify", answer=answer)

    async def _tell(self, app: App) -> None:
        """Tell the user what Warden just did; a failure here changes nothing."""
        ok, detail = await self._send(redact(app.name) or "an app", urgency="critical")
        if not ok:
            log.warning("could not tell the user about %s: %s", self.action.kind, detail)

    # --- freeze and thaw ----------------------------------------------------------------------

    async def freeze(self, app: App) -> ActionResult:
        scope = _scope_of(app)
        if self.dry_run:
            how = f"scope {scope}" if scope else f"pids {app.pids} (SIGSTOP)"
            return self.would(f"freeze {how}")
        if scope is not None:
            _add(self.host.ledger, {"app_id": app.app_id, "method": "scope", "unit": scope})
            code, _ = await self._systemctl("freeze", scope)
            if code == 0:
                await self._tell(app)
                return self.result(True, f"froze scope {scope}", method="scope")
            log.warning("systemctl freeze %s failed (exit %s); stopping its pids", scope, code)
            _remove(self.host.ledger, app.app_id)
        _add(self.host.ledger, {"app_id": app.app_id, "method": "signal", "pids": app.pids})
        stopped = [pid for pid in app.pids if self.host.signal(pid, signal.SIGSTOP)]
        if not stopped:
            _remove(self.host.ledger, app.app_id)
            return self.refuse("gone", "the app is no longer running")
        await self._tell(app)
        return self.result(True, f"stopped pids {stopped}", method="signal", pids=stopped)

    async def thaw(self, app: App | None) -> ActionResult:
        app_id = self.action.app_id
        entries = [e for e in _load(self.host.ledger) if e["app_id"] == app_id]
        if not entries:
            return self.result(True, "not frozen by Warden: nothing to thaw")
        if self.dry_run:
            return self.would(f"thaw {app_id}")
        ok, method, pids = await self._undo(entries)
        _remove(self.host.ledger, app_id)
        detail = "thawed" if ok else "thaw failed (see the log); it may still be frozen"
        return self.result(ok, detail, method=method, pids=pids)

    async def _undo(
        self, entries: list[dict[str, Any]]
    ) -> tuple[bool, Literal["scope", "signal"], list[int]]:
        ok, method, pids = True, "signal", []
        for entry in entries:
            if entry["method"] == "scope":
                method = "scope"
                code, _ = await self._systemctl("thaw", entry["unit"])
                ok = ok and code == 0
            else:
                pids += [pid for pid in entry["pids"] if self.host.signal(pid, signal.SIGCONT)]
        return ok, method, pids

    # --- close --------------------------------------------------------------------------------

    async def close(self, app: App) -> ActionResult:
        scope = _scope_of(app)
        if self.dry_run:
            return self.would(f"close {app.name} (SIGTERM)")
        await self._kill(app, scope, "SIGTERM")
        frozen = [e for e in _load(self.host.ledger) if e["app_id"] == app.app_id]
        if frozen:
            await self._undo(frozen)  # so it can run its exit handlers
            _remove(self.host.ledger, app.app_id)
        if await self._gone_within(app, self.config.kill_after_s):
            await self._tell(app)
            return self.result(True, f"closed {app.name}", method=_method(scope), pids=app.pids)
        if not self.config.allow_kill:
            return self.result(
                False,
                f"asked {app.name} to quit; still running after {self.config.kill_after_s:g} s "
                "(allow_kill is off)",
                method=_method(scope),
            )
        await self._kill(app, scope, "SIGKILL")
        gone = await self._gone_within(app, 2.0)
        if gone:
            await self._tell(app)
        detail = f"killed {app.name}" if gone else f"{app.name} survived SIGKILL"
        return self.result(gone, detail, method=_method(scope), pids=app.pids)

    async def _kill(self, app: App, scope: str | None, sig: str) -> None:
        if scope is not None:
            code, _ = await self._systemctl("kill", f"--signal={sig}", scope)
            if code == 0:
                return
            log.warning("systemctl kill %s failed (exit %s); signalling its pids", scope, code)
        for pid in app.pids:
            self.host.signal(pid, signal.Signals[sig])

    async def _gone_within(self, app: App, seconds: float) -> bool:
        waited = 0.0
        while any(self.host.alive(pid) for pid in app.pids):
            if waited >= seconds:
                return False
            await self.host.sleep(POLL_S)
            waited += POLL_S
        return True

    # --- the browser --------------------------------------------------------------------------

    async def redirect(self, browser: Browser | None, task: str) -> ActionResult:
        if self.action.tab_id is None:
            return self.refuse("no_tab", "no tab to redirect")
        if self.dry_run:
            return self.would(f"send tab {self.action.tab_id} to blocked.html")
        if browser is None:
            return self.refuse("no_browser", "the browser extension server isn't running")
        sent = await browser.send_action(self.action, task)
        detail = "sent to blocked.html" if sent else "no connected extension knows that tab"
        return self.result(sent, detail, method="browser")

    async def _systemctl(self, verb: str, *args: str) -> tuple[int, str]:
        # "--" ends the options, so a unit name can never be read as one.
        argv = ["systemctl", "--user", verb, *args[:-1], "--", args[-1]]
        return await self.host.run(argv, COMMAND_TIMEOUT_S)


def _scope_of(app: App) -> str | None:
    """The systemd scope to act on, when the app is alone in one."""
    return app.app_id if app.own_scope and app.app_id.endswith(".scope") else None


def _method(scope: str | None) -> Literal["scope", "signal"]:
    return "scope" if scope else "signal"


def _escape(text: str) -> str:
    return html.escape(text, quote=False)


# --- the ledger of what Warden froze -------------------------------------------------------


def _load(path: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(path.read_text())
        entries = data["entries"]
        if not isinstance(entries, list) or not all(
            isinstance(e, dict) and isinstance(e.get("app_id"), str) for e in entries
        ):
            raise ValueError("bad entries")
        return entries
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError):
        log.exception("the freeze ledger %s is unreadable; setting it aside", path)
        with contextlib.suppress(OSError):
            path.replace(path.with_suffix(".corrupt"))
        return []


def _save(path: Path, entries: list[dict[str, Any]]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"entries": entries}, indent=1))
    tmp.replace(path)


def _add(path: Path, entry: dict[str, Any]) -> None:
    entries = [e for e in _load(path) if e["app_id"] != entry["app_id"]]
    _save(path, [*entries, {**entry, "ts": time.time()}])


def _remove(path: Path, app_id: str | None) -> None:
    entries = _load(path)
    kept = [e for e in entries if e["app_id"] != app_id]
    if len(kept) != len(entries):
        _save(path, kept)
