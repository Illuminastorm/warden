"""Redaction (Chunk 4): what may reach a model of a title, name, URL or path."""

import pytest

from warden.models import BrowserTab
from warden.redact import MAX_TEXT, REDACTED, redact, redact_path, redact_tab, scrub, strip_url

# --- strip_url ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.com/a/b?q=1#frag", "https://example.com/a/b"),
        ("https://user:pw@example.com:8443/x?token=abc", "https://example.com:8443/x"),
        ("http://example.com", "http://example.com"),
        ("https://example.com/#only-fragment", "https://example.com/"),
        ("not a url", "not a url"),
    ],
)
def test_strip_url_drops_credentials_query_and_fragment(url, expected):
    assert strip_url(url) == expected


# --- redact: what goes ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "gone"),
    [
        ("Reading https://example.com/doc?session=s3cr3t#p2 now", "session=s3cr3t"),
        ("Inbox (3) - jane.doe@example.com - Mail", "jane.doe@example.com"),
        ("token=abcd1234efgh in title", "abcd1234efgh"),
        ("API_KEY: 9f8e7d6c5b4a in title", "9f8e7d6c5b4a"),
        ("password=hunter2 oops", "hunter2"),
        ("curl -H Bearer eyJhbGciOiJIUzI1NiJ9abcdefgh", "eyJhbGciOiJIUzI1NiJ9abcdefgh"),
        ("jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.sig-part_1", "eyJhbGciOiJIUzI1NiJ9"),
        ("gh ghp_16C7e42F292c6912E7710c838347Ae178B4a", "ghp_16C7e42F292c6912E7710c838347Ae178B4a"),
        ("key sk-ant-api03-AbCdEfGhIjKlMnOpQrSt", "sk-ant-api03-AbCdEfGhIjKlMnOpQrSt"),
        ("aws AKIAIOSFODNN7EXAMPLE here", "AKIAIOSFODNN7EXAMPLE"),
        ("slack xoxb-123456789012-abcdefABCDEF", "xoxb-123456789012-abcdefABCDEF"),
        (
            "commit 9fceb02d0ae598e95dc970b74767f19372d61af8 view",
            "9fceb02d0ae598e95dc970b74767f19372d61af8",
        ),
        ("id 123e4567-e89b-12d3-a456-426614174000 x", "123e4567-e89b-12d3-a456-426614174000"),
        (
            "opaque Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MEFCQ0RFRg== end",
            "Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MEFCQ0RFRg",
        ),
    ],
)
def test_redact_drops_secrets_emails_and_url_tails(text, gone):
    out = redact(text)
    assert out is not None
    assert gone not in out


def test_redact_marks_what_it_removed():
    assert redact("mail me at a@b.org") == f"mail me at {REDACTED}"
    assert redact("token=abcd1234efgh") == f"token={REDACTED}"


# --- redact: what stays ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Physics worksheet 3 - LibreOffice Writer",
        "my_very_long_file_name_version_2_final.docx - Okular",
        "Password Manager - Bitwarden",
        "Bearer of bad news - YouTube",
        "Chapter 12: Thermodynamics (page 4 of 30)",
        "~/Projects/warden: nvim apptable.py",
        "Geometry Dash",
        "Answer key: chapter 3",
        "Session: Introduction to Optics",
        "https://example.com/docs/page",
    ],
)
def test_redact_keeps_ordinary_titles(text):
    assert redact(text) == text


def test_redact_caps_length_with_an_ellipsis():
    assert redact("x" * MAX_TEXT) == "x" * MAX_TEXT
    long = redact("word " * 40)
    assert long is not None
    assert len(long) == MAX_TEXT
    assert long.endswith("…")
    assert redact("abcdef", limit=4) == "abc…"


def test_redact_flattens_control_characters_and_whitespace():
    assert redact("line one\nline two\t\x1b[31mred\x00") == "line one line two [31mred"
    assert redact("  padded  ") == "padded"


def test_redact_passes_none_through():
    assert redact(None) is None


def test_redact_caps_after_redacting():
    # The secret is cut out before the cap, so the cap can't leave half a secret behind.
    text = "a" * 70 + " ghp_16C7e42F292c6912E7710c838347Ae178B4a"
    out = redact(text)
    assert out is not None
    assert "ghp_" not in out
    assert len(out) <= MAX_TEXT


# --- paths and tabs -------------------------------------------------------------------------


def test_redact_path_strips_query_and_secret_segments():
    assert redact_path("/watch?v=abc#t=10") == "/watch"
    assert redact_path("/reset/9fceb02d0ae598e95dc970b74767f19372d61af8/confirm") == (
        f"/reset/{REDACTED}/confirm"
    )
    assert redact_path("/u/jane@example.com/inbox") == f"/u/{REDACTED}/inbox"
    assert redact_path("/docs/python/3/library") == "/docs/python/3/library"
    assert redact_path("") == ""


def test_redact_tab_redacts_title_and_path_only():
    tab = BrowserTab(
        ts=1.0,
        domain="mail.example.com",
        path="/mail/u/0?compose=new",
        title="Inbox - jane@example.com - " + "x" * 100,
        tab_id=7,
        focused=True,
    )
    out = redact_tab(tab)
    assert out.domain == "mail.example.com"
    assert out.path == "/mail/u/0"
    assert "jane@example.com" not in out.title
    assert len(out.title) <= MAX_TEXT
    assert (out.ts, out.tab_id, out.focused) == (1.0, 7, True)
    assert tab.path == "/mail/u/0?compose=new"  # the input is untouched


@pytest.mark.parametrize(
    "title",
    [
        "Gmail - api_key=sk-abcdefghijklmnop1234",
        "token=abc123, then password: hunter2",
        "session_id=42;cookie=x",
    ],
)
def test_redacted_text_is_clean_inside_a_prompt(title):
    # Found by evals/adversarial.jsonl (privacy-key-in-tab-title): the privacy gate checks
    # a prompt with scrub(), and a redacted "key=[redacted]" inside JSON must pass it, or
    # one such title fails the whole wake.
    import json

    from warden.redact import scrub

    once = redact(title)
    assert scrub(once) == once
    prompt = json.dumps({"title": once})
    assert scrub(prompt) == prompt


def test_prompt_id_aliases_only_ids_the_gate_would_refuse() -> None:
    from warden.redact import alias_map, prompt_id

    uuid = "tmux-spawn-68da2529-c438-439d-941a-9d224bde452e.scope"
    assert prompt_id(uuid) == prompt_id(uuid)  # stable from wake to wake
    assert prompt_id(uuid).startswith("tmux-spawn-") and prompt_id(uuid).endswith(".scope")
    assert scrub(prompt_id(uuid)) == prompt_id(uuid)
    other = "tmux-spawn-ac690421-3d93-4476-b763-07971780a933.scope"
    assert prompt_id(other) != prompt_id(uuid)
    for clean in ("steam", "app-firefox.scope", r"app-Hyprland-gtk\x2dlaunch-a2d6895d.scope"):
        assert prompt_id(clean) == clean
    assert alias_map([uuid, "steam"]) == {uuid: prompt_id(uuid)}
