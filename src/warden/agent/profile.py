"""Compile the declared task into a ``TaskProfile``, once per session (Chunk 12).

``warden start "physics worksheet" 45m`` asks the model once, with the prompt in
``prompts/profile.md``, for four lists. The user sees them and may edit them before the
session starts (``review_profile``); the daemon keeps what they accepted in
``SessionState.task``::

    async with make_backend(config.llm) as llm:
        try:
            profile = await compile_profile(llm, "physics worksheet", 45)
        except LLMError:
            profile = empty_profile("physics worksheet", 45)  # fail open: the agent judges each app

What the lists mean. The agent's cheap path (Chunk 13) reads them through ``match_app`` and
``match_domain``, which return "on", "off" or None (the profile doesn't say):

- ``allowed_apps``: program names the task needs. A running app of that name is on-task.
- ``allowed_domains``: sites the task needs. A tab on one of them, or a subdomain, is on-task.
- ``keywords``: words that suggest on-task work in a window or tab title. Hints for the agent
  only: titles are untrusted, so a keyword never settles anything by itself.
- ``forbidden``: program names and domains that are clearly off-task for this task.

When entries overlap, the most specific domain wins and a tie goes to "on" (fail open).

The harness, not the prompt, guarantees the shape of every profile:

- The task and minutes are the user's: the model never sets them.
- Entries are normalized: lowercase program names, bare domains (no scheme, ``www.``, port
  or path; IDNs as punycode), one-line keywords without markup. No wildcards, categories or
  control characters; an entry that can't be normalized is dropped.
- Each list is deduplicated and capped at ``MAX_ITEMS``.
- An entry both allowed and forbidden is only allowed.
- The model can neither allow nor forbid a browser, a terminal or the desktop shell
  (``SHELL_APPS``): a browser is judged by its tab's site and a terminal by the program it
  shows. The user may still add one by hand.

The task reaches the model one line long, HTML-escaped inside ``<task>`` delimiters, so it
can't close its block (AGENTS.md rule 5).
"""

import html
import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from functools import cache
from importlib.resources import files
from typing import Any, Literal

from warden.llm import Backend, LLMOutputError, Message
from warden.models import TaskProfile
from warden.redact import scrub

log = logging.getLogger(__name__)

PROMPT_VERSION = "profile-v1"  # bump it whenever prompts/profile.md changes

LIST_FIELDS = ("allowed_apps", "allowed_domains", "keywords", "forbidden")
LABELS = {
    "allowed_apps": "allowed apps",
    "allowed_domains": "allowed domains",
    "keywords": "keywords",
    "forbidden": "forbidden",
}
MAX_ITEMS = 20  # entries kept per list
MAX_NAME = 40  # characters in a program name or keyword
_MAX_READ = 200  # entries read from one list of an answer; the rest are ignored

# The JSON the model must answer with. No maxItems: not every backend's structured output
# supports it, and the harness caps the lists anyway.
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {field: {"type": "array", "items": {"type": "string"}} for field in LIST_FIELDS},
    "required": list(LIST_FIELDS),
    "additionalProperties": False,
}

type Match = Literal["on", "off"]


# --- the prompt ---------------------------------------------------------------------------------


@cache
def system_prompt() -> str:
    """The system prompt, ``prompts/profile.md``, shipped inside the package."""
    return files("warden.agent").joinpath("prompts/profile.md").read_text(encoding="utf-8")


def one_line(text: str) -> str:
    """``text`` on one line: control characters and line breaks become spaces, runs of
    whitespace one space."""
    return " ".join(_CONTROL.sub(" ", text).split())


def task_block(task: str) -> str:
    """The user's turn: the task, scrubbed of URL queries and secrets, escaped, inside
    ``<task>`` delimiters."""
    return f"<task>\n{html.escape(scrub(one_line(task)), quote=False)}\n</task>"


def messages(task: str) -> list[Message]:
    """The conversation that compiles ``task``."""
    return [Message.system(system_prompt()), Message.user(task_block(task))]


# --- compiling ----------------------------------------------------------------------------------


async def compile_profile(llm: Backend, task: str, minutes: int) -> TaskProfile:
    """Ask the model for ``task``'s profile, once (a "chat" call: it isn't time-critical).

    Raises ``LLMError`` when there is no usable answer; the caller fails open, normally to
    ``empty_profile``. The task and minutes in the profile are the caller's, never the
    model's."""
    text = one_line(task)
    answer = await llm.chat(
        messages(text), schema=SCHEMA, prompt_version=PROMPT_VERSION, kind="chat"
    )
    profile = from_answer(text, minutes, answer.data)
    log.info(
        "task profile compiled: prompt_version=%s model=%s apps=%d domains=%d keywords=%d "
        "forbidden=%d",
        PROMPT_VERSION,
        answer.model or llm.model,
        len(profile.allowed_apps),
        len(profile.allowed_domains),
        len(profile.keywords),
        len(profile.forbidden),
    )
    return profile


