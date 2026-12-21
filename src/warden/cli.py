"""The ``warden`` command line (Chunk 6).

    warden daemon                    run the service in the foreground (systemd runs this)
    warden start "physics worksheet" 45m   (or "physics worksheet, 45 min"; -y, --no-profile)
    warden profile "physics worksheet" 45m [--json]   compile a task profile; start nothing
    warden end [--reason TEXT]       end the session now, no model involved (logged; `stop` too)
    warden pause                     a 5-min break, one per 30 min: thaw, watch nothing
    warden resume                    end a break early
    warden override [APP]            ask for a blocked app back: a short talk with the model
    warden status [--json|--waybar [--plain]]
    warden doctor                    what works on this desktop, and what doesn't
    warden record [DIR] [--session ID]   dump a session as a replayable recording
    warden explain 10:42 [--window 60s] [--app NAME] [--session ID] [--json]
                                     what Warden did around a moment, and why
    warden summary [--date YYYY-MM-DD | --session ID] [--json]   a day at a glance
    warden thaw-all                  thaw everything Warden froze (the unit's ExecStopPost)

Every command but ``daemon``, ``profile``, ``doctor``, ``record``, ``explain`` and ``summary``
talks to the daemon over the control socket (``warden.control``). ``status --waybar`` always
prints one JSON line for a Waybar ``custom`` module (``return-type: json``), "Warden off"
when the daemon is down; ``--plain`` leaves out Pango markup, for omarchy-shell
(``warden.status``, docs/waybar.md). ``status``, the bar and ``doctor`` also say when the
model isn't answering (Claude Code out of usage, say) or the fallback answers for it: the
daemon learns it from the calls it makes anyway, and ``doctor`` itself never contacts the
model.

``start`` first compiles the task profile (Chunk 12, ``warden.agent.profile``) with the
model in ``[llm]`` and shows it; at a terminal it then asks whether to start with it, edit
it, or not start (``-y`` doesn't ask). If the model can't be asked, the profile is empty
(fail open) and the user may still fill it in. ``--no-profile`` asks no model.

``profile`` (Chunk 19) compiles the same profile and prints it, and starts nothing: the
window's Start tab runs ``warden profile TASK 45m --json`` and lets the user edit the lists
before it sends ``start``. ``--json`` prints only ``{"profile": {...}, "compiled": true,
"error": null}`` on stdout; it fails open like ``start``: when the model can't be asked,
``compiled`` is false, the lists are empty, ``error`` says why in one line, and it exits 0.

``end`` (Chunk 14) always works and never asks a model: at a terminal it asks why (Enter
skips), and the reason is logged with the session. ``stop`` is its old name.

``override`` (Chunk 14, ``warden.agent.override``) is a conversation in the terminal: pick a
blocked app (or name it), say why you need it, and the model grants a pass, denies, or ends
the session (after you confirm). The daemon runs the model and holds the limits; ``/end``
ends the session at any point, with no model. If the model can't be reached, it offers a
short fallback pass on your own words. docs/override.md has a Hyprland keybind for it.

``explain`` and ``summary`` (Chunk 18, ``warden.explain`` and ``warden.summary``) read the
log straight from the database, opened read-only, so they work whether the daemon runs or
not, and never ask a model.
"""

import argparse
import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import textwrap
import time
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

from warden.config import Config, ConfigError, LLMConfig, default_config_path, load_config
from warden.control import TIMEOUT_S, ControlError, NotRunning, default_socket_path, request
from warden.models import TaskProfile
from warden.status import (
    ask_status,
    clock_text,
    format_status,
    minutes_text,
    model_note,
    pauses_text,
    waybar,
)

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_DURATION = re.compile(r"(?:(?P<h>\d+)h)?(?:(?P<m>\d+)(?:m|min)?)?")
NOT_RUNNING = (
    "Warden is not running. Start it with `systemctl --user start warden` "
    "(or `warden daemon` in a terminal)."
)


def parse_duration(text: str) -> int:
    """Minutes in ``45``, ``45m``, ``2h``, ``1h30m`` or ``1h30``. Raises ``ValueError``."""
    match = _DURATION.fullmatch(text.strip().lower())
    if not match or not (match["h"] or match["m"]):
        raise ValueError(f"not a duration: {text!r} (try 45m, 2h or 1h30m)")
    minutes = int(match["h"] or 0) * 60 + int(match["m"] or 0)
    if minutes <= 0:
        raise ValueError("a session lasts at least a minute")
    return minutes


# A duration at the end of the task: "physics worksheet, 45 min", "essay for 2 hours",
# "thesis (1h30)". A unit is required, so "read chapter 4" keeps its 4.
_TRAILING_DURATION = re.compile(
    r"(?P<task>.*?)[\s,;:(\[\u2013\u2014-]*(?<!\w)(?:for\s+)?"
    r"(?P<duration>\d+\s*(?:h|hrs?|hours?)(?:\s*\d+\s*(?:m|mins?|minutes?)?)?"
    r"|\d+\s*(?:m|mins?|minutes?))"
    r"\s*[)\]]?\.?",
    re.IGNORECASE,
)


