import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { channel, METHODS, type Method, type Result, type WardenApi } from "../shared/api";
import {
  appPages,
  checkArguments,
  fromAppPage,
  liveApi,
  pageOf,
  REFUSED,
  registerBridge,
  type IpcMainLike,
  type SenderEvent,
} from "./ipc";

// Electron isn't there under Vitest: a stand-in for what ipc.ts imports from it (vi.mock
// is hoisted above the imports).
const electron = vi.hoisted(() => ({
  ipcMain: { handle: vi.fn() },
  app: { isPackaged: false },
}));
vi.mock("electron", () => electron);

type Listener = (event: SenderEvent, ...args: unknown[]) => unknown;

class FakeIpcMain implements IpcMainLike {
  readonly handlers = new Map<string, Listener>();

  handle(name: string, listener: Listener): void {
    if (this.handlers.has(name)) throw new Error(`two handlers for ${name}`);
    this.handlers.set(name, listener);
  }

  invoke(method: Method, event: unknown, ...args: unknown[]): Promise<Result<unknown>> {
    const listener = this.handlers.get(channel(method));
    if (!listener) throw new Error(`no handler for ${method}`);
    // Any event at all, as a page might send it: the bridge must cope.
    return listener(event as SenderEvent, ...args) as Promise<Result<unknown>>;
  }
}

const PAGE = "file:///opt/warden/gui/out/renderer/index.html";
const DEV = "http://localhost:5173/";
const fromApp = { senderFrame: { url: `${PAGE}#status`, parent: null } };

/** A WardenApi whose every method records its call and answers with its name. */
function fakeApi() {
  const api = Object.fromEntries(
    METHODS.map((method) => [method, vi.fn(async () => ({ ok: true, value: method }))]),
  );
  return api as unknown as WardenApi & Record<Method, ReturnType<typeof vi.fn>>;
}

let ipc: FakeIpcMain;
let api: ReturnType<typeof fakeApi>;

beforeEach(() => {
  ipc = new FakeIpcMain();
  api = fakeApi();
  registerBridge(ipc, api, [pageOf(PAGE) as string, pageOf(DEV) as string]);
});

const LISTS = { allowed_apps: ["zathura"], allowed_domains: [], keywords: [], forbidden: [] };

const TOKEN = "Zm9vYmFyYmF6cXV4cXV1eDEyMzQ1Njc4";

/** A valid call of each method. */
const GOOD: Record<Method, unknown[]> = {
  status: [],
  apps: [],
  start: ["physics worksheet", 45, LISTS],
  end: [""],
  pause: [],
  resume: [],
  compileProfile: ["physics worksheet", 45],
  overrideOpen: [String.raw`app-Hyprland-gtk\x2dlaunch-a2d6895d.scope`],
  overrideSay: ["0123456789abcdef0123456789abcdef", "for question 3"],
  overrideFallback: ["0123456789abcdef0123456789abcdef"],
  overrideClose: ["0123456789abcdef0123456789abcdef"],
  summary: ["2026-12-03"],
  explain: ["2026-12-03", "10:04:31", 30],
  candidates: [],
  label: ["steam-d17da338", null],
  acceptLabels: [],
  notebook: [],
  notebookApply: [
    [
      { op: "put_subject", subject: { id: "phy", name: "Physics", ink: "blue" } },
      {
        op: "put_task",
        task: { id: "t1", title: "PS 6", subjectId: "phy", due: "2026-12-11", done: false },
      },
      {
        op: "put_log",
        entry: {
          id: "e1",
          subjectId: null,
          task: "PS 6",
          start: 1_796_400_000,
          plannedS: 2700,
          seconds: null,
          warden: "3f2a9c1e",
        },
      },
      { op: "del_task", id: "t2" },
      { op: "goal", minutes: 90 },
    ],
  ],
  devUnlock: ["grief"],
  devLock: [TOKEN],
  devState: [TOKEN],
  devSet: [TOKEN, { dry_run: false, model: "replay" }],
  devStart: [TOKEN, "try the ladder", 10],
  devPass: [TOKEN, "www.youtube.com", 90],
  devVerdict: [TOKEN, "www.youtube.com", "off"],
  devRung: [TOKEN, String.raw`app-Hyprland-gtk\x2dlaunch-a2d6895d.scope`, "freeze"],
};

