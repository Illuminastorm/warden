"""Task profile eval (Chunk 12), on its own: ``uv run python evals/profiles.py [--help]``.

The code lives in ``warden.evals.profiles``; ``uv run warden-eval`` runs it with the rest of
the evals.
"""

import sys

from warden.evals.profiles import (
    CASES,
    CASSETTES,
    Case,
    Result,
    check,
    evaluate,
    load_cases,
    main,
    task_block,
)

__all__ = [
    "CASES",
    "CASSETTES",
    "Case",
    "Result",
    "check",
    "evaluate",
    "load_cases",
    "main",
    "task_block",
]

if __name__ == "__main__":
    sys.exit(main())