def split_duration(text: str) -> tuple[str, int | None]:
    """``text`` without the duration it ends with, and that duration in minutes; ``(text,
    None)`` when it ends with none (or that's all it holds)."""
    match = _TRAILING_DURATION.fullmatch(text.strip())
    if not match or not match["task"].strip():
        return text, None
    duration = re.sub(r"\s+", "", match["duration"].lower())
    duration = re.sub(r"hours?|hrs?", "h", duration)
    duration = re.sub(r"minutes?|mins?", "m", duration)
    try:
        return match["task"].strip(), parse_duration(duration)
    except ValueError:
        return text, None


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    socket_path = args.socket or default_socket_path()
    try:
        return args.run(args, socket_path)
    except ConfigError as e:
        print(f"warden: {e}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="warden", description="A focus-keeping agent.")
    parser.add_argument("--config", type=Path, help="config file (default: the usual one)")
    parser.add_argument("--socket", type=Path, help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    daemon = sub.add_parser("daemon", help="run the service in the foreground")
    daemon.add_argument("-v", "--verbose", action="store_true", help="log debug detail")
    daemon.add_argument(
        "--record",
        action="store_true",
        help="keep every model call as a cassette, for replay tests and evals",
    )
    daemon.set_defaults(run=cmd_daemon)

    start = sub.add_parser("start", help='start a session: warden start "task" 45m')
    start.add_argument(
        "task", help='what you are working on (it may end with the duration: "essay, 45 min")'
    )
    start.add_argument("duration", nargs="?", type=_duration_arg, help="45m, 2h, 1h30m or minutes")
    start.add_argument(
        "-y", "--yes", action="store_true", help="start with the compiled profile without asking"
    )
    start.add_argument(
        "--no-profile",
        action="store_true",
        help="ask no model: start with an empty task profile (the agent judges every app)",
    )
    start.set_defaults(run=cmd_start)

    profile = sub.add_parser(
        "profile",
        help='compile a task profile and print it; start nothing: warden profile "task" 45m',
    )
    profile.add_argument(
        "task", help='what you are working on (it may end with the duration: "essay, 45 min")'
    )
    profile.add_argument(
        "duration", nargs="?", type=_duration_arg, help="45m, 2h, 1h30m or minutes"
    )
    profile.add_argument(
        "--json", action="store_true", help="only JSON on stdout; exit 0 even if the model fails"
    )
    profile.set_defaults(run=cmd_profile)

    for name, text in (
        ("end", "end the session now, with no model involved"),
        ("stop", "the same as end"),
    ):
        end = sub.add_parser(name, help=text)
        end.add_argument(
            "--reason", help="why you're ending early (logged; asked at a terminal if left out)"
        )
        end.set_defaults(run=cmd_end)

    pause = sub.add_parser(
        "pause",
        help="take a 5-minute break (one per 30 min of the session); the end moves out to match",
    )
    pause.set_defaults(run=cmd_pause)

    resume = sub.add_parser("resume", help="end a break early; the session watches again")
    resume.set_defaults(run=cmd_resume)

    override = sub.add_parser("override", help="ask for a blocked app back: a short conversation")
    override.add_argument("app", nargs="?", help="the blocked app or site (default: pick one)")
    override.set_defaults(run=cmd_override)

    status = sub.add_parser("status", help="the session and what Warden sees")
    form = status.add_mutually_exclusive_group()
    form.add_argument("--json", action="store_true", help="the daemon's status as JSON")
    form.add_argument("--waybar", action="store_true", help="one JSON line for Waybar")
    status.add_argument(
        "--plain", action="store_true", help="with --waybar: plain text, not Pango markup"
    )
    status.set_defaults(run=cmd_status)

    doctor = sub.add_parser("doctor", help="check what works on this desktop")
    doctor.set_defaults(run=cmd_doctor)

    record = sub.add_parser("record", help="dump a session as a replayable recording")
    record.add_argument("dir", nargs="?", type=Path, help="a new or empty directory")
    record.add_argument("--session", help="session id or its first characters (default: last)")
    record.set_defaults(run=cmd_record)

    explain = sub.add_parser(
        "explain", help="what Warden did around a moment, and why: warden explain 10:42"
    )
    explain.add_argument(
        "when",
        nargs="*",
        metavar="TIME",
        help="HH:MM, HH:MM:SS or YYYY-MM-DD HH:MM[:SS], local time: today's, or the last "
        "session's at that time of day",
    )
    explain.add_argument(
        "--window",
        type=_window_arg,
        default=60.0,
        help="how far either side of the time to look: 60s, 2m, 1m30s (default 60s)",
    )
    explain.add_argument("--app", help="only what concerns this app or site (any part of its name)")
    explain.add_argument(
        "--session", help="session id or its first characters (without a time: all of it)"
    )
    explain.add_argument("--json", action="store_true", help="the explanation as JSON")
    explain.set_defaults(run=cmd_explain)

    summary = sub.add_parser(
        "summary", help="a day's sessions: time on task, distractions, overrides"
    )
    which = summary.add_mutually_exclusive_group()
    which.add_argument("--date", help="the day, YYYY-MM-DD (default: today)")
    which.add_argument("--session", help="one session: its id or first characters")
    summary.add_argument("--json", action="store_true", help="the summary as JSON")
    summary.set_defaults(run=cmd_summary)

    thaw = sub.add_parser("thaw-all", help="thaw everything Warden froze")
    thaw.set_defaults(run=cmd_thaw_all)

    # Not listed: makes a [dev] password_hash for the window's dev suite.
    dev_hash = sub.add_parser("dev-hash")
    dev_hash.set_defaults(run=cmd_dev_hash)
    return parser


def _duration_arg(text: str) -> int:
    try:
        return parse_duration(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from e


# --- daemon -------------------------------------------------------------------------------


def cmd_daemon(args: argparse.Namespace, socket_path: Path) -> int:
    from warden.daemon import Daemon
    from warden.notebook import Notebook
    from warden.store import Store

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    config = load_config(args.config)

    async def serve() -> None:
        from warden.agent.override import desk_llm_config
        from warden.llm import make_backend

        try:
            notebook: Notebook | None = Notebook()
        except Exception:  # fail open: Warden runs without the notebook
            logging.getLogger("warden").exception("can't open the study notebook")
            notebook = None
        with Store() as store:
            async with (
                make_backend(config.llm, record=args.record) as llm,
                make_backend(desk_llm_config(config), record=args.record) as desk,
            ):
                daemon = Daemon(
                    config,
                    store,
                    socket_path=socket_path,
                    llm=llm,
                    override_llm=desk,
                    notebook=notebook,
                )
                loop = asyncio.get_running_loop()
                for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                    loop.add_signal_handler(sig, daemon.stop)
                await daemon.run()

    try:
        asyncio.run(serve())
    except (ControlError, ValueError) as e:  # ValueError: --record with the replay backend
        print(f"warden: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_dev_hash(args: argparse.Namespace, socket_path: Path) -> int:
    """Ask for a password twice and print its ``[dev] password_hash`` line."""
    import getpass

    from warden.dev import hash_password

    first = getpass.getpass("dev suite password: ")
    if not first or getpass.getpass("again: ") != first:
        print("warden: the passwords are empty or don't match", file=sys.stderr)
        return 1
    print(f'password_hash = "{hash_password(first)}"')
    return 0


# --- start / stop / status ------------------------------------------------------------------


def _ask(
    cmd: str, socket_path: Path, *, timeout: float = TIMEOUT_S, **kwargs: Any
) -> dict[str, Any] | None:
    """The daemon's reply, or None (with a message on stderr) when it can't be asked."""
    try:
        return request(cmd, path=socket_path, timeout=timeout, **kwargs)
    except NotRunning:
        print(NOT_RUNNING, file=sys.stderr)
    except ControlError as e:
        print(f"warden: {e}", file=sys.stderr)
    return None


def cmd_start(args: argparse.Namespace, socket_path: Path) -> int:
    task, minutes = args.task, args.duration
    if minutes is None:
        task, minutes = split_duration(task)
        if minutes is None:
            print(
                'warden: how long? Give a duration: warden start "physics worksheet" 45m',
                file=sys.stderr,
            )
            return 2
    # Ask the daemon before the model: no point compiling a profile it would refuse.
    before = _ask("status", socket_path)
    if before is None:
        return 1
    running = (before.get("status") or {}).get("session")
    if running:
        print(
            f'warden: a session is already running ("{running.get("task")}"); '
            "end it with `warden end` first",
            file=sys.stderr,
        )
        return 1
    extra: dict[str, Any] = {}
    if not args.no_profile:
        try:
            profile = _profile_for(args, task, minutes)
        except KeyboardInterrupt:
            print("\nNot started.")
            return 130
        if profile is None:
            print("Not started.")
            return 1
        extra["profile"] = profile.model_dump(include=set(_PROFILE_LISTS))
    reply = _ask("start", socket_path, task=task, minutes=minutes, **extra)
    if reply is None:
        return 1
    if not reply.get("ok"):
        print(f"warden: {reply.get('error', 'the daemon refused')}", file=sys.stderr)
        return 1
    status = reply["status"]
    session = status["session"]
    print(
        f'Started "{session["task"]}" for {session["minutes"]} min, '
        f"until {clock_text(session['ends_at'])}."
    )
    if status.get("dry_run"):
        print("Dry run: Warden watches and logs, and acts on nothing (dry_run = true).")
    return 0


_PROFILE_LISTS = ("allowed_apps", "allowed_domains", "keywords", "forbidden")


def _profile_for(args: argparse.Namespace, task: str, minutes: int) -> TaskProfile | None:
    """Compile the task profile, show it, and at a terminal let the user accept, edit or
    decline it. None when they decline."""
    from warden.agent.profile import format_profile, review_profile

    config = load_config(args.config)
    profile = _compile_profile(config.llm, task, minutes)
    print(format_profile(profile))
    if args.yes or not _can_ask():
        return profile
    return review_profile(profile, ask=lambda prompt: input(prompt), say=print)


def _compile_profile(config: LLMConfig, task: str, minutes: int) -> TaskProfile:
    """The model's profile for ``task``; an empty one (fail open) when it can't be had."""
    from warden.agent.profile import compile_profile, empty_profile
    from warden.llm import make_backend

    print(f"Compiling a task profile ({_model_label(config)})…", flush=True)

    async def run() -> TaskProfile:
        async with make_backend(config) as llm:
            return await compile_profile(llm, task, minutes)

    try:
        with _quiet("warden.llm"):  # its failure line would repeat the one below
            return asyncio.run(run())
    except Exception as e:  # an LLMError, or a bug: either way the session still starts
        print(f"warden: couldn't compile a task profile: {e}", file=sys.stderr)
        print("The profile is empty: the agent will judge each app as it comes up.")
        return empty_profile(task, minutes)


def cmd_profile(args: argparse.Namespace, socket_path: Path) -> int:
    """Compile the task profile and print it, as ``start`` would; never starts a session.
    With ``--json``, stdout holds only the JSON, and a model (or config) that fails gives an
    empty profile with ``compiled`` false and exit 0 (fail open)."""
    from warden.agent.profile import empty_profile, format_profile, one_line
    from warden.daemon import MAX_TASK

    text, minutes = one_line(args.task), args.duration
    if minutes is None:
        text, minutes = split_duration(text)
        if minutes is None:
            print(
                'warden: how long? Give a duration: warden profile "physics worksheet" 45m',
                file=sys.stderr,
            )
            return 2
    if not text:
        print("warden: the task is empty: say what you're working on", file=sys.stderr)
        return 2
    if len(text) > MAX_TASK:
        print(
            f"warden: the task is too long ({len(text)} characters; at most {MAX_TASK})",
            file=sys.stderr,
        )
        return 2
    if not args.json:
        print(format_profile(_compile_profile(load_config(args.config).llm, text, minutes)))
        return 0
    error: str | None = None
    try:
        # Whatever a backend might print goes to stderr: stdout is the JSON alone.
        with contextlib.redirect_stdout(sys.stderr), _quiet("warden.llm"):
            llm = load_config(args.config).llm

            async def run() -> TaskProfile:
                from warden.agent.profile import compile_profile
                from warden.llm import make_backend

                async with make_backend(llm) as backend:
                    return await compile_profile(backend, text, minutes)

            profile = asyncio.run(run())
    except Exception as e:  # a ConfigError, an LLMError or a bug: an empty profile, all the same
        profile = empty_profile(text, minutes)
        error = _one_line_error(e)
    out = {"profile": profile.model_dump(mode="json"), "compiled": error is None, "error": error}
    print(json.dumps(out, ensure_ascii=True, indent=2))
    return 0


def _one_line_error(error: BaseException, limit: int = 300) -> str:
    """Why ``error`` happened, on one line and at most ``limit`` characters."""
    from warden.agent.profile import one_line

    text = one_line(str(error)) or type(error).__name__
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _model_label(config: LLMConfig) -> str:
    if config.backend == "ollama":
        return f"ollama {config.ollama.model}"
    if config.backend == "cloud":
        return f"cloud {config.cloud.model}"
    if config.backend == "google":
        return f"google {config.google.model}"
    return config.backend


@contextlib.contextmanager
def _quiet(logger_name: str) -> Iterator[None]:
    """Hide a logger's warnings for a while (the CLI has no log handler, so Python's last
    resort would print them)."""
    logger = logging.getLogger(logger_name)
    level = logger.level
    logger.setLevel(logging.ERROR)
    try:
        yield
    finally:
        logger.setLevel(level)


def _can_ask() -> bool:
    """Whether a person can answer at stdin."""
    try:
        return sys.stdin is not None and sys.stdin.isatty()
    except (ValueError, OSError):
        return False


def cmd_end(args: argparse.Namespace, socket_path: Path) -> int:
    """End the session. No model is asked, so it always works; at a terminal it asks why
    (Enter skips), and the reason is logged."""
    before = _ask("status", socket_path)
    if before is None:
        return 1
    session = (before.get("status") or {}).get("session")
    if not session:
        print("No session is running.")
        return 0
    reason = args.reason
    if reason is None and _can_ask():
        try:
            reason = input("Why are you ending early? (Enter to skip) ")
        except EOFError:
            reason = ""
        except KeyboardInterrupt:
            print("\nNot ended.")
            return 130
    return _end(socket_path, session, reason or "", say=print)


def _end(
    socket_path: Path, session: dict[str, Any], reason: str, *, say: Callable[[str], None]
) -> int:
    reply = _ask("end", socket_path, reason=reason)
    if reply is None:
        return 1
    if not reply.get("ok"):
        print(f"warden: {reply.get('error', 'the daemon refused')}", file=sys.stderr)
        return 1
    if not reply.get("stopped"):
        say("No session is running.")
        return 0
    left = session.get("remaining_s")
    early = f" ({minutes_text(left)} early)" if left else ""
    say(f'Ended "{session.get("task", "the session")}"{early}.')
    return 0


# --- pause ------------------------------------------------------------------------------------


def cmd_pause(args: argparse.Namespace, socket_path: Path) -> int:
    """Take a break: the daemon thaws what it froze and watches nothing until it's over."""
    reply = _ask("pause", socket_path)
    if reply is None:
        return 1
    if not reply.get("ok"):
        print(f"warden: {reply.get('error', 'the daemon refused')}", file=sys.stderr)
        return 1
    session = (reply.get("status") or {}).get("session") or {}
    until = session.get("paused_until")
    back = f" until {clock_text(float(until))}" if until else ""
    print(f"Paused{back}. Nothing is watched; `warden resume` to come back sooner.")
    if session.get("ends_at"):
        print(f"The session now ends at {clock_text(float(session['ends_at']))}.")
    if "pauses_max" in session:
        print(pauses_text(session))
    return 0


def cmd_resume(args: argparse.Namespace, socket_path: Path) -> int:
    """End a break early."""
    reply = _ask("resume", socket_path)
    if reply is None:
        return 1
    if not reply.get("ok"):
        print(f"warden: {reply.get('error', 'the daemon refused')}", file=sys.stderr)
        return 1
    if not reply.get("resumed"):
        print("Nothing is paused.")
        return 0
    session = (reply.get("status") or {}).get("session") or {}
    end = f" The session ends at {clock_text(float(session['ends_at']))}." if session else ""
    print(f"Back on.{end}")
    return 0


# --- override (Chunk 14) ----------------------------------------------------------------------


def cmd_override(args: argparse.Namespace, socket_path: Path) -> int:
    if not _can_ask():
        print("warden: `warden override` is a conversation: run it in a terminal", file=sys.stderr)
        return 2
    try:
        label = _model_label(load_config(args.config).llm)
    except ConfigError:
        label = "the model"
    return run_override(socket_path, args.app, ask=input, say=print, wait=_thinking, label=label)


def run_override(
    socket_path: Path,
    app: str | None,
    *,
    ask: Callable[[str], str],
    say: Callable[[str], None],
    wait: Callable[[bool], None] = lambda on: None,
    label: str = "the model",
    width: int | None = None,
) -> int:
    """The ``warden override`` conversation, with ``ask``/``say`` standing for the
    terminal (and ``wait`` showing that the model is thinking). The daemon runs the model
    and holds every limit; this only talks."""
    before = _ask("status", socket_path)
    if before is None:
        return 1
    session = (before.get("status") or {}).get("session")
    if not session:
        say("No session is running.")
        return 0
    if "blocked" not in session:
        say("This Warden daemon predates `warden override`: systemctl --user restart warden")
        return 1
    if not session["blocked"]:
        say("Nothing is blocked right now, so there's nothing to override.")
        say("To stop working: `warden end`.")
        return 0
    if session.get("overrides_left", 0) <= 0:
        say(f"You've used all {session.get('overrides_max', 0)} overrides this session.")
        say("To stop working: `warden end` ends the session.")
        return 1
    oid: str | None = None
    try:
        choice = _pick(session["blocked"], app, ask=ask, say=say)
        if choice is None:
            return 1
        opened = _ask("override_open", socket_path, app_id=choice["key"])
        if opened is None:
            return 1
        if not opened.get("ok"):
            print(f"warden: {opened.get('error', 'the daemon refused')}", file=sys.stderr)
            return 1
        oid = opened["id"]
        return _talk(
            socket_path, session, opened, ask=ask, say=say, wait=wait, label=label, width=width
        )
    except (EOFError, KeyboardInterrupt):
        say("")
        say("Nothing changed.")
        return 130
    finally:
        if oid is not None:
            with contextlib.suppress(ControlError):
                request("override_close", path=socket_path, id=oid)


def _talk(
    socket_path: Path,
    session: dict[str, Any],
    opened: dict[str, Any],
    *,
    ask: Callable[[str], str],
    say: Callable[[str], None],
    wait: Callable[[bool], None],
    label: str,
    width: int | None,
) -> int:
    oid, name = opened["id"], _safe(opened["app"]["name"])
    timeout = float(opened.get("say_timeout_s", 65.0)) + 5.0
    left, most = opened["overrides_left"], opened["overrides_max"]
    say(f"Why do you need {name}?")
    say(f"({left} of {most} overrides left · /end ends the session · Ctrl-C leaves)")
    while True:
        text = ask("> ").strip()
        if not text:
            continue
        if text.casefold() == "/end":
            try:
                reason = ask("Why are you ending early? (Enter to skip) ")
            except EOFError:
                reason = ""
            return _end(socket_path, session, reason, say=say)
        wait(True)
        try:
            reply = _ask("override_say", socket_path, timeout=timeout, id=oid, text=text)
        finally:
            wait(False)
        if reply is None:
            return 1
        if not reply.get("ok"):
            print(f"warden: {reply.get('error', 'the daemon refused')}", file=sys.stderr)
            return 1
        if reply.get("text"):
            say(_wrapped("warden: ", reply["text"], width))
        if reply.get("failed"):
            return _model_failed(socket_path, opened, reply, ask=ask, say=say, label=label)
        if reply.get("decision") is not None:
            return _decided(socket_path, session, opened, reply, ask=ask, say=say)
        if reply.get("over"):
            say(f"No decision after {opened['max_turns']} replies: nothing changed.")
            return 1
        if not reply.get("text"):
            say("warden: (no usable answer: try saying it another way)")


def _decided(
    socket_path: Path,
    session: dict[str, Any],
    opened: dict[str, Any],
    reply: dict[str, Any],
    *,
    ask: Callable[[str], str],
    say: Callable[[str], None],
) -> int:
    decision, name = reply["decision"], _safe(opened["app"]["name"])
    if decision["action"] == "grant":
        if reply.get("applied"):
            say(_pass_line(name, reply))
            return 0
        say(f"No pass: {reply.get('why', 'the daemon refused it')}.")
        return 1
    if decision["action"] == "deny":
        say(f"Denied: {decision['reason']}")
        say("Nothing changed. To stop working, `warden end` ends the session.")
        return 1
    try:
        answer = ask("End the session now? [Y/n] ")
    except EOFError:
        answer = "n"
    if answer.strip().casefold() in ("", "y", "yes"):
        return _end(socket_path, session, decision["reason"], say=say)
    say("The session goes on.")
    return 0


def _model_failed(
    socket_path: Path,
    opened: dict[str, Any],
    reply: dict[str, Any],
    *,
    ask: Callable[[str], str],
    say: Callable[[str], None],
    label: str,
) -> int:
    name = _safe(opened["app"]["name"])
    if reply.get("unreachable"):
        say(f"Can't reach the model ({label}): {_safe(reply['failed'], 160)}.")
    else:
        say(f"The model gave no usable answer ({_safe(reply['failed'], 160)}).")
    minutes = reply.get("fallback") or 0
    if minutes:
        try:
            answer = ask(f"Take a {minutes}-minute pass for {name} on what you said? [y/N] ")
        except EOFError:
            answer = "n"
        if answer.strip().casefold() in ("y", "yes"):
            granted = _ask("override_fallback", socket_path, id=opened["id"])
            if granted is not None and granted.get("ok") and granted.get("applied"):
                say(_pass_line(name, granted))
                return 0
            why = (granted or {}).get("why") or (granted or {}).get("error") or "refused"
            say(f"No pass: {why}.")
            return 1
    say("Nothing changed. `warden end` ends the session if you want to stop.")
    return 1


def _pick(
    blocked: list[dict[str, Any]],
    app: str | None,
    *,
    ask: Callable[[str], str],
    say: Callable[[str], None],
) -> dict[str, Any] | None:
    """The blocked key the user means: named on the command line, the only one, or picked
    from a numbered list."""
    if app:
        want = app.strip().casefold()
        exact = [b for b in blocked if want in (b["key"].casefold(), b["name"].casefold())]
        some = exact or [
            b for b in blocked if want in b["name"].casefold() or want in b["key"].casefold()
        ]
        if len(some) == 1:
            return some[0]
        if not some:
            listed = ", ".join(_safe(b["name"]) for b in blocked)
            say(f"{_safe(app)} isn't blocked. Blocked now: {listed}")
            return None
        blocked = some
    elif len(blocked) == 1:
        only = blocked[0]
        say(f"Blocked: {_safe(only['name'])} ({_blocked_text(only)})")
        return only
    say("Blocked now:")
    names = [_safe(b["name"]) for b in blocked]
    pad = max(len(n) for n in names)
    for i, (b, n) in enumerate(zip(blocked, names, strict=True), 1):
        say(f"  {i}  {n:<{pad}}  {_blocked_text(b)}")
    while True:
        answer = ask("Which one? ").strip()
        if answer.isdigit() and 1 <= int(answer) <= len(blocked):
            return blocked[int(answer) - 1]
        named = [b for b in blocked if answer.casefold() == b["name"].casefold()]
        if len(named) == 1:
            return named[0]
        say(f"Type a number from 1 to {len(blocked)}.")


def _blocked_text(b: dict[str, Any]) -> str:
    strikes = b.get("strikes") or 0
    return (
        f"{b['status']}, {strikes} strike{'s' if strikes != 1 else ''}" if strikes else b["status"]
    )


def _pass_line(name: str, reply: dict[str, Any]) -> str:
    granted = reply["pass"]
    left = reply.get("overrides_left")
    tail = "" if left is None else f" {left} override{'s' if left != 1 else ''} left."
    until = clock_text(granted["until"])
    return f"Pass: {name} for {granted['minutes']} min, until {until}.{tail}"


def _wrapped(prefix: str, text: str, width: int | None) -> str:
    columns = width or min(shutil.get_terminal_size().columns, 88)
    return textwrap.fill(
        _safe(text, 1000),
        width=max(40, columns),
        initial_indent=prefix,
        subsequent_indent=" " * len(prefix),
    )


def _safe(text: object, limit: int = 60) -> str:
    """Text from the desktop or the model, fit for the terminal: one line, no control
    characters (so no escape sequences), capped."""
    return " ".join(_CONTROL.sub(" ", str(text)).split())[:limit]


def _thinking(on: bool) -> None:
    sys.stdout.write("warden is thinking…" if on else "\r\033[K")
    sys.stdout.flush()


def cmd_status(args: argparse.Namespace, socket_path: Path) -> int:
    if args.plain and not args.waybar:
        print("warden: --plain goes with --waybar", file=sys.stderr)
        return 2
    if args.waybar:
        bar_status, down = ask_status(socket_path)
        print(json.dumps(waybar(bar_status, down=down, markup=not args.plain)))
        return 0
    try:
        reply = request("status", path=socket_path)
    except NotRunning:
        reply = None
    except ControlError as e:
        print(f"warden: {e}", file=sys.stderr)
        return 1
    status = None if reply is None else reply.get("status")
    if args.json:
        print(json.dumps({"running": False} if status is None else {"running": True, **status}))
        return 0 if status is not None else 1
    if status is None:
        print(NOT_RUNNING)
        return 1
    print(format_status(status))
    return 0


# --- doctor -------------------------------------------------------------------------------


def cmd_doctor(args: argparse.Namespace, socket_path: Path) -> int:
    for line in doctor_lines(args.config, socket_path=socket_path):
        print(line)
    return 0


def doctor_lines(
    config_path: Path | None,
    *,
    socket_path: Path,
    ask: Callable[[], dict[str, Any] | None] | None = None,
    detect_focus: Callable[[], object] | None = None,
    gpu_lines: Callable[[], list[str]] | None = None,
    count_apps: Callable[[], int] | None = None,
    systemd_version: Callable[[], int | None] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    cgroup_root: Path = Path("/sys/fs/cgroup"),
) -> list[str]:
    """The lines ``warden doctor`` prints. Each check fails soft: a check that breaks says
    so on its line. The keyword arguments let tests stand in for the machine."""
    lines = ["Warden doctor"]

    def check(name: str, run: Callable[[], list[str]]) -> None:
        try:
            lines.extend(f"  {line}" for line in run())
        except Exception as e:
            lines.append(f"  {name}: check failed ({type(e).__name__}: {e})")

    path = config_path or default_config_path()
    config: Config | None = None

    def config_check() -> list[str]:
        nonlocal config
        try:
            config = load_config(path)
        except ConfigError as e:
            return [f"config: BROKEN: {e}"]
        where = str(path) if path.exists() else f"{path} (no file: defaults)"
        return [f"config: {where} · dry_run = {str(config.dry_run).lower()}"]

    check("config", config_check)

    status: dict[str, Any] | None = None

    def daemon_check() -> list[str]:
        nonlocal status
        reply = (ask or (lambda: _quiet_status(socket_path)))()
        if reply is None:
            return [f"daemon: not running ({socket_path}): `systemctl --user start warden`"]
        status = reply
        session = status.get("session")
        out = [f"daemon: running (pid {status.get('pid')}) on {socket_path}"]
        if session:
            out.append(f'session: "{session["task"]}", {minutes_text(session["remaining_s"])} left')
        else:
            out.append("session: none")
        return out

    check("daemon", daemon_check)

    def systemd_check() -> list[str]:
        version = (systemd_version or _systemd_version)()
        if version is None:
            return ["systemd: not found: freezing apps needs `systemctl --user freeze`"]
        verdict = "ok" if version >= 254 else "too old: freezing scopes needs 254+; SIGSTOP is used"
        return [f"systemd: {version} ({verdict})"]

    check("systemd", systemd_check)

    def cgroup_check() -> list[str]:
        if (cgroup_root / "cgroup.controllers").exists():
            return ["cgroups: v2 (ok)"]
        return ["cgroups: not v2: app grouping falls back to process trees"]

    check("cgroups", cgroup_check)

    def apps_check() -> list[str]:
        n = (count_apps or _count_apps)()
        if n:
            return [f"apps: {n} apps found now (grouping works)"]
        return ["apps: none found: is this a graphical session?"]

    check("apps", apps_check)

    def gpu_check() -> list[str]:
        if gpu_lines is not None:
            return gpu_lines()
        from warden.sensors.gpu import doctor as gpu_doctor

        return gpu_doctor()

    check("GPU", gpu_check)

    def focus_check() -> list[str]:
        if detect_focus is not None:
            adapter = detect_focus()
        else:
            from warden.adapters.base import detect

            adapter = detect()
        here = getattr(adapter, "name", None)
        out = [f"focus: {here or 'no adapter here: focus unknown, everything else works'}"]
        if status is not None and status.get("focus_adapter") != here:
            daemon_has = status.get("focus_adapter") or "none"
            out.append(
                f"focus: the daemon sees {daemon_has}: its environment differs from this shell's "
                "(is it started after the graphical session?)"
            )
        return out

    check("focus", focus_check)

    def browser_check() -> list[str]:
        if status is None:
            return ["browser: unknown (the daemon is not running)"]
        browser = status.get("browser") or {}
        port = config.browser.port if config is not None else 8765
        if not browser.get("listening"):
            return [f"browser: server not running: is port {port} taken? (see the daemon's log)"]
        if browser.get("connected"):
            return [f"browser: extension connected ({browser['connected']})"]
        if config is not None and config.browser.token:
            token = "the [browser] token from your config"
        else:  # where the daemon generated it; never print the token itself
            from warden.browser import default_token_path

            token = f"the token in {default_token_path()}"
        return [
            "browser: extension not connected: load extension/ in chrome://extensions and paste "
            f"{token} into its options"
        ]

    check("browser", browser_check)

    def notify_check() -> list[str]:
        if which("notify-send"):
            return ["notifications: notify-send found"]
        return ["notifications: notify-send missing: install libnotify"]

    check("notifications", notify_check)

    def model_check() -> list[str]:
        if config is None:
            return []
        lines = main_model()
        llm = config.llm
        if llm.fallback and llm.fallback != llm.backend and llm.backend != "replay":
            what = (
                f"ollama {llm.ollama.model} at {llm.ollama.url}"
                if llm.fallback == "ollama"
                else f"{llm.fallback} {getattr(llm, llm.fallback).model}"
            )
            lines.append(f"model fallback: {what}, asked only when the model gives no answer")
        return lines

    def main_model() -> list[str]:
        assert config is not None
        llm = config.llm
        if llm.backend == "claude-code":
            found = which(llm.claude_code.command)
            if found is None:
                return [
                    f"model: claude-code: {llm.claude_code.command!r} not found: install Claude "
                    "Code, or set [llm.claude_code] command to its full path"
                ]
            return [
                f"model: claude-code {llm.claude_code.model} (effort {llm.claude_code.effort or 'default'}) "
                f"via {found}, on your Claude Code login (not contacted)"
            ]
        if llm.backend == "ollama":
            return [f"model: ollama {llm.ollama.model} at {llm.ollama.url} (not contacted)"]
        if llm.backend == "cloud":
            key = "set" if os.environ.get("ANTHROPIC_API_KEY") else "MISSING"
            return [f"model: cloud {llm.cloud.model} (ANTHROPIC_API_KEY {key})"]
        if llm.backend == "google":
            from warden.llm.google import api_key

            key = "set" if api_key() else "MISSING"
            return [f"model: google {llm.google.model} (GEMINI_API_KEY {key})"]
        return ["model: replay (cassettes only)"]

    check("model", model_check)

    def model_now_check() -> list[str]:
        """What the daemon's own calls found, while the model isn't answering or the
        fallback answers for it. Doctor itself never contacts the model."""
        note = None if status is None else model_note(status)
        if note is None:
            return []
        if note.css == "fallback":
            return [f"model now: the fallback ({note.fallback}) is answering{note.since}{note.why}"]
        out = [
            f"model now: NOT ANSWERING{note.since}{note.why}: Warden takes no action on apps "
            "it can't judge"
        ]
        if note.last_failure:
            out.append(f"model last failure: {note.last_failure}")
        return out

    check("model now", model_now_check)

    def db_check() -> list[str]:
        from warden.store import default_db_path

        db = default_db_path()
        if not db.exists():
            return [f"database: {db} (not created yet)"]
        return [f"database: {db} ({db.stat().st_size / 1e6:.1f} MB)"]

    check("database", db_check)
    return lines


def _quiet_status(socket_path: Path) -> dict[str, Any] | None:
    try:
        reply = request("status", path=socket_path, timeout=2.0)
    except ControlError:
        return None
    return reply.get("status")


def _systemd_version() -> int | None:
    tool = shutil.which("systemctl")
    if tool is None:
        return None
    out = subprocess.run([tool, "--version"], capture_output=True, text=True, timeout=5).stdout
    match = re.match(r"systemd (\d+)", out)
    return int(match[1]) if match else None


def _count_apps() -> int:
    from warden.sensors.groups import group
    from warden.sensors.procs import ProcSampler

    return len(group(ProcSampler().snapshot()))


# --- record -------------------------------------------------------------------------------


def default_recordings_dir() -> Path:
    from warden.store import default_db_path

    return default_db_path().parent / "recordings"


def cmd_record(args: argparse.Namespace, socket_path: Path) -> int:
    from warden.store import Store, load_recording

    with Store() as store:
        sessions = store.sessions()
        if not sessions:
            print("No session to record yet: start one with `warden start`.", file=sys.stderr)
            return 1
        if args.session:
            found = [r for r in sessions if r.state.session_id.startswith(args.session)]
            if len(found) != 1:
                what = "no session" if not found else f"{len(found)} sessions"
                print(f"warden: {what} match {args.session!r}", file=sys.stderr)
                return 1
            record = found[0]
        else:
            record = sessions[-1]
        session_id = record.state.session_id
        stamp = time.strftime("%Y%m%d-%H%M", time.localtime(record.state.started_at))
        target = args.dir or default_recordings_dir() / f"{stamp}-{session_id[:8]}"
        try:
            store.record_session(target, session_id)
        except FileExistsError as e:
            print(f"warden: {e}", file=sys.stderr)
            return 1
    recording = load_recording(target)
    print(
        f'Recorded "{record.state.task.task}" ({session_id[:8]}) to {target}: '
        f"{len(recording.snapshots)} snapshots, {len(recording.events)} events."
    )
    print("It holds window and tab titles: read it before sharing or committing it.")
    return 0


# --- explain / summary (Chunk 18) -----------------------------------------------------------


class _NoHistory(Exception):
    """What the user sees instead of an explanation or a summary, and the exit code."""

    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


def _clock() -> float:
    return time.time()


def _window_arg(text: str) -> float:
    from warden.explain import parse_window

    try:
        return parse_window(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from e


@contextlib.contextmanager
def _history() -> Iterator[Any]:
    """The store, opened read-only; ``_NoHistory`` when there is none to read."""
    from warden.store import Store, StoreError, default_db_path

    path = default_db_path()
    if not path.exists():
        raise _NoHistory(
            f"No history yet: Warden hasn't logged anything ({path} doesn't exist). "
            "Start a session with `warden start`."
        )
    try:
        store = Store(path, read_only=True)
    except StoreError as e:
        raise _NoHistory(f"warden: {e}") from e
    with store:
        yield store


def _sessions(store: Any, prefix: str | None) -> list[Any]:
    """Every session, or the one ``prefix`` names; ``_NoHistory`` when there is none."""
    from warden.explain import match_session

    records = store.sessions()
    if not records:
        raise _NoHistory("No sessions logged yet: start one with `warden start`.")
    if prefix is None:
        return records
    try:
        return [match_session(records, prefix)]
    except LookupError as e:
        raise _NoHistory(f"warden: {e}") from e


def _logs(store: Any, records: Sequence[Any]) -> list[Any]:
    found = (store.session_log(r.state.session_id) for r in records)
    return [log for log in found if log is not None]


def _stale_s(config_path: Path | None) -> float:
    """How long an app table vouches for what was running: a few of the daemon's logging
    intervals, and at least ``explain.STALE_S``."""
    from warden.explain import STALE_S

    try:
        daemon = load_config(config_path).daemon
    except ConfigError:
        return STALE_S
    return max(STALE_S, 3 * daemon.snapshot_every_s, 3 * daemon.tick_s)


def _read_history[T](read: Callable[[Any], T]) -> T:
    """``read(store)`` on the store opened read-only; ``_NoHistory`` for a store that is
    missing, empty or unreadable."""
    import sqlite3

    from pydantic import ValidationError

    from warden.store import StoreError, default_db_path

    try:
        with _history() as store:
            return read(store)
    except (sqlite3.Error, StoreError, ValidationError) as e:
        raise _NoHistory(f"warden: can't read the history in {default_db_path()} ({e})") from e


def _print_json(result: Any) -> None:
    # ensure_ascii: every control or non-ASCII character in a title is escaped, never sent
    # raw to the terminal.
    print(json.dumps(result.model_dump(mode="json"), ensure_ascii=True, indent=2))


def cmd_explain(args: argparse.Namespace, socket_path: Path) -> int:
    from warden.explain import (
        explain,
        format_explanation,
        resolve_time,
        session_end,
        sessions_near,
    )

    when = " ".join(args.when).strip()
    if not when and args.session is None:
        print(
            "warden: when? Give a time: `warden explain 10:42` (or a session: --session ID)",
            file=sys.stderr,
        )
        return 2
    now = _clock()

    def read(store: Any) -> tuple[list[Any], float | None, float, float]:
        records = _sessions(store, args.session)
        at: float | None = None
        if when:
            try:
                at = resolve_time(when, records, now=now, window_s=args.window)
            except ValueError as e:
                raise _NoHistory(f"warden: {e}", 2) from e
            since, until = at - args.window, at + args.window
        else:  # --session alone: all of it
            since, until = records[0].state.started_at, session_end(records[0], now)
        return _logs(store, sessions_near(records, since, until, now=now)), at, since, until

    try:
        logs, at, since, until = _read_history(read)
    except _NoHistory as e:
        print(e, file=sys.stderr)
        return e.code
    result = explain(
        logs, since=since, until=until, at=at, app=args.app, now=now, stale_s=_stale_s(args.config)
    )
    if args.json:
        _print_json(result)
    else:
        print(format_explanation(result))
    return 0


def cmd_summary(args: argparse.Namespace, socket_path: Path) -> int:
    from warden.explain import local_date
    from warden.summary import format_summary, parse_date, sessions_on, summarize

    now = _clock()
    day = None
    if args.session is None:
        try:
            day = parse_date(args.date) if args.date else local_date(now, None)
        except ValueError as e:
            print(f"warden: {e}", file=sys.stderr)
            return 2

    def read(store: Any) -> list[Any]:
        records = _sessions(store, args.session)
        chosen = records if day is None else sessions_on(records, day, now=now)
        return _logs(store, chosen)

    try:
        logs = _read_history(read)
    except _NoHistory as e:
        print(e, file=sys.stderr)
        return e.code
    result = summarize(logs, now=now, day=day, stale_s=_stale_s(args.config))
    if args.json:
        _print_json(result)
    else:
        print(format_summary(result))
    return 0


# --- thaw-all -----------------------------------------------------------------------------


def cmd_thaw_all(args: argparse.Namespace, socket_path: Path) -> int:
    """Thaw every app in the freeze ledger: the service's ``ExecStopPost``, a backstop for
    a daemon that died before it could thaw them itself."""
    from warden.actuators import thaw_all

    results = asyncio.run(thaw_all())
    if not results:
        print("Nothing is frozen by Warden.")
    for result in results:
        print(f"{'thawed' if result.ok else 'could not thaw'} {result.app_id}: {result.detail}")
    return 0 if all(result.ok for result in results) else 1


if __name__ == "__main__":
    sys.exit(main())