def empty_profile(task: str, minutes: int) -> TaskProfile:
    """A profile that settles nothing: every app goes to the agent."""
    return TaskProfile(
        task=task, minutes=minutes, allowed_apps=[], allowed_domains=[], keywords=[], forbidden=[]
    )


def from_answer(task: str, minutes: int, data: object) -> TaskProfile:
    """The profile in the model's parsed answer. Leniently read: a missing or mistyped list
    is empty and an entry that isn't text is skipped. Then the harness rules apply (see the
    module docstring). Raises ``LLMOutputError`` when ``data`` isn't a JSON object."""
    if not isinstance(data, Mapping):
        raise LLMOutputError(f"the profile answer isn't a JSON object: {type(data).__name__}")
    lists = {field: _strings(data.get(field)) for field in LIST_FIELDS}
    for field in ("allowed_apps", "forbidden"):
        lists[field] = [entry for entry in lists[field] if not _is_shell(entry)]
    return clean_profile(TaskProfile(task=task, minutes=minutes, **lists))


def profile_from_request(task: str, minutes: int, data: object) -> TaskProfile:
    """The profile sent with a ``start`` request: None, or an object holding some of the four
    lists. The user accepted it, so it is cleaned but otherwise trusted. Raises
    ``ValueError`` with the reason when it isn't one."""
    if data is None:
        return empty_profile(task, minutes)
    if not isinstance(data, Mapping):
        raise ValueError("it must be an object holding the profile's lists")
    unknown = sorted(str(key) for key in data if key not in LIST_FIELDS)
    if unknown:
        raise ValueError(
            f"unknown field(s) {', '.join(unknown)}; it holds {', '.join(LIST_FIELDS)}"
        )
    lists: dict[str, list[str]] = {}
    for field in LIST_FIELDS:
        value = data.get(field, [])
        if not isinstance(value, list) or not all(isinstance(entry, str) for entry in value):
            raise ValueError(f"{field} must be a list of strings")
        lists[field] = value
    return clean_profile(TaskProfile(task=task, minutes=minutes, **lists))


