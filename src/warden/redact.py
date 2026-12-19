"""Strip private detail from text before it can reach a model (Chunk 4).

Everything that comes from the desktop (window titles, app names, tab titles, URL paths) is
untrusted and may be private. Before any of it goes into a prompt, a trace or a snapshot:

- ``strip_url(url)``: a URL without credentials, query string or fragment.
- ``redact(text)``: one line of text with control characters flattened to spaces, every URL
  in it stripped as above, anything that looks like an e-mail address, a secret (key=value
  with a secret-sounding key, a bearer token, a JWT, a known API-key format, a UUID, a long
  hex string or a long opaque run of letters and digits) replaced by ``[redacted]``, and the
  result capped at 80 characters (``MAX_TEXT``) with an ellipsis.
- ``redact_path(path)``: a URL path without query or fragment, with each secret-looking
  segment replaced whole.
- ``redact_tab(tab)``: a ``BrowserTab`` with its title and path redacted.

The patterns lean towards keeping ordinary titles: a file name, a chapter heading or a
sentence stays as it is. An opaque run counts as a secret only when it is long and mixes
letters and digits the way generated keys do (several switches between the two), so
``version_2_final.docx`` and ``Thermodynamics2024`` survive while ``16C7e42F292c69…`` does
not. Redaction is about privacy only: escaping text so it can't pose as instructions is the
prompt builder's job (``warden.apptable.to_prompt``).
"""

import hashlib
import re
from collections.abc import Iterable
from urllib.parse import urlsplit, urlunsplit

from warden.models import BrowserTab

MAX_TEXT = 80  # titles and names, in characters
MAX_PATH = 120
REDACTED = "[redacted]"

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SPACES = re.compile(r"\s+")
_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s<>\"']+", re.IGNORECASE)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}", re.IGNORECASE)
# The key and its separator stay, so "token=…" still says what was there. A value already
# replaced is left alone: scrubbing redacted text again changes nothing, even inside JSON,
# where the value would otherwise run on into the closing quote (and the privacy gate in
# warden.llm.base, which compares a prompt with its scrubbed self, would refuse it).
_KEY_VALUE = re.compile(
    r"(?i)\b((?:access[_-]?|auth[_-]?|refresh[_-]?)?token|(?:api|access|secret|private)[_-]?key"
    r"|secret|passw(?:or)?d|pwd|session[_-]?id|sid|cookie)(\s*[:=]\s*)(?!\[redacted\])[^\s&;,]+"
)
_BEARER = re.compile(r"(?i)\b(bearer\s+)[\w.~+/-]{16,}=*")
_JWT = re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*")
_KNOWN_KEYS = re.compile(
    r"\b(?:sk-[\w-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}"
    r"|xox[abprs]-[\w-]{10,}|glpat-[\w-]{20,}|AKIA[0-9A-Z]{16})\b"
)
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_HEX = re.compile(r"\b[0-9a-f]{32,}\b", re.IGNORECASE)
_OPAQUE = re.compile(r"[A-Za-z0-9+]{20,}=*")
_SWITCH = re.compile(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])")
_MIN_SWITCHES = 4  # letter↔digit switches that make a run look generated


def strip_url(url: str) -> str:
    """``url`` without user:password, query string or fragment. Text that doesn't parse as
    a URL with a scheme and host comes back unchanged."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return url
    if not parts.scheme or not host:
        return url
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc += f":{port}"
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def redact(text: str | None, limit: int = MAX_TEXT) -> str | None:
    """``text`` as one line, with URLs stripped and secrets replaced, capped at ``limit``
    characters; see the module docstring. None stays None."""
    if text is None:
        return None
    flat = _SPACES.sub(" ", _CONTROL.sub(" ", text)).strip()
    return _cap(_scrub(flat), limit)


def scrub(text: str) -> str:
    """``text`` with URLs stripped and secrets replaced, as ``redact`` does, but with its
    line breaks and length kept: for whole prompts, and for checking that one is clean
    (``scrub(text) == text``)."""
    return _scrub(text)


def redact_path(path: str, limit: int = MAX_PATH) -> str:
    """A URL path without query string or fragment, each secret-looking segment replaced
    by ``[redacted]``, capped at ``limit`` characters."""
    path = _CONTROL.sub("", re.split(r"[?#]", path, maxsplit=1)[0])
    segments = [seg if _scrub(seg) == seg else REDACTED for seg in path.split("/")]
    return _cap("/".join(segments), limit)


def prompt_id(app_id: str) -> str:
    """``app_id`` as a model sees it. Scope names can hold a random UUID
    (``tmux-spawn-<uuid>.scope``) that ``scrub`` takes for a secret, which would make the
    privacy gate refuse every prompt that lists the app. Such an id gets a short, stable
    alias instead; the agent maps the alias back (``alias_map``). Clean ids are unchanged."""
    if _scrub(app_id) == app_id:
        return app_id
    short = lambda m: hashlib.sha256(m[0].encode()).hexdigest()[:8]  # noqa: E731
    alias = _HEX.sub(short, _UUID.sub(short, app_id))
    if _scrub(alias) == alias:
        return alias
    return "app-" + hashlib.sha256(app_id.encode()).hexdigest()[:8]


def alias_map(app_ids: Iterable[str]) -> dict[str, str]:
    """Each id that needs an alias, mapped to it (``prompt_id``)."""
    return {a: alias for a in app_ids if (alias := prompt_id(a)) != a}


def redact_tab(tab: BrowserTab) -> BrowserTab:
    """``tab`` with its title and path redacted; the domain is kept (it is what verdicts on
    web pages are about)."""
    return tab.model_copy(update={"title": redact(tab.title) or "", "path": redact_path(tab.path)})


def _scrub(text: str) -> str:
    text = _URL.sub(lambda m: strip_url(m[0]), text)
    text = _EMAIL.sub(REDACTED, text)
    text = _KEY_VALUE.sub(lambda m: f"{m[1]}{m[2]}{REDACTED}", text)
    text = _BEARER.sub(lambda m: f"{m[1]}{REDACTED}", text)
    for pattern in (_JWT, _KNOWN_KEYS, _UUID, _HEX):
        text = pattern.sub(REDACTED, text)
    return _OPAQUE.sub(_opaque, text)


def _opaque(match: re.Match[str]) -> str:
    run = match[0]
    return REDACTED if len(_SWITCH.findall(run)) >= _MIN_SWITCHES else run


def _cap(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"
