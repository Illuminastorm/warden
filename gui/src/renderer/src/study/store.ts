/**
 * The study notebook: subjects, the daily goal, tasks and the study log.
 *
 * Warden's daemon keeps it (`src/warden/notebook.py`, `notebook.db` next to the session log).
 * The window holds a copy in localStorage, so it opens at once and works while the daemon
 * is down: each change is applied to the copy, turned into operations (`diffStudy`) and
 * queued in localStorage (the *outbox*), and the queue is sent whenever the daemon answers.
 * Every operation is an idempotent upsert or delete, so sending one twice is harmless. The
 * daemon's notebook, with the outbox laid over it, then replaces the copy (`pull`): the
 * daemon closes a Warden session's log entry itself when the session ends.
 *
 * The first time the window reaches the daemon, whatever it had in localStorage is sent up
 * (the notebook used to live only there), and merged with what the daemon has.
 *
 * Everything above "the shared store" is pure: times are Unix seconds and `now` is passed in.
 */
import { useSyncExternalStore } from "react";
import {
  INKS,
  MAX_OPS,
  type Ink,
  type StudyData,
  type StudyLog,
  type StudyOp,
  type Subject,
  type Task,
  type WardenApi,
} from "../../../shared/api";
import { isStudyOp } from "../../../shared/studyOps";
import { day } from "../format";

export { INKS };
export type { Ink, StudyData, StudyLog, Subject, Task };

export const EMPTY: StudyData = { subjects: [], tasks: [], log: [], goalMinutes: 120 };

// --- reading the log --------------------------------------------------------------------

/** Seconds an entry counts for: its length, or while open the time so far (at most planned). */
export function secondsOf(entry: StudyLog, now: number): number {
  if (entry.seconds !== null) return entry.seconds;
  return Math.max(0, Math.min(now - entry.start, entry.plannedS));
}

/** The open entry studied without Warden, if any: the window's own timer. */
export function openTimer(data: StudyData): StudyLog | null {
  return data.log.find((e) => e.seconds === null && e.warden === null) ?? null;
}

/** The last `n` local days, oldest first, ending today: ["2026-12-03", ..., "2026-12-09"]. */
export function lastDays(n: number, now: number): string[] {
  const out: string[] = [];
  const d = new Date(now * 1000);
  for (let i = n - 1; i >= 0; i--) {
    const at = new Date(d.getFullYear(), d.getMonth(), d.getDate() - i, 12);
    out.push(day(at.getTime() / 1000));
  }
  return out;
}

/** Seconds studied per local day. */
export function byDay(log: StudyLog[], now: number): Map<string, number> {
  const totals = new Map<string, number>();
  for (const e of log) {
    const key = day(e.start);
    totals.set(key, (totals.get(key) ?? 0) + secondsOf(e, now));
  }
  return totals;
}

/** Seconds per subject id ("" for no subject) on the given days. */
export function bySubject(log: StudyLog[], days: string[], now: number): Map<string, number> {
  const within = new Set(days);
  const totals = new Map<string, number>();
  for (const e of log) {
    if (!within.has(day(e.start))) continue;
    const key = e.subjectId ?? "";
    totals.set(key, (totals.get(key) ?? 0) + secondsOf(e, now));
  }
  return totals;
}

/** A day counts toward the streak once a minute of study is logged on it. */
export const STREAK_MIN_S = 60;

/**
 * Days in a row with study, ending today; a streak still counts through yesterday while
 * today has nothing yet (the day isn't over).
 */
export function streak(log: StudyLog[], now: number): number {
  const totals = byDay(log, now);
  const days = lastDays(3660, now).reverse();
  let count = 0;
  for (let i = 0; i < days.length; i++) {
    if ((totals.get(days[i]!) ?? 0) >= STREAK_MIN_S) count++;
    else if (i > 0) break;
  }
  return count;
}

/** The longest run of study days in the log. */
export function bestStreak(log: StudyLog[], now: number): number {
  const studied = [...byDay(log, now)]
    .filter(([, s]) => s >= STREAK_MIN_S)
    .map(([d]) => d)
    .sort();
  let best = 0;
  let run = 0;
  let prev: number | null = null;
  for (const d of studied) {
    const t = Date.parse(`${d}T12:00:00`);
    run = prev !== null && Math.round((t - prev) / 86_400_000) === 1 ? run + 1 : 1;
    best = Math.max(best, run);
    prev = t;
  }
  return best;
}

// --- tasks ------------------------------------------------------------------------------

export type DueGroup = "overdue" | "soon" | "later" | "undated" | "done";

/** Where a task sits: overdue, due within a week, later, no date, or done. */
export function dueGroup(task: Task, today: string): DueGroup {
  if (task.done) return "done";
  if (task.due === null) return "undated";
  if (task.due < today) return "overdue";
  const days = Math.round((Date.parse(task.due) - Date.parse(today)) / 86_400_000);
  return days <= 7 ? "soon" : "later";
}

