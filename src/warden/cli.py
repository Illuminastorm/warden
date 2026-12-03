"""The ``warden`` command line (Chunk 6).

    warden daemon                    run the service in the foreground (systemd runs this)
    warden start "physics worksheet" 45m   (or "physics worksheet, 45 min"; -y, --no-profile)
    warden stop                      end the session now (logged as an override)
    warden status [--json|--waybar]
    warden doctor                    what works on this desktop, and what doesn't
    warden record [DIR] [--session ID]   dump a session as a replayable recording
    warden thaw-all                  thaw everything Warden froze (the unit's ExecStopPost)

Every command but ``daemon``, ``doctor`` and ``record`` talks to the daemon over the
control socket (``warden.control``). ``status --waybar`` always prints one JSON line for a
Waybar ``custom`` module (``return-type: json``), "Warden off" when the daemon is down.

``start`` first compiles the task profile (Chunk 12, ``warden.agent.profile``) with the
model in ``[llm]`` and shows it; at a terminal it then asks whether to start with it, edit
it, or not start (``-y`` doesn't ask). If the model can't be asked, the profile is empty
(fail open) and the user may still fill it in. ``--no-profile`` asks no model.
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
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from warden.config import Config, ConfigError, LLMConfig, default_config_path, load_config
from warden.control import ControlError, NotRunning, default_socket_path, request
from warden.models import TaskProfile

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

    stop = sub.add_parser("stop", help="end the session now")
    stop.set_defaults(run=cmd_stop)

    status = sub.add_parser("status", help="the session and what Warden sees")
    form = status.add_mutually_exclusive_group()
    form.add_argument("--json", action="store_true", help="the daemon's status as JSON")
    form.add_argument("--waybar", action="store_true", help="one JSON line for Waybar")
    status.set_defaults(run=cmd_status)

    doctor = sub.add_parser("doctor", help="check what works on this desktop")
    doctor.set_defaults(run=cmd_doctor)

    record = sub.add_parser("record", help="dump a session as a replayable recording")
    record.add_argument("dir", nargs="?", type=Path, help="a new or empty directory")
    record.add_argument("--session", help="session id or its first characters (default: last)")
    record.set_defaults(run=cmd_record)

    thaw = sub.add_parser("thaw-all", help="thaw everything Warden froze")
    thaw.set_defaults(run=cmd_thaw_all)
    return parser


def _duration_arg(text: str) -> int:
    try:
        return parse_duration(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from e


# --- daemon -------------------------------------------------------------------------------


def cmd_daemon(args: argparse.Namespace, socket_path: Path) -> int:
    from warden.daemon import Daemon
    from warden.store import Store

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    config = load_config(args.config)

    async def serve() -> None:
        with Store() as store:
            daemon = Daemon(config, store, socket_path=socket_path)
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                loop.add_signal_handler(sig, daemon.stop)
            await daemon.run()

    try:
        asyncio.run(serve())
    except ControlError as e:
        print(f"warden: {e}", file=sys.stderr)
        return 1
    return 0


# --- start / stop / status ------------------------------------------------------------------


def _ask(cmd: str, socket_path: Path, **kwargs: Any) -> dict[str, Any] | None:
    """The daemon's reply, or None (with a message on stderr) when it can't be asked."""
    try:
        return request(cmd, path=socket_path, **kwargs)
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
            "end it with `warden stop` first",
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
        f"until {_clock(session['ends_at'])}."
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


def _model_label(config: LLMConfig) -> str:
    if config.backend == "ollama":
        return f"ollama {config.ollama.model}"
    if config.backend == "cloud":
        return f"cloud {config.cloud.model}"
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


def cmd_stop(args: argparse.Namespace, socket_path: Path) -> int:
    before = _ask("status", socket_path)
    if before is None:
        return 1
    reply = _ask("stop", socket_path)
    if reply is None:
        return 1
    if not reply.get("stopped"):
        print("No session is running.")
        return 0
    session = (before.get("status") or {}).get("session") or {}
    left = session.get("remaining_s")
    early = f" ({_minutes(left)} early)" if left else ""
    print(f'Stopped "{session.get("task", "the session")}"{early}.')
    return 0


def cmd_status(args: argparse.Namespace, socket_path: Path) -> int:
    try:
        reply = request("status", path=socket_path)
    except NotRunning:
        reply = None
    except ControlError as e:
        if args.waybar:
            reply = None
        else:
            print(f"warden: {e}", file=sys.stderr)
            return 1
    status = None if reply is None else reply.get("status")
    if args.waybar:
        print(json.dumps(waybar(status)))
        return 0
    if args.json:
        print(json.dumps({"running": False} if status is None else {"running": True, **status}))
        return 0 if status is not None else 1
    if status is None:
        print(NOT_RUNNING)
        return 1
    print(format_status(status))
    return 0


def format_status(status: dict[str, Any]) -> str:
    """``warden status`` as text."""
    mode = "dry run: nothing is acted on" if status.get("dry_run") else "live: Warden acts"
    lines = [f"Warden is running ({mode})."]
    session = status.get("session")
    if session is None:
        lines.append('No session. Start one with `warden start "what you are doing" 45m`.')
    else:
        lines.append(
            f'Session: "{session["task"]}", {_minutes(session["remaining_s"])} left of '
            f"{session['minutes']} min (until {_clock(session['ends_at'])})"
        )
        focused = session.get("focused")
        if focused:
            title = f" — {focused['title']}" if focused.get("title") else ""
            lines.append(f"  focused: {focused['name']}{title}")
        apps = "?" if session.get("apps") is None else session["apps"]
        focus = session.get("focus_adapter") or "none"
        lines.append(f"  apps: {apps} · triggers so far: {session['triggers']} · focus: {focus}")
        if session.get("frozen"):
            lines.append(f"  frozen: {', '.join(session['frozen'])}")
    browser = status.get("browser") or {}
    if not browser.get("listening"):
        lines.append("Browser extension: server not running (see `warden doctor`)")
    elif browser.get("connected"):
        lines.append("Browser extension: connected")
    else:
        lines.append("Browser extension: not connected")
    return "\n".join(lines)


def waybar(status: dict[str, Any] | None) -> dict[str, str]:
    """One Waybar module state: ``text``, ``tooltip`` and ``class`` (off, idle, active,
    offtask)."""
    if status is None:
        return {"text": "Warden off", "tooltip": "The warden daemon is not running", "class": "off"}
    session = status.get("session")
    if session is None:
        return {"text": "", "tooltip": "Warden: no session", "class": "idle"}
    task = session["task"] if len(session["task"]) <= 24 else session["task"][:23] + "…"
    offtask = bool(session.get("offtask"))
    tooltip = f'"{session["task"]}" until {_clock(session["ends_at"])}'
    if status.get("dry_run"):
        tooltip += " (dry run)"
    return {
        "text": f"{_minutes(session['remaining_s'])} · {task}",
        "tooltip": tooltip,
        "class": "offtask" if offtask else "active",
    }


def _minutes(seconds: float) -> str:
    minutes = max(0, round(seconds / 60))
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60}h{minutes % 60:02d}"


def _clock(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%H:%M")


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
            out.append(f'session: "{session["task"]}", {_minutes(session["remaining_s"])} left')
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
        if not browser.get("listening"):
            return ["browser: server not running: is port 8765 taken? (see the daemon's log)"]
        if browser.get("connected"):
            return [f"browser: extension connected ({browser['connected']})"]
        return [
            "browser: extension not connected: load extension/ in chrome://extensions and paste "
            "the token from `python -m warden.browser --show-token` into its options"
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
        llm = config.llm
        if llm.backend == "ollama":
            return [f"model: ollama {llm.ollama.model} at {llm.ollama.url} (not contacted)"]
        if llm.backend == "cloud":
            key = "set" if os.environ.get("ANTHROPIC_API_KEY") else "MISSING"
            return [f"model: cloud {llm.cloud.model} (ANTHROPIC_API_KEY {key})"]
        return ["model: replay (cassettes only)"]

    check("model", model_check)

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