describe("the handlers", () => {
  it("handle every method, once", () => {
    expect([...ipc.handlers.keys()].sort()).toEqual(METHODS.map(channel).sort());
  });

  it.each(METHODS)("relay a good %s call with its arguments", async (method) => {
    expect(await ipc.invoke(method, fromApp, ...GOOD[method])).toEqual({ ok: true, value: method });
    expect(api[method]).toHaveBeenCalledExactlyOnceWith(...GOOD[method]);
  });

  it("relay other good arguments", async () => {
    const good: [Method, unknown[]][] = [
      ["start", ["essay", 1, null]],
      ["start", ["x".repeat(500), 1440, LISTS]],
      ["end", ["x".repeat(500)]],
      ["overrideOpen", ["www.youtube.com"]],
      ["overrideSay", ["abc", ""]],
      ["overrideSay", ["abc", "x".repeat(2000)]],
      ["explain", ["2024-02-29", "23:59", 1]],
      ["explain", ["2026-12-03", "00:00:59", 3600]],
      ["label", ["a", "on"]],
      ["label", ["case.1_x-2", "off"]],
    ];
    for (const [method, args] of good) {
      expect(await ipc.invoke(method, fromApp, ...args), `${method} ${args}`).toMatchObject({
        ok: true,
      });
    }
  });
});

