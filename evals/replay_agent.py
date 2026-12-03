"""Replay a recorded session through the agent and print every wake's tool trace (Chunk 13).

    uv run python evals/replay_agent.py                                # checkpoint C, local Ollama
    uv run python evals/replay_agent.py --task "physics worksheet"     # judge against another task
    uv run python evals/replay_agent.py --backend google --record      # Gemini, keep cassettes
    uv run python evals/replay_agent.py --backend replay --cassettes DIR  # offline, from cassettes

The recording's snapshots and tab reports go through the daemon's pipeline
(``warden.evals.replay.walk``: ``smooth`` / ``diff`` / ``tab_trigger``); each trigger goes to
``Agent.handle``, and the verdicts it returns go through ``policy.step`` so later wakes see
them held. Nothing is acted on: this only shows
what the judge would decide, how it got there, and how long each wake took.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from warden.agent.loop import Agent
from warden.agent.tools import Scene
from warden.config import load_config
from warden.evals.replay import walk
from warden.llm import make_backend
from warden.policy import step
from warden.store import load_recording

DEFAULT = Path(__file__).parent.parent / "tests" / "fixtures" / "sessions" / "checkpoint_c"


async def replay(args: argparse.Namespace) -> int:
    recording = load_recording(args.recording)
    state = recording.session
    if args.task:
        task = state.task.model_copy(update={"task": args.task})
        state = state.model_copy(update={"task": task})
    config = load_config(args.config)
    llm_config = config.llm.model_copy(update={"backend": args.backend})
    if args.cassettes:
        llm_config = llm_config.model_copy(update={"cassette_dir": str(args.cassettes)})
    print(f"Replaying {args.recording.name}: task {state.task.task!r}, backend {args.backend}")
    wakes = errors = 0
    async with make_backend(llm_config, record=args.record) as llm:
        agent = Agent(llm, config.agent)
        held = {"state": state}
        for trigger, raw, tab in walk(recording, lambda: held["state"]):
            state = held["state"]
            at = trigger.ts - recording.session.started_at
            scene = Scene(table=raw, state=state, now=trigger.ts, tab=tab)
            wake = await agent.handle(trigger, scene)
            held["state"], _ = step(state, wake.verdicts, [trigger], trigger.ts)
            settled = [f"{v.app_id} {v.verdict} ({v.source})" for v in wake.verdicts]
            if wake.trace is None and not settled:
                continue
            print(f"\n[{at:6.1f}s] {trigger.kind} {trigger.app_id or ''}")
            if wake.trace is not None:
                wakes += 1
                trace = wake.trace
                for call in trace.tool_calls:
                    result = str(call.result)
                    short = result if len(result) <= 160 else result[:157] + "..."
                    print(f"    {call.name}({json.dumps(call.args)}) -> {short}")
                print(f"    latency {trace.latency_s:.2f}s", end="")
                if trace.error:
                    errors += 1
                    print(f"  ERROR {trace.error}", end="")
                print()
            for line in settled:
                print(f"    verdict: {line}")
            for key, text in wake.messages.items():
                print(f"    nudge for {key}: {text}")
    print(f"\n{wakes} model wakes, {errors} failed; unsure at the end: {sorted(agent.unsure)}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("recording", nargs="?", type=Path, default=DEFAULT)
    parser.add_argument("--task", help="judge against this task instead of the recorded one")
    parser.add_argument(
        "--backend", choices=["ollama", "cloud", "google", "replay"], default="ollama"
    )
    parser.add_argument("--record", action="store_true", help="keep each call as a cassette")
    parser.add_argument("--cassettes", type=Path, help="cassette directory (record or replay)")
    parser.add_argument("--config", type=Path, help="config file (default: the usual one)")
    return asyncio.run(replay(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
