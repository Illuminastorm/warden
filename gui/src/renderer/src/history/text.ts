/**
 * The words of `warden summary` and `warden explain` (src/warden/summary.py, explain.py),
 * for the Summary and Explain tabs. Every string from the log goes through `clean`, as in
 * the CLI: it is rendered as React text anyway, but a bidi override or a line break in a
 * window title must not rearrange what the user reads.
 */
import type {
  ActionCount,
  ActionEntry,
  CandidateApp,
  Entry,
  FocusInfo,
  Ladder,
  OverrideEntry,
  OverrideItem,
  Overrides,
  SessionEntry,
  SessionInfo,
  SessionSummary,
  TimeSplit,
  ToolCall,
  TriggerEntry,
  WakeInfo,
  Wakes,
} from "../../../shared/api";
import { clock, clockSeconds } from "../format";

export const NAME_CHARS = 40; // an app's or site's name
export const TEXT_CHARS = 160; // a task, reason, message, title or error
export const ARG_CHARS = 60; // one tool-call argument
export const RESULT_CHARS = 100; // a tool call's result
const EARLY_S = 1; // ended more than this before its planned end: ended early
const UNSAFE = /[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/gu; // control, format (bidi), breaks

/** One line of at most `limit` characters, with no control or format characters. */
export function clean(text: unknown, limit = NAME_CHARS): string {
  const line = String(text).replace(UNSAFE, " ").split(/\s+/u).filter(Boolean).join(" ");
  const chars = Array.from(line);
  if (chars.length <= limit) return line;
  return `${chars
    .slice(0, Math.max(0, limit - 1))
    .join("")
    .trimEnd()}…`;
}

export function quoted(text: unknown, limit = TEXT_CHARS): string {
  return `"${clean(text, limit)}"`;
}

/** A session's id as shown: its first 8 characters. */
export function shortId(sessionId: string): string {
  return clean(sessionId.slice(0, 8), 8);
}

/**
 * A length of time rounded as `warden summary` rounds it (`span_text`), so the two agree:
 * "45 s", "12 min", "1 h 05 min". (`format.duration` floors, for time left.)
 */
export function span(seconds: number): string {
  const s = Math.max(0, seconds);
  if (s < 0.5) return "0 min";
  if (s < 59.5) return `${Math.floor(s + 0.5)} s`;
  const minutes = Math.floor(s / 60 + 0.5);
  if (minutes < 60) return `${minutes} min`;
  return `${Math.floor(minutes / 60)} h ${String(minutes % 60).padStart(2, "0")} min`;
}

export function minutesNumber(minutes: number): string {
  return String(Number(minutes.toPrecision(6)));
}

function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

// --- days ---------------------------------------------------------------------------------

const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function dayOf(d: Date): string {
  return `${DAYS[d.getDay()] ?? ""} ${d.getDate()} ${MONTHS[d.getMonth()] ?? ""} ${d.getFullYear()}`;
}

/** The local day of a time: "Thu 3 Dec 2026". */
export function dayText(ts: number): string {
  return dayOf(new Date(ts * 1000));
}

/** A YYYY-MM-DD date as "Thu 3 Dec 2026". */
export function dateText(iso: string): string {
  const [y, m, d] = iso.split("-").map(Number);
  if (y === undefined || m === undefined || d === undefined) return clean(iso, 20);
  return dayOf(new Date(y, m - 1, d));
}

// --- verdicts, sources, actions -----------------------------------------------------------

const VERDICTS: Record<string, string> = { on: "on task", off: "off task", unsure: "unsure" };
const SOURCES: Record<string, string> = {
  rule: "by a rule",
  profile: "by the task profile",
  memory: "from memory",
  agent: "by the agent",
  user: "by you",
};
const ACTIONS: Record<string, string> = {
  notify: "Nudged",
  warn: "Warned",
  freeze: "Froze",
  thaw: "Thawed",
  close: "Closed",
  redirect_tab: "Sent the tab away from",
  ask_user: "Asked you about",
};
const RUNGS: Record<string, string> = {
  notify: "nudge",
  warn: "warning",
  freeze: "freeze",
  close: "close",
  redirect_tab: "redirect",
  thaw: "thaw",
  ask_user: "question",
};
const ACTION_COUNTS: Record<string, [string, string]> = {
  notify: ["nudge", "nudges"],
  warn: ["warning", "warnings"],
  freeze: ["freeze", "freezes"],
  close: ["close", "closes"],
  redirect_tab: ["tab redirect", "tab redirects"],
  ask_user: ["question", "questions"],
  thaw: ["thaw", "thaws"],
};

export function verdictText(verdict: string): string {
  return VERDICTS[verdict] ?? clean(verdict, 20);
}

export function sourceText(source: string): string {
  return SOURCES[source] ?? `by ${clean(source, 20)}`;
}

/** An app's or site's name, or its key, or "an app". */
export function nameText(name: string | null, key: string | null): string {
  return clean(name || key || "an app");
}

// --- explain ------------------------------------------------------------------------------

export function aroundText(at: number, since: number, until: number): string {
  return `Around ${clockSeconds(at)} on ${dayText(at)} (${clockSeconds(since)} to ${clockSeconds(until)}).`;
}

export function sessionLine(session: SessionInfo): string {
  const text = `Session: ${quoted(session.task)} (${shortId(session.session_id)}), from ${clock(session.started_at)}`;
  if (session.running) return `${text}, still running.`;
  const end = session.ended_at ?? session.ends_at;
  if (end < session.ends_at - EARLY_S) {
    return `${text} to ${clock(end)}, ended ${span(session.ends_at - end)} early.`;
  }
  return `${text} to ${clock(end)}.`;
}

export function focusLine(focus: FocusInfo): string {
  let text = `In focus: ${clean(focus.name)}`;
  if (focus.domain !== null) text += ` in ${clean(focus.app)}`;
  if (focus.title) text += `, ${focus.domain ? "tab" : "window"} ${quoted(focus.title, 80)}`;
  const held = focus.verdict;
  if (held === null) return `${text}. No verdict yet.`;
  return (
    `${text}. Judged ${verdictText(held.verdict)} ${sourceText(held.source)}` +
    ` at ${clockSeconds(held.ts)}: ${quoted(held.reason)}`
  );
}

/** The Kind column of an entry. */
export function kindText(entry: Entry): string {
  switch (entry.kind) {
    case "session_start":
    case "session_end":
      return "Session";
    case "trigger":
      return "Trigger";
    case "verdict":
      return "Verdict";
    case "action":
      return "Action";
    case "override":
      return "Override";
  }
}

/** The App column of an entry: empty for a session's start and end. */
export function appText(entry: Entry): string {
  if ("task" in entry) return "";
  if (entry.name === null && entry.key === null) return "";
  return nameText(entry.name, entry.key);
}

/** What happened, as the entry's first line in `warden explain`. */
export function entryText(entry: Entry): string {
  switch (entry.kind) {
    case "trigger":
      return triggerText(entry);
    case "verdict":
      return (
        `Verdict: ${clean(entry.name)} is ${verdictText(entry.verdict)}, ` +
        `${sourceText(entry.source)}: ${quoted(entry.reason)}`
      );
    case "action":
      return actionText(entry);
    case "override":
      return overrideText(entry);
    default:
      return sessionText(entry);
  }
}

function triggerText(entry: TriggerEntry): string {
  const name = nameText(entry.name, entry.key);
  const detail = entry.detail;
  switch (entry.trigger) {
    case "session_start": {
      const apps = detail["apps"];
      const running = typeof apps === "number" ? `: ${apps} apps running` : "";
      return `First look at the session${running}.`;
    }
    case "new_app": {
      let text = `New app: ${name}`;
      const markers = detail["markers"];
      const listed = Array.isArray(markers)
        ? markers.filter((m): m is string => typeof m === "string").map((m) => clean(m, 30))
        : [];
      if (detail["game_likely"] === true) {
        text += ` (looks like a game${listed.length ? `: ${listed.join(", ")}` : ""})`;
      }
      return `${text}.`;
    }
    case "focus_change":
      return entry.key ? `Focus moved to ${name}.` : "Focus moved to no app.";
    case "spike": {
      const resource = detail["resource"];
      const busy = typeof resource === "string" ? ` (${clean(resource, 10)})` : "";
      return `${name} got busy${busy}.`;
    }
    case "tab_change":
      return `Tab moved to ${name}.`;
    case "pass_expired":
      return `The pass for ${name} ran out.`;
    case "periodic":
      return "Periodic check.";
    default:
      return `Trigger ${clean(entry.trigger, 20)}: ${name}.`;
  }
}

function actionText(entry: ActionEntry): string {
  const name = nameText(entry.name, entry.key);
  const verb = ACTIONS[entry.action];
  let text = verb ? `${verb} ${name}` : `${clean(entry.action, 20)}: ${name}`;
  if (entry.message && ["notify", "warn", "ask_user"].includes(entry.action)) {
    text += `: ${quoted(entry.message)}`;
  }
  if (entry.dry_run) return `${text} (dry run: nothing was done).`;
  if (entry.ok === false) {
    return `${text} (not done: ${clean(entry.detail || "no reason given", TEXT_CHARS)}).`;
  }
  return `${text}.`;
}

function overrideText(entry: OverrideEntry): string {
  const name = nameText(entry.name, entry.key);
  const reason = quoted(entry.reason);
  if (entry.decision === "grant") {
    const length = entry.minutes === null ? "" : ` for ${minutesNumber(entry.minutes)} min`;
    return `Override granted: ${name}${length}. Reason: ${reason}`;
  }
  if (entry.decision === "deny") return `Override denied for ${name}. Reason: ${reason}`;
  return `Override ${clean(entry.decision, 20)} for ${name}. Reason: ${reason}`;
}

function sessionText(entry: SessionEntry): string {
  const sid = shortId(entry.session_id);
  if (entry.kind === "session_start") {
    return `Session started: ${quoted(entry.task)} for ${entry.minutes} min (${sid}).`;
  }
  if (entry.early_s === null) return `Session ended at its planned time (${sid}).`;
  const why = entry.reason ? `Reason: ${quoted(entry.reason)}` : "No reason given.";
  return `Session ended ${span(entry.early_s)} early (${sid}). ${why}`;
}

/** The first line of a wake: what woke, how long it took, how many tool calls. */
export function wakeText(wake: WakeInfo): string {
  const count = wake.calls.length;
  const made = count ? plural(count, "tool call") : "no tool calls";
  const head = `The agent woke (prompt ${clean(wake.prompt_version, 20)}, ${wake.latency_s.toFixed(1)} s) and made ${made}.`;
  return wake.error === null ? head : `${head} It stopped early.`;
}

/** What the wake did in the end: its error, the nudge it worded, or the thaw. */
export function wakeOutcome(wake: WakeInfo): string | null {
  if (wake.error !== null) {
    return `It stopped early: ${clean(wake.error, TEXT_CHARS)}. Nothing it decided was used.`;
  }
  const name = nameText(wake.action_name, wake.action_key);
  if (wake.action === "notify") {
    return `It worded the nudge for ${name}: ${quoted(wake.message ?? "")}`;
  }
  if (wake.action === "thaw") return `It let ${name} thaw.`;
  return null;
}

export function argsText(call: ToolCall): string {
  return Object.entries(call.args)
    .map(([k, v]) => `${clean(k, 20)}=${clean(JSON.stringify(v), ARG_CHARS)}`)
    .join(", ");
}

/** A ladder's rungs with their times, marked dry run as `warden explain` marks them. */
export function ladderText(ladder: Ladder): string {
  const dry = ladder.steps.map((step) => step.dry_run);
  const all = dry.length > 0 && dry.every(Boolean);
  const steps = ladder.steps
    .map(
      (step) =>
        `${RUNGS[step.action] ?? clean(step.action, 20)} ${clockSeconds(step.ts)}` +
        (step.dry_run && !all ? " (dry run)" : ""),
    )
    .join(", ");
  if (!all) return steps;
  return `${steps} (${dry.length > 1 ? "all " : ""}dry run)`;
}

// --- summary ------------------------------------------------------------------------------

export function sessionHead(s: SessionSummary): string {
  const head = `${quoted(s.task)} (${shortId(s.session_id)}), `;
  if (s.running) return `${head}from ${clock(s.started_at)}, still running`;
  return `${head}${clock(s.started_at)} to ${clock(s.end)}`;
}

export function lengthText(s: SessionSummary): string {
  if (s.running) {
    return (
      `planned ${span(s.planned_s)}, ${span(s.actual_s)} so far, ` +
      `${span(s.ends_at - s.end)} left.`
    );
  }
  let text = `planned ${span(s.planned_s)}, took ${span(s.actual_s)}.`;
  if (s.ended_early) {
    const why = s.end_reason ? `Reason: ${quoted(s.end_reason)}` : "No reason given.";
    text += ` Ended ${span(s.early_s)} early. ${why}`;
  }
  return text;
}

export function totalLengthText(planned: number, actual: number): string {
  return `planned ${span(planned)}, took ${span(actual)}.`;
}

/** Time on task, off task and unknown, each with its share of `length`. */
export function timeText(split: TimeSplit, length: number): string {
  const part = (seconds: number) =>
    `${span(seconds)} (${length > 0 ? Math.round((100 * seconds) / length) : 0}%)`;
  return (
    `on task ${part(split.on_s)}, off task ${part(split.off_s)}, ` +
    `unknown ${part(split.unknown_s)}.`
  );
}

/** The part of the time off task that was under an override pass; null when none. */
export function passText(split: TimeSplit): string | null {
  if (split.pass_s < 0.5) return null;
  return `Of the time off task, ${span(split.pass_s)} was on an override pass.`;
}

export function actionsText(actions: ActionCount[]): string {
  if (!actions.length) return "none.";
  const parts = actions.map((a) => {
    const [one, many] = ACTION_COUNTS[a.kind] ?? [clean(a.kind, 20), clean(a.kind, 20)];
    return `${a.count} ${a.count === 1 ? one : many}`;
  });
  const count = actions.reduce((n, a) => n + a.count, 0);
  const dry = actions.reduce((n, a) => n + a.dry_run, 0);
  let note = "";
  if (dry === count) note = count === 1 ? " (dry run)" : " (all dry run)";
  else if (dry) note = ` (${dry} in dry run)`;
  return `${parts.join(", ")}${note}.`;
}

export function overridesText(o: Overrides): string {
  const allowance = `${o.used} of ${o.allowed} used`;
  if (!o.asked) return `none asked; ${allowance}.`;
  const granted = `${o.granted} granted${o.granted ? ` (${minutesNumber(o.minutes)} min)` : ""}`;
  return `${o.asked} asked, ${granted}, ${o.denied} denied; ${allowance}.`;
}

/** An override decision in the summary: "granted foo for 10 min" or "denied foo". */
export function overrideItemText(item: OverrideItem): string {
  const name = nameText(item.name, item.key);
  if (item.decision === "grant") {
    return `granted ${name}${item.minutes === null ? "" : ` for ${minutesNumber(item.minutes)} min`}`;
  }
  if (item.decision === "deny") return `denied ${name}`;
  return `${clean(item.decision, 20)} ${name}`;
}

export function wakesText(w: Wakes): string {
  if (!w.count) return "no wakes.";
  let text = `${plural(w.count, "wake")}, `;
  if (!w.failed) text += "none failed";
  else {
    const first = w.errors[0];
    text += `${w.failed} failed${first === undefined ? "" : ` (${clean(first, TEXT_CHARS)})`}`;
  }
  if (w.p50_s !== null) text += `, median ${w.p50_s.toFixed(1)} s`;
  return `${text}.`;
}

// --- labels -------------------------------------------------------------------------------

const TRIGGERS: Record<string, string> = {
  new_app: "new app",
  spike: "spike",
  session_start: "session start",
  tab_change: "tab change",
};

export function triggerName(trigger: string | null | undefined, isTab: boolean): string {
  const kind = trigger ?? (isTab ? "tab_change" : "new_app");
  return TRIGGERS[kind] ?? clean(kind, 20);
}

/** What the judge sees of an app, besides its name and title. */
export function appFacts(app: CandidateApp): string {
  const facts: string[] = [];
  if (app.cpu_pct !== undefined) facts.push(`CPU ${app.cpu_pct}%`);
  if (app.gpu_pct !== undefined && app.gpu_pct !== null) facts.push(`GPU ${app.gpu_pct}%`);
  if (app.rss_mb !== undefined) facts.push(`${Math.round(app.rss_mb)} MB`);
  if (app.running_s !== undefined) facts.push(`running ${span(app.running_s)}`);
  if (app.focused) facts.push("focused");
  if (app.is_game_likely) facts.push("looks like a game");
  const markers = (app.game_markers ?? []).map((m) => clean(m, 30)).filter(Boolean);
  if (markers.length) facts.push(`game markers: ${markers.join(", ")}`);
  return facts.join(", ");
}