describe("bad arguments", () => {
  const long = (n: number) => "x".repeat(n);
  const BAD: [Method, unknown[], string][] = [
    ["notebookApply", ["ops"], "The notebook's changes must be a list."],
    [
      "notebookApply",
      [Array(201).fill({ op: "del_task", id: "t" })],
      "At most 200 notebook changes at once.",
    ],
    ["notebookApply", [[{ op: "drop" }]], "A notebook change is not valid."],
    [
      "notebookApply",
      [[{ op: "put_subject", subject: { id: "p", name: "P", ink: "red" } }]],
      "A notebook change is not valid.",
    ],
    ["notebookApply", [[{ op: "del_log", id: "../x" }]], "A notebook change is not valid."],
    ["notebookApply", [[{ op: "goal", minutes: 2 }]], "A notebook change is not valid."],
    ["devUnlock", [long(201)], "The password is too long (at most 200 characters)."],
    ["devState", ["short"], "The dev suite's token is not valid."],
    ["devSet", [TOKEN, { dry_run: "no" }], "The dev settings are not valid."],
    ["devSet", [TOKEN, { verbose: true }], "The dev settings are not valid."],
    ["devPass", [TOKEN, "steam", 241], "Minutes must be a whole number from 1 to 240."],
    ["devVerdict", [TOKEN, "steam", "maybe"], "The verdict is not valid."],
    ["devRung", [TOKEN, "steam", "explode"], "The rung is not valid."],
    ["status", ["extra"], "status takes 0 arguments."],
    ["start", ["essay", 45], "start takes 3 arguments."],
    ["start", [42, 45, null], "The task must be text."],
    ["start", [long(501), 45, null], "The task is too long (at most 500 characters)."],
    ["start", ["essay", 0, null], "Minutes must be a whole number from 1 to 1440."],
    ["start", ["essay", 1441, null], "Minutes must be a whole number from 1 to 1440."],
    ["start", ["essay", 4.5, null], "Minutes must be a whole number from 1 to 1440."],
    ["start", ["essay", "45", null], "Minutes must be a whole number from 1 to 1440."],
    ["start", ["essay", Number.NaN, null], "Minutes must be a whole number from 1 to 1440."],
    ["start", ["essay", 45, "steam"], "The profile must hold its four lists of text."],
    ["start", ["essay", 45, []], "The profile must hold its four lists of text."],
    ["start", ["essay", 45, { allowed_apps: [] }], "The profile must hold its four lists of text."],
    [
      "start",
      ["essay", 45, { ...LISTS, blocked: [] }],
      "The profile must hold its four lists of text.",
    ],
    [
      "start",
      ["essay", 45, { ...LISTS, keywords: "physics" }],
      "The profile must hold its four lists of text.",
    ],
    [
      "start",
      ["essay", 45, { ...LISTS, keywords: [1] }],
      "A profile entry is text of at most 255 characters.",
    ],
    [
      "start",
      ["essay", 45, { ...LISTS, forbidden: [long(256)] }],
      "A profile entry is text of at most 255 characters.",
    ],
    [
      "start",
      ["essay", 45, { ...LISTS, forbidden: Array(51).fill("steam") }],
      "A profile list holds at most 50 entries.",
    ],
    ["end", [], "end takes 1 argument."],
    ["end", [null], "The reason must be text."],
    ["end", [long(501)], "The reason is too long (at most 500 characters)."],
    ["compileProfile", [long(501), 45], "The task is too long (at most 500 characters)."],
    ["compileProfile", ["essay", 0], "Minutes must be a whole number from 1 to 1440."],
    ["overrideOpen", [""], "The app or site is not valid."],
    ["overrideOpen", [long(513)], "The app or site is not valid."],
    ["overrideOpen", ["steam\nend"], "The app or site is not valid."],
    ["overrideOpen", [7], "The app or site is not valid."],
    ["overrideSay", ["", "hi"], "The override conversation's id is not valid."],
    ["overrideSay", ["../x", "hi"], "The override conversation's id is not valid."],
    ["overrideSay", ["abc", long(2001)], "What you say is too long (at most 2000 characters)."],
    ["overrideSay", ["abc", { text: "hi" }], "What you say must be text."],
    ["overrideFallback", [null], "The override conversation's id is not valid."],
    ["overrideClose", [long(129)], "The override conversation's id is not valid."],
    ["summary", ["2026-12-3"], "The date must be a real day, YYYY-MM-DD."],
    ["summary", ["2026-02-30"], "The date must be a real day, YYYY-MM-DD."],
    ["summary", ["2026-13-01"], "The date must be a real day, YYYY-MM-DD."],
    ["summary", ["--date"], "The date must be a real day, YYYY-MM-DD."],
    ["summary", [20261203], "The date must be a real day, YYYY-MM-DD."],
    ["explain", ["2026-12-03", "24:00", 60], "The time must be HH:MM or HH:MM:SS."],
    ["explain", ["2026-12-03", "10:60", 60], "The time must be HH:MM or HH:MM:SS."],
    ["explain", ["2026-12-03", "10:04:60", 60], "The time must be HH:MM or HH:MM:SS."],
    ["explain", ["2026-12-03", "9:04", 60], "The time must be HH:MM or HH:MM:SS."],
    ["explain", ["2026-12-03", "10:04", 0], "The window must be a whole number from 1 to 3600."],
    ["explain", ["2026-12-03", "10:04", 3601], "The window must be a whole number from 1 to 3600."],
    ["explain", ["2026-12-03", "10:04", 1.5], "The window must be a whole number from 1 to 3600."],
    ["label", ["-rf", "on"], "The case's id is not valid."],
    ["label", ["Steam", "on"], "The case's id is not valid."],
    ["label", [long(81), "on"], "The case's id is not valid."],
    ["label", ["steam-1", "clear"], 'The label must be "on", "off" or none.'],
    ["label", ["steam-1", undefined], 'The label must be "on", "off" or none.'],
    ["acceptLabels", [true], "acceptLabels takes 0 arguments."],
  ];

  it.each(BAD)("%s(%j) is refused", async (method, args, error) => {
    const result = await ipc.invoke(method, fromApp, ...args);
    expect(result).toMatchObject({ ok: false, notRunning: false });
    expect(!result.ok && result.error).toBe(error);
    expect(api[method]).not.toHaveBeenCalled();
  });

  it("checkArguments agrees", () => {
    expect(checkArguments("summary", ["2026-12-03"])).toBeNull();
    expect(checkArguments("summary", ["yesterday"])).toMatch(/date/);
  });
});

