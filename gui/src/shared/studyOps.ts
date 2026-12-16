/**
 * Whether a value has the shape of a `StudyOp` within the daemon's limits
 * (`src/warden/notebook.py`). The bridge refuses anything else, and the window's store drops
 * an op that fails it before queueing, so a bad one never blocks the queue.
 */
import { INKS, type StudyOp } from "./api";

const ID = /^[A-Za-z0-9_-]{1,64}$/;
const DAY = /^(\d{4})-(\d{2})-(\d{2})$/;
const WEEK_S = 7 * 86_400;

const isObject = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);
const id = (v: unknown): boolean => typeof v === "string" && ID.test(v);
const idOrNull = (v: unknown): boolean => v === null || id(v);
const text = (v: unknown, min: number, max: number): boolean =>
  typeof v === "string" && v.length >= min && v.length <= max;
const within = (v: unknown, max: number): boolean =>
  typeof v === "number" && Number.isFinite(v) && v >= 0 && v <= max;
const keys = (v: Record<string, unknown>, want: string[]): boolean =>
  Object.keys(v).length === want.length && want.every((k) => k in v);

/** A real day, YYYY-MM-DD. */
export function isDay(v: unknown): boolean {
  const parts = typeof v === "string" ? DAY.exec(v) : null;
  if (!parts) return false;
  const [y, m, d] = [Number(parts[1]), Number(parts[2]), Number(parts[3])];
  const at = new Date(Date.UTC(y, m - 1, d));
  return at.getUTCFullYear() === y && at.getUTCMonth() === m - 1 && at.getUTCDate() === d;
}

export function isStudyOp(op: unknown): op is StudyOp {
  if (!isObject(op)) return false;
  switch (op.op) {
    case "put_subject": {
      const s = op.subject;
      return (
        keys(op, ["op", "subject"]) &&
        isObject(s) &&
        keys(s, ["id", "name", "ink"]) &&
        id(s.id) &&
        text(s.name, 1, 80) &&
        (INKS as readonly unknown[]).includes(s.ink)
      );
    }
    case "put_task": {
      const t = op.task;
      return (
        keys(op, ["op", "task"]) &&
        isObject(t) &&
        keys(t, ["id", "title", "subjectId", "due", "done"]) &&
        id(t.id) &&
        text(t.title, 1, 300) &&
        idOrNull(t.subjectId) &&
        (t.due === null || isDay(t.due)) &&
        typeof t.done === "boolean"
      );
    }
    case "put_log": {
      const e = op.entry;
      return (
        keys(op, ["op", "entry"]) &&
        isObject(e) &&
        keys(e, ["id", "subjectId", "task", "start", "plannedS", "seconds", "warden"]) &&
        id(e.id) &&
        idOrNull(e.subjectId) &&
        text(e.task, 0, 500) &&
        within(e.start, Number.MAX_SAFE_INTEGER) &&
        within(e.plannedS, WEEK_S) &&
        (e.seconds === null || within(e.seconds, WEEK_S)) &&
        (e.warden === null || text(e.warden, 0, 64))
      );
    }
    case "del_subject":
    case "del_task":
    case "del_log":
      return keys(op, ["op", "id"]) && id(op.id);
    case "goal":
      return (
        keys(op, ["op", "minutes"]) &&
        Number.isInteger(op.minutes) &&
        (op.minutes as number) >= 5 &&
        (op.minutes as number) <= 1440
      );
    default:
      return false;
  }
}