/** Open tasks, soonest due first, undated last. */
export function openTasks(tasks: Task[]): Task[] {
  return tasks
    .filter((t) => !t.done)
    .sort((a, b) => (a.due ?? "9999").localeCompare(b.due ?? "9999"));
}

/** "today", "tomorrow", "Thu" within a week, "3 Jan" beyond, "2 days ago" when late. */
export function dueLabel(due: string, today: string): string {
  const days = Math.round((Date.parse(due) - Date.parse(today)) / 86_400_000);
  if (days === 0) return "today";
  if (days === 1) return "tomorrow";
  if (days === -1) return "yesterday";
  if (days < 0) return `${-days} days ago`;
  const d = new Date(`${due}T12:00:00`);
  if (days < 7) return d.toLocaleDateString("en-GB", { weekday: "short" });
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short" });
}

// --- loading and saving -----------------------------------------------------------------

const isObject = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);
const str = (v: unknown): v is string => typeof v === "string";
const num = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
const strOrNull = (v: unknown): v is string | null => v === null || str(v);

/** Whatever was stored, kept only where it has the right shape (a bad entry is dropped). */
export function parse(raw: string | null): StudyData {
  if (raw === null) return EMPTY;
  let value: unknown;
  try {
    value = JSON.parse(raw);
  } catch {
    return EMPTY;
  }
  if (!isObject(value)) return EMPTY;
  const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
  const subjects = list(value.subjects).filter(
    (s): s is Subject =>
      isObject(s) && str(s.id) && str(s.name) && (INKS as readonly unknown[]).includes(s.ink),
  );
  const tasks = list(value.tasks).filter(
    (t): t is Task =>
      isObject(t) &&
      str(t.id) &&
      str(t.title) &&
      strOrNull(t.subjectId) &&
      strOrNull(t.due) &&
      typeof t.done === "boolean",
  );
  const log = list(value.log).filter(
    (e): e is StudyLog =>
      isObject(e) &&
      str(e.id) &&
      strOrNull(e.subjectId) &&
      str(e.task) &&
      num(e.start) &&
      num(e.plannedS) &&
      (e.seconds === null || num(e.seconds)) &&
      strOrNull(e.warden),
  );
  const goal = value.goalMinutes;
  const goalMinutes = num(goal) && goal >= 5 && goal <= 1440 ? Math.round(goal) : EMPTY.goalMinutes;
  return { subjects, tasks, log, goalMinutes };
}

// --- operations -------------------------------------------------------------------------

const same = (a: unknown, b: unknown): boolean => JSON.stringify(a) === JSON.stringify(b);

function diffList<T extends { id: string }>(
  before: T[],
  after: T[],
  put: (item: T) => StudyOp,
  del: "del_subject" | "del_task" | "del_log",
): StudyOp[] {
  const old = new Map(before.map((item) => [item.id, item]));
  const ops: StudyOp[] = [];
  for (const item of after) {
    const was = old.get(item.id);
    if (was === undefined || !same(was, item)) ops.push(put(item));
    old.delete(item.id);
  }
  for (const id of old.keys()) ops.push({ op: del, id });
  return ops;
}

/** The operations that turn `before` into `after`. */
export function diffStudy(before: StudyData, after: StudyData): StudyOp[] {
  return [
    ...diffList(
      before.subjects,
      after.subjects,
      (subject) => ({ op: "put_subject", subject }),
      "del_subject",
    ),
    ...diffList(before.tasks, after.tasks, (task) => ({ op: "put_task", task }), "del_task"),
    ...diffList(before.log, after.log, (entry) => ({ op: "put_log", entry }), "del_log"),
    ...(before.goalMinutes === after.goalMinutes
      ? []
      : [{ op: "goal", minutes: after.goalMinutes } as StudyOp]),
  ];
}

function putIn<T extends { id: string }>(list: T[], item: T): T[] {
  return list.some((x) => x.id === item.id)
    ? list.map((x) => (x.id === item.id ? item : x))
    : [...list, item];
}

/** `data` with `ops` applied in order, as the daemon applies them. */
export function applyOps(data: StudyData, ops: StudyOp[]): StudyData {
  let out = data;
  for (const op of ops) {
    switch (op.op) {
      case "put_subject":
        out = { ...out, subjects: putIn(out.subjects, op.subject) };
        break;
      case "put_task":
        out = { ...out, tasks: putIn(out.tasks, op.task) };
        break;
      case "put_log":
        out = { ...out, log: putIn(out.log, op.entry) };
        break;
      case "del_subject":
        out = { ...out, subjects: out.subjects.filter((x) => x.id !== op.id) };
        break;
      case "del_task":
        out = { ...out, tasks: out.tasks.filter((x) => x.id !== op.id) };
        break;
      case "del_log":
        out = { ...out, log: out.log.filter((x) => x.id !== op.id) };
        break;
      case "goal":
        out = { ...out, goalMinutes: op.minutes };
        break;
    }
  }
  return out;
}