describe("the sender", () => {
  const strangers: [string, unknown][] = [
    ["another site", { senderFrame: { url: "https://example.com/", parent: null } }],
    ["another file", { senderFrame: { url: "file:///tmp/evil.html", parent: null } }],
    ["a look-alike", { senderFrame: { url: `${PAGE}.evil.html`, parent: null } }],
    ["a subframe of the page", { senderFrame: { url: PAGE, parent: { url: PAGE } } }],
    ["no frame", { senderFrame: null }],
    ["no URL", { senderFrame: { parent: null } }],
    ["not a URL", { senderFrame: { url: "index.html", parent: null } }],
    ["no event", null],
  ];

  it.each(strangers)("refuses %s", async (_what, event) => {
    for (const method of METHODS) {
      expect(await ipc.invoke(method, event, ...GOOD[method])).toEqual({
        ok: false,
        error: REFUSED,
        notRunning: false,
      });
      expect(api[method]).not.toHaveBeenCalled();
    }
  });

  it("answers the app's page, with or without its tab, and the dev server", async () => {
    for (const url of [PAGE, `${PAGE}#summary`, `${PAGE}?x=1`, DEV, `${DEV}#labels`]) {
      const event = { senderFrame: { url, parent: null } };
      expect(await ipc.invoke("status", event), url).toEqual({ ok: true, value: "status" });
    }
  });

  it("fromAppPage needs the exact page", () => {
    const pages = [pageOf(PAGE) as string];
    expect(fromAppPage({ senderFrame: { url: PAGE } }, pages)).toBe(true);
    expect(fromAppPage({ senderFrame: { url: DEV } }, pages)).toBe(false);
  });
});

describe("the app's pages", () => {
  it("are the built index.html next to the main process", () => {
    const expected = pathToFileURL(join("/opt/w/gui/out", "renderer", "index.html")).href;
    expect(appPages({}, true, "/opt/w/gui/out/main")).toEqual([expected]);
  });

  it("include ELECTRON_RENDERER_URL only when not packaged", () => {
    const env = { ELECTRON_RENDERER_URL: "http://localhost:5173" };
    expect(appPages(env, false, "/g/out/main")).toEqual([
      "file:///g/out/renderer/index.html",
      "http://localhost:5173/",
    ]);
    expect(appPages(env, true, "/g/out/main")).toEqual(["file:///g/out/renderer/index.html"]);
  });

  it("default to this folder's ../renderer/index.html and Electron's isPackaged", () => {
    const page = pathToFileURL(join(__dirname, "..", "renderer", "index.html")).href;
    expect(appPages({})).toEqual([page]);
  });
});

describe("failures", () => {
  it("a relay that throws is an error, not a throw", async () => {
    api.summary.mockRejectedValueOnce(new Error("boom"));
    expect(await ipc.invoke("summary", fromApp, "2026-12-03")).toEqual({
      ok: false,
      error: "The window's bridge failed: Error: boom",
      notRunning: false,
    });
  });

  it("registerBridge() uses Electron's ipcMain and the live bridge by default", () => {
    electron.ipcMain.handle.mockClear();
    registerBridge();
    expect(electron.ipcMain.handle).toHaveBeenCalledTimes(METHODS.length);
  });

  it("the live bridge has every method", () => {
    const live = liveApi();
    for (const method of METHODS) expect(typeof live[method]).toBe("function");
  });
});
