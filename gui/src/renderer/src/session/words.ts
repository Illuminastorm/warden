/**
 * The session screens' wording, kept to the CLI's own (`src/warden/cli.py`,
 * `src/warden/status.py`): `warden status`, `warden end` and `warden override`.
 */
import type { Applied, BlockedApp, ModelHealth, Result, Status } from "../../../shared/api";
import { clock } from "../format";

export const NOT_RUNNING = "Warden isn't running.";

const CONTROL = /[\u0000-\u001f\u007f-\u009f\u2028\u2029]/g;

/** One line: no control characters, no runs of spaces. */
export function oneLine(text: string): string {
  return text.replace(CONTROL, " ").split(/\s+/).filter(Boolean).join(" ");
}

/** `text` ending in a full stop (or the stop it has). */
export function withStop(text: string): string {
  return /[.!?…]$/.test(text) ? text : `${text}.`;
}

/** `text` as one sentence: one line, a capital first, a full stop last. */
export function sentence(text: string): string {
  const line = oneLine(text);
  if (line === "") return "The call failed.";
  return withStop(line.charAt(0).toUpperCase() + line.slice(1));
}

/** A failed call, in one line: "Warden isn't running." when no daemon answered. */
export function errorText(result: Extract<Result<unknown>, { ok: false }>): string {
  return result.notRunning ? NOT_RUNNING : sentence(result.error);
}

/** Time left in whole minutes, rounded up as a countdown is: "45 min", "1h30". */
export function minutesText(seconds: number): string {
  const minutes = Math.max(0, Math.ceil(seconds / 60));
  if (minutes < 60) return `${minutes} min`;
  return `${Math.floor(minutes / 60)}h${String(minutes % 60).padStart(2, "0")}`;
}

/** "40 s", "3 min": how long Warden has sensed nothing. */
export function ago(seconds: number): string {
  return seconds < 120 ? `${Math.round(seconds)} s` : `${Math.round(seconds / 60)} min`;
}

export function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

// --- the header lines -------------------------------------------------------------------

export function dryRunLine(dryRun: boolean): string {
  return dryRun ? "Dry run: nothing is acted on." : "Live: Warden acts.";
}

const BACKENDS: Record<string, string> = {
  "claude-code": "Claude Code",
  ollama: "Ollama",
  cloud: "the Anthropic API",
  google: "the Gemini API",
  replay: "the replay backend",
};

/** A backend's name as the user knows it (`warden.llm.health.label`). */
export function backendLabel(backend: string): string {
  return BACKENDS[backend] ?? backend;
}

/** The model's state, worded as `warden status` words it. */
export function modelLine(model: ModelHealth): string {
  const since = model.since === null ? "" : ` since ${clock(model.since)}`;
  const why = model.reason ? ` (${oneLine(model.reason)})` : "";
  const who = model.backend ? ` (${backendLabel(model.backend)})` : "";
  switch (model.state) {
    case "unavailable":
      return `Model: not answering${since}${why}. Warden takes no action on apps it can't judge.`;
    case "fallback":
      return `Model: the fallback (${model.fallback || "unnamed"}) is answering${since}${why}.`;
    case "ok":
      return `Model: answering${who}.`;
    case "unknown":
      return `Model: not asked yet${who}.`;
    default:
      return `Model: ${String(model.state)}.`;
  }
}

export function focusLine(adapter: string | null): string {
  return `Focus: ${adapter || "none"}`;
}

export function browserLine(browser: Status["browser"]): string {
  if (!browser.listening) return "Browser extension: server not running (see warden doctor)";
  return browser.connected ? "Browser extension: connected" : "Browser extension: not connected";
}

const STALL_TICKS = 5;
const STALL_MIN_S = 15;

/**
 * How long a running session has gone without being sensed, once that is past the
 * heartbeat's limit (`status.stalled_for`); null while Warden is watching.
 */
export function stalledFor(status: Status): number | null {
  const session = status.session;
  if (session === null) return null;
  if (session.paused_until != null) return null; // on a break nothing is sensed, on purpose
  const last = session.sensed_at ?? session.watching_since;
  if (last === null) return null;
  const quiet = status.now - last;
  return quiet > Math.max(STALL_MIN_S, STALL_TICKS * status.tick_s) ? quiet : null;
}

export function stalledLine(quiet: number): string {
  return `Not watching: nothing sensed for ${ago(quiet)} (see journalctl --user -u warden).`;
}

export function overridesLine(left: number, max: number): string {
  return `${left} of ${max} overrides left`;
}

// --- ending and overrides ---------------------------------------------------------------

/** What `warden end` says once the session has ended. */
export function endedLine(task: string | null, remainingS: number | null): string {
  if (task === null) return "The session ended.";
  const early = remainingS ? ` (${minutesText(remainingS)} early)` : "";
  return `Ended "${task}"${early}.`;
}

/** Why an app is blocked: "off-task, 1 strike", "frozen". */
export function blockedText(b: Pick<BlockedApp, "status" | "strikes">): string {
  return b.strikes ? `${b.status}, ${plural(b.strikes, "strike")}` : b.status;
}

/** A granted pass, as `warden override` says it (`_pass_line`). */
export function passLine(name: string, applied: Applied): string {
  const granted = applied.pass;
  if (granted === undefined) return `Pass: ${name}.`;
  const left = applied.overrides_left;
  const tail = left === undefined ? "" : ` ${plural(left, "override")} left.`;
  return `Pass: ${name} for ${granted.minutes} min, until ${clock(granted.until)}.${tail}`;
}
