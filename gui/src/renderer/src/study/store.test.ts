import { describe, expect, it } from "vitest";
import {
  bestStreak,
  byDay,
  dueGroup,
  dueLabel,
  lastDays,
  parse,
  secondsOf,
  streak,
  type StudyLog,
  type Task,
} from "./store";

/** Local noon on a date, in Unix seconds. */
const noon = (date: string): number => Date.parse(`${date}T12:00:00`) / 1000;
const NOW = noon("2026-12-09");

function entry(date: string, minutes: number, over: Partial<StudyLog> = {}): StudyLog {
  return {
    id: `${date}-${minutes}`,
    subjectId: null,
    task: "t",
    start: noon(date) - 3600,
    plannedS: minutes * 60,
    seconds: minutes * 60,
    warden: null,
    ...over,
  };
}

describe("study log", () => {
  it("counts an open entry as time so far, never past what was planned", () => {
    const open = entry("2026-12-09", 30, { seconds: null, start: NOW - 600 });
    expect(secondsOf(open, NOW)).toBe(600);
    expect(secondsOf(open, NOW + 7200)).toBe(1800);
  });

  it("lists the last days oldest first, ending today", () => {
    expect(lastDays(3, NOW)).toEqual(["2026-12-07", "2026-12-08", "2026-12-09"]);
  });

  it("adds up each day", () => {
    const totals = byDay([entry("2026-12-08", 20), entry("2026-12-08", 25)], NOW);
    expect(totals.get("2026-12-08")).toBe(45 * 60);
  });

  it("keeps a streak through yesterday while today is still empty", () => {
    const log = [entry("2026-12-06", 10), entry("2026-12-07", 10), entry("2026-12-08", 10)];
    expect(streak(log, NOW)).toBe(3);
    expect(streak([...log, entry("2026-12-09", 5)], NOW)).toBe(4);
    expect(streak([entry("2026-12-06", 10)], NOW)).toBe(0);
  });

  it("finds the best run", () => {
    const log = ["2026-11-01", "2026-11-02", "2026-11-03", "2026-11-10"].map((d) => entry(d, 30));
    expect(bestStreak(log, NOW)).toBe(3);
  });
});

describe("tasks", () => {
  const task = (due: string | null, done = false): Task => ({
    id: "x",
    title: "x",
    subjectId: null,
    due,
    done,
  });

  it("groups by due date", () => {
    expect(dueGroup(task("2026-12-01"), "2026-12-09")).toBe("overdue");
    expect(dueGroup(task("2026-12-12"), "2026-12-09")).toBe("soon");
    expect(dueGroup(task("2027-01-12"), "2026-12-09")).toBe("later");
    expect(dueGroup(task(null), "2026-12-09")).toBe("undated");
    expect(dueGroup(task("2026-12-01", true), "2026-12-09")).toBe("done");
  });

  it("words due dates", () => {
    expect(dueLabel("2026-12-09", "2026-12-09")).toBe("today");
    expect(dueLabel("2026-12-10", "2026-12-09")).toBe("tomorrow");
    expect(dueLabel("2026-12-06", "2026-12-09")).toBe("3 days ago");
    expect(dueLabel("2026-12-11", "2026-12-09")).toBe("Fri");
  });
});

describe("parse", () => {
  it("starts empty on nothing or garbage", () => {
    expect(parse(null).subjects).toEqual([]);
    expect(parse("{not json").log).toEqual([]);
  });

  it("drops entries of the wrong shape and keeps the rest", () => {
    const raw = JSON.stringify({
      subjects: [
        { id: "a", name: "Maths", ink: "blue" },
        { id: "b", name: "X", ink: "neon" },
      ],
      tasks: [{ id: "t", title: "Essay", subjectId: null, due: null, done: false }, { id: 3 }],
      log: [],
      goalMinutes: 3,
    });
    const data = parse(raw);
    expect(data.subjects.map((s) => s.name)).toEqual(["Maths"]);
    expect(data.tasks).toHaveLength(1);
    expect(data.goalMinutes).toBe(120);
  });
});