/** Puts for everything in `data`: how a notebook kept only in the window is sent up. */
export function everything(data: StudyData): StudyOp[] {
  return diffStudy({ ...EMPTY, goalMinutes: data.goalMinutes }, data).concat(
    data.goalMinutes === EMPTY.goalMinutes ? [] : [{ op: "goal", minutes: data.goalMinutes }],
  );
}

/** A short random id for a subject, task or log entry. */
export function newId(): string {
  return Math.random().toString(36).slice(2, 10);
}

// --- the shared store -------------------------------------------------------------------

const KEY = "warden.study.v1";
/** Operations not yet taken by the daemon, oldest first. */
const OUTBOX_KEY = "warden.study.outbox.v1";
/** Set once the window's own notebook has been sent up to the daemon. */
const SENT_UP_KEY = "warden.study.sent-up.v1";

let cache: StudyData | null = null;
let outbox: StudyOp[] | null = null;
let link: WardenApi | null = null;
let syncing: Promise<void> | null = null;
let again = false;
const listeners = new Set<() => void>();

function stored(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function store(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // Storage full or refused: keep it for this window's life rather than lose the change.
  }
}

function read(): StudyData {
  if (cache === null) cache = parse(stored(KEY));
  return cache;
}

function queued(): StudyOp[] {
  if (outbox === null) {
    try {
      const value: unknown = JSON.parse(stored(OUTBOX_KEY) ?? "[]");
      outbox = Array.isArray(value) ? (value as StudyOp[]) : [];
    } catch {
      outbox = [];
    }
  }
  return outbox;
}

function setQueued(ops: StudyOp[]): void {
  outbox = ops;
  store(OUTBOX_KEY, JSON.stringify(ops));
}

function setData(data: StudyData): void {
  if (cache !== null && same(cache, data)) return;
  cache = data;
  store(KEY, JSON.stringify(data));
  for (const listener of listeners) listener();
}

/** The ops the daemon will take; any other is kept only here (and said so in the console). */
function sendable(ops: StudyOp[]): StudyOp[] {
  const good = ops.filter((op) => isStudyOp(op));
  if (good.length < ops.length) {
    console.warn(`${ops.length - good.length} notebook change(s) kept in this window only`);
  }
  return good;
}

/** Changes the notebook: at once here, and in the daemon as soon as it answers. */
export function updateStudy(change: (data: StudyData) => StudyData): void {
  const before = read();
  const after = change(before);
  const ops = diffStudy(before, after);
  if (ops.length === 0) return;
  setQueued([...queued(), ...sendable(ops)]);
  setData(after);
  void syncStudy();
}

/**
 * Sends the outbox and takes the daemon's notebook (with what's still queued laid over it).
 * Does nothing without a link (`linkStudy`); one sync runs at a time. Fails quietly: the
 * copy and the outbox stay as they are until the next try.
 */
export function syncStudy(): Promise<void> {
  if (link === null) return Promise.resolve();
  if (syncing !== null) {
    again = true; // a change while a sync runs: sync once more after it
    return syncing;
  }
  const api = link;
  syncing = sync(api).finally(() => {
    syncing = null;
    if (again && link === api) {
      again = false;
      void syncStudy();
    }
  });
  return syncing;
}

async function sync(api: WardenApi): Promise<void> {
  if (stored(SENT_UP_KEY) === null) {
    const theirs = await api.notebook();
    if (!theirs.ok) return;
    // Ours first, then the queue: what the window had becomes the daemon's too.
    const mine = sendable(everything(read()));
    setQueued([...mine, ...queued().filter((op) => !mine.some((m) => same(m, op)))]);
    store(SENT_UP_KEY, "1");
  }
  while (queued().length > 0) {
    const batch = queued().slice(0, MAX_OPS);
    const sent = await api.notebookApply(batch);
    if (!sent.ok) return; // not running, busy or refused: kept, and tried again next time
    setQueued(queued().slice(batch.length));
  }
  const theirs = await api.notebook();
  if (theirs.ok) setData(applyOps(parse(JSON.stringify(theirs.value)), queued()));
}

/** Connects the store to the daemon (the app does this once); null disconnects it. */
export function linkStudy(api: WardenApi | null): void {
  link = api;
  if (api !== null) void syncStudy();
}

/** Forgets the cached copy, the outbox and the link, so the next read comes from storage
 * (tests). */
export function reloadStudy(): void {
  cache = null;
  outbox = null;
  link = null;
  syncing = null;
  again = false;
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** The notebook, kept current. */
export function useStudy(): StudyData {
  return useSyncExternalStore(subscribe, read);
}
