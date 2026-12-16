import { describe, expect, it, vi } from "vitest";
import type { StudyData, StudyOp } from "../../../shared/api";
import { failed, fakeApi, ok } from "../test/fakeApi";
import {
  applyOps,
  diffStudy,
  EMPTY,
  everything,
  linkStudy,
  reloadStudy,
  syncStudy,
  updateStudy,
} from "./store";

const PHYSICS = { id: "phy", name: "Physics", ink: "blue" } as const;
const TASK = { id: "t1", title: "PS 6", subjectId: "phy", due: null, done: false };

function read(): StudyData {
  return JSON.parse(window.localStorage.getItem("warden.study.v1") ?? "null") as StudyData;
}

/** A daemon that keeps a notebook, applying what it's sent. */
function daemon(start: StudyData = EMPTY) {
  let held = start;
  const sent: StudyOp[][] = [];
  let up = true;
  const api = fakeApi({
    notebook: async () => (up ? ok(held) : failed("Warden isn't running.", true)),
    notebookApply: async (ops) => {
      if (!up) return failed("Warden isn't running.", true);
      sent.push(ops);
      held = applyOps(held, ops);
      return ok({ applied: ops.length });
    },
  });
  return {
    api,
    sent,
    held: () => held,
    setUp: (value: boolean) => {
      up = value;
    },
    edit: (change: (d: StudyData) => StudyData) => {
      held = change(held);
    },
  };
}

describe("diffStudy and applyOps", () => {
  it("turn one notebook into the other", () => {
    const before: StudyData = { ...EMPTY, subjects: [PHYSICS], tasks: [TASK] };
    const after: StudyData = {
      ...EMPTY,
      subjects: [{ ...PHYSICS, name: "Physics II" }],
      tasks: [],
      goalMinutes: 90,
    };
    const ops = diffStudy(before, after);
    expect(ops).toEqual([
      { op: "put_subject", subject: { ...PHYSICS, name: "Physics II" } },
      { op: "del_task", id: "t1" },
      { op: "goal", minutes: 90 },
    ]);
    expect(applyOps(before, ops)).toEqual(after);
    expect(diffStudy(after, after)).toEqual([]);
  });

  it("everything() rebuilds a notebook from empty", () => {
    const data: StudyData = { ...EMPTY, subjects: [PHYSICS], tasks: [TASK], goalMinutes: 60 };
    expect(applyOps(EMPTY, everything(data))).toEqual(data);
  });
});

describe("the store's sync", () => {
  it("sends the window's own notebook up the first time, then each change", async () => {
    updateStudy((d) => ({ ...d, subjects: [PHYSICS] })); // before the daemon was reachable
    const d = daemon();
    linkStudy(d.api);
    await syncStudy();
    expect(d.held().subjects).toEqual([PHYSICS]);

    updateStudy((x) => ({ ...x, tasks: [TASK] }));
    await syncStudy();
    expect(d.held().tasks).toEqual([TASK]);
    expect(d.sent.at(-1)).toEqual([{ op: "put_task", task: TASK }]);
  });

  it("keeps changes while the daemon is down and sends them when it's back", async () => {
    const d = daemon();
    linkStudy(d.api);
    await syncStudy();
    d.setUp(false);
    updateStudy((x) => ({ ...x, subjects: [PHYSICS] }));
    await syncStudy();
    expect(d.held().subjects).toEqual([]);
    expect(read().subjects).toEqual([PHYSICS]); // the window still has it

    reloadStudy(); // the window restarts: the queue is in localStorage
    d.setUp(true);
    linkStudy(d.api);
    await syncStudy();
    expect(d.held().subjects).toEqual([PHYSICS]);
  });

  it("takes the daemon's changes, with its own queued ones laid over them", async () => {
    const d = daemon({ ...EMPTY, subjects: [PHYSICS] });
    linkStudy(d.api);
    await syncStudy();
    expect(read().subjects).toEqual([PHYSICS]);

    // The daemon closes a session's log entry on its own.
    d.edit((x) => ({ ...x, goalMinutes: 45 }));
    await syncStudy();
    expect(read().goalMinutes).toEqual(45);
  });

  it("keeps an op the daemon would refuse out of the queue", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    const d = daemon();
    linkStudy(d.api);
    await syncStudy();
    updateStudy((x) => ({ ...x, subjects: [{ ...PHYSICS, name: "x".repeat(81) }] }));
    updateStudy((x) => ({ ...x, tasks: [TASK] }));
    await syncStudy();
    expect(d.held().tasks).toEqual([TASK]);
    expect(d.held().subjects).toEqual([]);
    expect(warn).toHaveBeenCalled();
    warn.mockRestore();
  });

  it("without a link it only keeps the notebook here", async () => {
    updateStudy((x) => ({ ...x, subjects: [PHYSICS] }));
    await syncStudy();
    expect(read().subjects).toEqual([PHYSICS]);
  });
});
