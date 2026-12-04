"""The window's TypeScript tests (gui/), run with Vitest under Node and jsdom.

No display, no Electron, no network and no model: the bridge is tested against a fake
control socket and fake `warden` commands, the screens against a fake `window.warden`.
Skipped where Node or gui/node_modules (`npm ci` in gui/) isn't there.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

GUI = Path(__file__).parent.parent / "gui"
VITEST = GUI / "node_modules" / ".bin" / "vitest"


@pytest.mark.skipif(
    shutil.which("node") is None or not VITEST.exists(), reason="needs node and `npm ci` in gui/"
)
def test_gui_vitest() -> None:
    run = subprocess.run(
        [str(VITEST), "run"], cwd=GUI, capture_output=True, text=True, timeout=300, check=False
    )
    assert run.returncode == 0, run.stdout[-4000:] + run.stderr[-4000:]
