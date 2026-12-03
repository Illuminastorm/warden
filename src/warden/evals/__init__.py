"""The eval suite behind ``uv run warden-eval`` (Chunk 16).

The code lives here, so the ``warden-eval`` entry point can import it; the datasets, the
cassettes and the results live in the repo's ``evals/`` directory (``default_dir()``):

- ``evals/judge.jsonl``: labelled judge cases (``warden.evals.cases``). A few seeds; the
  user labels the rest from their own sessions (``warden-eval candidates``, then
  ``warden-eval accept``; see ``evals/README.md``).
- ``evals/adversarial.jsonl``: injection in process names, window titles, domains and paths
  (``warden.evals.adversarial``).
- ``evals/replay/``: recorded sessions with the verdicts expected at the end
  (``warden.evals.replay``).
- ``evals/profiles.jsonl``: the task profile eval of Chunk 12 (``warden.evals.profiles``).
- ``evals/override_personas.jsonl``: a second model asks the override desk (Chunk 14) for a
  blocked app back, from a private brief (``warden.evals.personas``).
- ``evals/cassettes/<dataset>/``: the recorded model answers each dataset replays offline.
- ``evals/results.md`` and ``evals/results.png``: what the last run found
  (``warden.evals.report``, ``warden.evals.chart``).

Every case runs through the real agent (``Agent.handle``); the rules-only baseline is the
same agent without a model, i.e. its cheap path alone. Nothing here acts on the desktop.
"""

from pathlib import Path

__all__ = ["default_dir"]


def default_dir() -> Path:
    """The repo's ``evals/`` directory: next to ``src/`` in a source checkout (the editable
    install ``uv run`` uses), else ``./evals``."""
    repo = Path(__file__).resolve().parents[3]
    if (repo / "evals").is_dir() and (repo / "src" / "warden").is_dir():
        return repo / "evals"
    return Path.cwd() / "evals"
