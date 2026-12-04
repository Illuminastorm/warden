"""The extension's JavaScript tests (tests/js/), run with Node's built-in test runner.

They load extension/background.js with stand-in chrome.* and WebSocket objects: no browser,
no network. Skipped where Node isn't installed.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

JS_TESTS = Path(__file__).parent / "js"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_extension_background_js() -> None:
    tests = sorted(str(p) for p in JS_TESTS.glob("*.test.mjs"))
    assert tests, "no JavaScript tests found"
    run = subprocess.run(
        ["node", "--test", *tests], capture_output=True, text=True, timeout=60, check=False
    )
    assert run.returncode == 0, run.stdout + run.stderr
