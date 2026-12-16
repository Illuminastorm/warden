"""The dev suite's lock: who may use the daemon's ``dev_*`` commands, and when.

The dev suite is for trying Warden out: starting *test sessions*, switching dry run on or
off for them, forcing passes, verdicts and rungs, and running them on the replay model or
none. The window opens it with Ctrl+Shift+D and a password, but the window decides
nothing: the daemon checks the password (here) and refuses every ``dev_*`` command while a
*lesson* (any session that isn't a test session) is running. Starting a lesson also
revokes every unlock, and none of the dev settings apply to a lesson: it runs on the
config's ``dry_run`` and model.

The password is checked against an scrypt hash: ``[dev] password_hash`` in the config, or
the built-in one. After ``MAX_FAILURES`` in a row the
lock refuses every try for ``LOCKOUT_S``. An unlock gives a random token, good until
``TOKEN_IDLE_S`` pass without it being used.

This is a lock against a student wandering in, not a vault: anyone who can read the source
or the config can find the hash, and anyone who can edit the config can set ``[dev]
enabled = false`` or their own password.
"""

import hashlib
import hmac
import secrets
from collections.abc import Callable
from typing import Final

# scrypt$<salt hex>$<key hex>, N=2**14, r=8, p=1, 32 bytes.
BUILT_IN_HASH: Final = (
    "scrypt$57617264656e2d6465762d7375697465$"
    "8145f45c9f37c409ba021a00d2926ed64681b50ae90569f93f1617f212457a2b"
)
MAX_FAILURES: Final = 5
LOCKOUT_S: Final = 60.0
TOKEN_IDLE_S: Final = 30 * 60.0
MAX_TOKENS: Final = 4
MAX_PASSWORD: Final = 200


class DevError(Exception):
    """A dev command is refused; the message says why."""


def hash_password(password: str, salt: bytes | None = None) -> str:
    """The ``scrypt$salt$key`` string for ``password``, for ``[dev] password_hash``."""
    salt = secrets.token_bytes(16) if salt is None else salt
    key = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${key.hex()}"


def password_matches(password: str, stored: str) -> bool:
    try:
        scheme, salt_hex, key_hex = stored.split("$")
        salt, key = bytes.fromhex(salt_hex), bytes.fromhex(key_hex)
    except ValueError:
        return False
    if scheme != "scrypt":
        return False
    got = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=len(key))
    return hmac.compare_digest(got, key)


class DevLock:
    """Unlocks with the password, hands out tokens and checks them. Pure but for the
    clock, which is passed in."""

    def __init__(self, password_hash: str, clock: Callable[[], float]) -> None:
        self._hash = password_hash or BUILT_IN_HASH
        self._clock = clock
        self._tokens: dict[str, float] = {}  # token -> last used
        self._failures = 0
        self._locked_until = 0.0

    def unlock(self, password: object) -> str:
        """A new token for the right password; raises ``DevError`` otherwise."""
        now = self._clock()
        if now < self._locked_until:
            raise DevError(f"too many wrong tries; wait {int(self._locked_until - now) + 1} s")
        if not isinstance(password, str) or len(password) > MAX_PASSWORD:
            raise DevError("wrong password")
        if not password_matches(password, self._hash):
            self._failures += 1
            if self._failures >= MAX_FAILURES:
                self._failures = 0
                self._locked_until = now + LOCKOUT_S
            raise DevError("wrong password")
        self._failures = 0
        token = secrets.token_urlsafe(24)
        self._tokens[token] = now
        while len(self._tokens) > MAX_TOKENS:  # the oldest go first
            del self._tokens[next(iter(self._tokens))]
        return token

    def check(self, token: object) -> None:
        """Raises ``DevError`` unless ``token`` is a live one; marks it used."""
        now = self._clock()
        if not isinstance(token, str):
            raise DevError("the dev suite is locked")
        last = self._tokens.get(token)
        if last is None or now - last > TOKEN_IDLE_S:
            self._tokens.pop(token, None)
            raise DevError("the dev suite is locked")
        self._tokens[token] = now

    def lock(self, token: object = None) -> None:
        """Revoke ``token``, or every token when None."""
        if token is None:
            self._tokens.clear()
        elif isinstance(token, str):
            self._tokens.pop(token, None)