def _strings(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [entry for entry in value[:_MAX_READ] if isinstance(entry, str)]


# --- normalizing ------------------------------------------------------------------------------------

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_APP_CHARS = re.compile(r"[\w .+-]+")
_KEYWORD_BAD = re.compile(r"[<>\"`*{}\[\]|\\$;]")
_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*://")
_PORT = re.compile(r":\d*$")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_IPV4 = re.compile(r"(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)")
_NOT_ALNUM = re.compile(r"[\W_]+")


def norm_app(text: str) -> str | None:
    """A program name: lowercase, one space between words, the last part of a path. None if
    it isn't one (empty, too long, a wildcard, markup or punctuation)."""
    if _CONTROL.search(text):
        return None
    name = " ".join(text.strip().rsplit("/", 1)[-1].split()).lower()
    if not name or len(name) > MAX_NAME or not _APP_CHARS.fullmatch(name):
        return None
    return name if any(c.isalnum() for c in name) else None


def norm_domain(text: str) -> str | None:
    """A bare domain: lowercase, no scheme, user, port, path, query, ``*.``, ``www.`` or
    trailing dot, IDNs as punycode. ``localhost`` and IPv4 addresses count. None if it
    isn't one (one label, a numeric top level, bad characters)."""
    host = text.strip().lower()
    if not host or _CONTROL.search(host):
        return None
    host = _SCHEME.sub("", host)
    host = re.split(r"[/?#]", host, maxsplit=1)[0]
    host = _PORT.sub("", host.rsplit("@", 1)[-1])
    host = host.removeprefix("*.").strip(".")
    if host.startswith("www.") and host.count(".") >= 2:
        host = host[4:]
    if not host.isascii():
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            return None
    if host == "localhost" or _IPV4.fullmatch(host):
        return host
    labels = host.split(".")
    if len(host) > 253 or len(labels) < 2 or not all(_LABEL.fullmatch(lb) for lb in labels):
        return None
    return host if any(c.isalpha() for c in labels[-1]) else None


def norm_keyword(text: str) -> str | None:
    """A keyword: lowercase, one line, one space between words, no markup or wildcards.
    None if it isn't one."""
    if _CONTROL.search(text) or _KEYWORD_BAD.search(text):
        return None
    word = " ".join(text.split()).lower()
    if not word or len(word) > MAX_NAME:
        return None
    return word if any(c.isalnum() for c in word) else None


def norm_entry(text: str) -> str | None:
    """A forbidden entry: a domain if it reads as one, else a program name."""
    stripped = text.strip()
    if _looks_like_domain(stripped):
        domain = norm_domain(stripped)
        if domain is not None:
            return domain
    return norm_app(stripped)


def app_key(name: str) -> str:
    """What program names are compared by: lowercase letters and digits only, so "VS Code",
    "vs-code" and "vscode" are one program."""
    return _NOT_ALNUM.sub("", name.lower())


def _entry_key(entry: str) -> str:
    return entry if norm_domain(entry) == entry else app_key(entry)


def _looks_like_domain(text: str) -> bool:
    return "." in text and not any(c.isspace() for c in text)


# Programs a model may neither allow nor forbid, by app_key: browsers (judged by their tab's
# site), terminals (judged by the program they show), the desktop shell and Warden itself
# (its window names itself "warden-window", gui/src/main/index.ts: the window used to ask for
# a pass must never be judged off-task and frozen).
# The agent's cheap path settles each one "on" without the model. The desktop's helpers (a
# bar, its status line, a panel, a notification daemon, a compositor) are here because on X11
# without app scopes (startx, a plain i3 login) each one is sensed as an app of its own.
SHELL_APPS = frozenset(
    app_key(name)
    for name in (
        "chromium", "chrome", "google-chrome", "google-chrome-stable", "firefox", "librewolf",
        "brave", "brave-browser", "vivaldi", "opera", "epiphany", "zen", "zen-browser",
        "floorp", "qutebrowser", "microsoft-edge", "msedge",
        "foot", "footclient", "kitty", "alacritty", "ghostty", "wezterm", "konsole",
        "gnome-terminal", "kgx", "xterm", "urxvt", "terminator", "tilix",
        "warden", "warden-window", "hyprland", "sway", "waybar", "mako", "gnome-shell", "kwin", "plasmashell",
        "i3bar", "i3status", "polybar", "dunst", "picom", "xfce4-panel", "xfce4-notifyd",
        "lxpanel", "tint2",
        # lock screens and idle daemons: acting on one would lock the user out
        "hyprlock", "hypridle", "swaylock", "swayidle", "i3lock", "xss-lock", "xautolock",
        "xscreensaver", "light-locker", "xsecurelock", "slock",
    )
)  # fmt: skip


def _is_shell(entry: str) -> bool:
    name = norm_app(entry)
    return name is not None and app_key(name) in SHELL_APPS


def clean_profile(profile: TaskProfile) -> TaskProfile:
    """``profile`` with every list normalized, deduplicated and capped, and nothing both
    allowed and forbidden. Cleaning a clean profile changes nothing."""
    apps = _clean(profile.allowed_apps, norm_app, app_key)
    domains = _clean(profile.allowed_domains, norm_domain, str)
    keywords = _clean(profile.keywords, norm_keyword, str)
    allowed = {app_key(app) for app in apps} | set(domains)
    forbidden = [
        entry
        for entry in _clean(profile.forbidden, norm_entry, _entry_key, limit=None)
        if _entry_key(entry) not in allowed
    ][:MAX_ITEMS]
    return profile.model_copy(
        update={
            "allowed_apps": apps,
            "allowed_domains": domains,
            "keywords": keywords,
            "forbidden": forbidden,
        }
    )


def _clean(
    entries: Iterable[str],
    normalize: Callable[[str], str | None],
    key: Callable[[str], str],
    *,
    limit: int | None = MAX_ITEMS,
) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in entries:
        value = normalize(raw)
        if value is None or key(value) in seen:
            continue
        seen.add(key(value))
        out.append(value)
        if limit is not None and len(out) >= limit:
            break
    return out


# --- what a profile says --------------------------------------------------------------------------


def match_app(profile: TaskProfile, name: str) -> Match | None:
    """ "on" if the profile allows a program called ``name``, "off" if it forbids it, None if
    it says nothing about it. Names compare by ``app_key``."""
    key = app_key(name)
    if not key:
        return None
    if any(app_key(app) == key for app in profile.allowed_apps):
        return "on"
    if any(app_key(entry) == key for entry in profile.forbidden):
        return "off"
    return None


def match_domain(profile: TaskProfile, domain: str) -> Match | None:
    """ "on" if the profile allows ``domain`` (an entry is the domain or a parent of it), "off"
    if it forbids it, None if it says nothing. The most specific entry wins; a tie is "on"."""
    host = norm_domain(domain)
    if host is None:
        return None
    on = _specificity(host, profile.allowed_domains)
    off = _specificity(host, (entry for entry in profile.forbidden if "." in entry))
    if on is None and off is None:
        return None
    if off is None or (on is not None and on >= off):
        return "on"
    return "off"


def match_entry(profile: TaskProfile, entry: str) -> Match | None:
    """``match_domain`` if ``entry`` reads as a domain, else ``match_app``."""
    stripped = entry.strip()
    if _looks_like_domain(stripped) and norm_domain(stripped) is not None:
        return match_domain(profile, stripped)
    return match_app(profile, stripped)


def _specificity(host: str, entries: Iterable[str]) -> int | None:
    """The label count of the most specific entry covering ``host``; None if none does."""
    best: int | None = None
    for entry in entries:
        if host == entry or host.endswith("." + entry):
            labels = entry.count(".") + 1
            best = labels if best is None else max(best, labels)
    return best


# --- showing and editing ------------------------------------------------------------------------

QUESTION = "Start with this profile? [Y/e/n] "
EDIT_HELP = (
    "Edit each list. Enter keeps it; a comma-separated list replaces it; "
    "+item and -item add and remove; a lone - empties it."
)
NORMALIZERS: dict[str, Callable[[str], str | None]] = {
    "allowed_apps": norm_app,
    "allowed_domains": norm_domain,
    "keywords": norm_keyword,
    "forbidden": norm_entry,
}
_NOT_VALID = {
    "allowed_apps": "not a program name",
    "allowed_domains": "not a domain",
    "keywords": "not a keyword (one line, no markup)",
    "forbidden": "not a program name or a domain",
}


def format_profile(profile: TaskProfile) -> str:
    """The profile as ``warden start`` shows it."""
    width = max(len(label) for label in LABELS.values()) + 2
    lines = [f'Task profile for "{profile.task}" ({profile.minutes} min):']
    for field, label in LABELS.items():
        entries = getattr(profile, field)
        lines.append(f"  {label + ':':<{width}}{', '.join(entries) or '(none)'}")
    return "\n".join(lines)


def apply_edit(
    entries: Sequence[str], line: str, normalize: Callable[[str], str | None]
) -> tuple[list[str], list[str]]:
    """One list after the user's edit ``line``, and the items it ignored as invalid.

    An empty line keeps the list and a lone ``-`` empties it. Comma-separated items replace
    it, unless one of them starts with ``+`` or ``-``: then ``-item`` removes, and ``+item``
    and bare items add."""
    text = line.strip()
    if not text:
        return list(entries), []
    if text == "-":
        return [], []
    parts = [part.strip() for part in text.split(",") if part.strip()]
    delta = any(part[0] in "+-" for part in parts)
    result = list(entries) if delta else []
    ignored: list[str] = []
    for part in parts:
        sign, raw = (part[0], part[1:].strip()) if part[0] in "+-" else ("+", part)
        if not raw:
            continue
        value = normalize(raw)
        if value is None:
            ignored.append(raw)
        elif sign == "-":
            result = [entry for entry in result if entry != value]
        elif value not in result:
            result.append(value)
    return result, ignored


def review_profile(
    profile: TaskProfile, *, ask: Callable[[str], str], say: Callable[[str], None]
) -> TaskProfile | None:
    """Ask the user to accept, edit or decline ``profile`` (already shown to them). Returns
    the profile to start with, or None when they decline or end the input (Ctrl-D)."""
    while True:
        try:
            reply = ask(QUESTION).strip().lower()
        except EOFError:
            return None
        if reply in ("", "y", "yes"):
            return profile
        if reply in ("n", "no", "q", "quit"):
            return None
        if reply in ("e", "edit"):
            edited = _edit(profile, ask=ask, say=say)
            if edited is None:
                return None
            profile = edited
            say(format_profile(profile))
            continue
        say("Answer y, e or n.")


def _edit(
    profile: TaskProfile, *, ask: Callable[[str], str], say: Callable[[str], None]
) -> TaskProfile | None:
    say(EDIT_HELP)
    for field, label in LABELS.items():
        entries: list[str] = getattr(profile, field)
        try:
            line = ask(f"  {label} [{', '.join(entries) or 'none'}]: ")
        except EOFError:
            return None
        edited, ignored = apply_edit(entries, line, NORMALIZERS[field])
        for item in ignored:
            say(f'    ignored "{one_line(item)}": {_NOT_VALID[field]}')
        profile = profile.model_copy(update={field: edited})
    return clean_profile(profile)
