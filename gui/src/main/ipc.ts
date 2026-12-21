/**
 * The bridge's handlers (Chunk 19): one `ipcMain.handle` per `WardenApi` method
 * (src/shared/api.ts), relaying to the daemon (./daemon.ts) or a command (./commands.ts).
 *
 * - It answers only the app's own page: the built `out/renderer/index.html`, or
 *   `ELECTRON_RENDERER_URL` in development. Any other sender is refused.
 * - It checks every argument before relaying: types, and task ≤ 500 characters, minutes
 *   1-1440, reason ≤ 500, override text ≤ 2000, ids, `YYYY-MM-DD`, `HH:MM[:SS]`, window
 *   1-3600 s, a label, notebook operations (at most MAX_OPS, each shaped as `StudyOp`), a dev
 *   token, a verdict, a rung. What a valid request may do is still the daemon's to decide.
 * - Every failure is a `Result` error, never a throw.
 */
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { app, ipcMain } from "electron";
import { channel, MAX_OPS, METHODS, type Method, type Result, type WardenApi } from "../shared/api";
import { isStudyOp } from "../shared/studyOps";
import { Commands } from "./commands";
import { DaemonClient, failed, isObject } from "./daemon";

export const MAX_TASK = 500;
export const MAX_MINUTES = 1440;
export const MAX_REASON = 500;
export const MAX_SAY = 2000;
export const MAX_WINDOW_S = 3600;
export const MAX_KEY = 512;
export const MAX_LIST = 50; // entries in one profile list
export const MAX_ENTRY = 255; // characters in one entry
export const REFUSED = "Refused: only Warden's own window may ask.";

const LISTS = ["allowed_apps", "allowed_domains", "keywords", "forbidden"] as const;
const OVERRIDE_ID = /^[A-Za-z0-9_-]{1,128}$/;
const CANDIDATE_ID = /^[a-z0-9][a-z0-9._-]{0,79}$/; // evals/cases.py's _ID
const CONTROL = /[\u0000-\u001f\u007f-\u009f]/;
const DEV_TOKEN = /^[A-Za-z0-9_-]{16,64}$/;
export const MAX_PASSWORD = 200;

/** What the bridge reads of an `IpcMainInvokeEvent`: the frame that asked. */
export interface SenderEvent {
  senderFrame?: { url: string; parent?: unknown } | null;
}

/** The part of `ipcMain` the bridge uses. */
export interface IpcMainLike {
  handle(channel: string, listener: (event: SenderEvent, ...args: unknown[]) => unknown): void;
}

/** A page's address without its `#tab` or query, or null when it isn't a URL. */
export function pageOf(url: string): string | null {
  try {
    const page = new URL(url);
    page.hash = "";
    page.search = "";
    return page.href;
  } catch {
    return null;
  }
}

/** The app's own pages, as `index.ts` loads them. */
export function appPages(
  env: NodeJS.ProcessEnv = process.env,
  packaged: boolean = app?.isPackaged ?? true,
  mainDir: string = __dirname,
): string[] {
  // The main process is bundled into out/main/index.js: the page is out/renderer/index.html.
  const pages = [pathToFileURL(join(mainDir, "..", "renderer", "index.html")).href];
  const dev = env.ELECTRON_RENDERER_URL;
  if (!packaged && dev) pages.push(dev);
  return pages.map(pageOf).filter((page): page is string => page !== null);
}

/** Whether `event` came from the top frame of one of `pages`. */
export function fromAppPage(event: SenderEvent | null | undefined, pages: readonly string[]) {
  const frame = event?.senderFrame;
  if (!frame || typeof frame.url !== "string") return false;
  if (frame.parent !== null && frame.parent !== undefined) return false; // a subframe
  const page = pageOf(frame.url);
  return page !== null && pages.includes(page);
}

// --- the arguments ---------------------------------------------------------------------

type Check = (value: unknown) => string | null;

const text =
  (what: string, max: number): Check =>
  (value) => {
    if (typeof value !== "string") return `${what} must be text.`;
    return value.length > max ? `${what} is too long (at most ${max} characters).` : null;
  };

const whole =
  (what: string, min: number, max: number): Check =>
  (value) =>
    typeof value === "number" && Number.isInteger(value) && value >= min && value <= max
      ? null
      : `${what} must be a whole number from ${min} to ${max}.`;

const matching =
  (pattern: RegExp, what: string): Check =>
  (value) =>
    typeof value === "string" && pattern.test(value) ? null : `${what} is not valid.`;

const key: Check = (value) =>
  typeof value === "string" && value && value.length <= MAX_KEY && !CONTROL.test(value)
    ? null
    : "The app or site is not valid.";

const date: Check = (value) => {
  const parts = typeof value === "string" ? /^(\d{4})-(\d{2})-(\d{2})$/.exec(value) : null;
  if (parts) {
    const [y, m, d] = [Number(parts[1]), Number(parts[2]), Number(parts[3])];
    const day = new Date(Date.UTC(y, m - 1, d));
    if (day.getUTCFullYear() === y && day.getUTCMonth() === m - 1 && day.getUTCDate() === d) {
      return null;
    }
  }
  return "The date must be a real day, YYYY-MM-DD.";
};

const time: Check = (value) => {
  const parts = typeof value === "string" ? /^(\d{2}):(\d{2})(?::(\d{2}))?$/.exec(value) : null;
  if (parts && Number(parts[1]) <= 23 && Number(parts[2]) <= 59 && Number(parts[3] ?? 0) <= 59) {
    return null;
  }
  return "The time must be HH:MM or HH:MM:SS.";
};

const profile: Check = (value) => {
  if (value === null) return null;
  const bad = "The profile must hold its four lists of text.";
  if (!isObject(value)) return bad;
  const keys = Object.keys(value);
  if (keys.length !== LISTS.length || !LISTS.every((list) => keys.includes(list))) return bad;
  for (const list of LISTS) {
    const entries = value[list];
    if (!Array.isArray(entries)) return bad;
    if (entries.length > MAX_LIST) return `A profile list holds at most ${MAX_LIST} entries.`;
    if (!entries.every((entry) => typeof entry === "string" && entry.length <= MAX_ENTRY)) {
      return `A profile entry is text of at most ${MAX_ENTRY} characters.`;
    }
  }
  return null;
};

const label: Check = (value) =>
  value === null || value === "on" || value === "off"
    ? null
    : 'The label must be "on", "off" or none.';

const studyOps: Check = (value) => {
  if (!Array.isArray(value)) return "The notebook's changes must be a list.";
  if (value.length > MAX_OPS) return `At most ${MAX_OPS} notebook changes at once.`;
  return value.every(isStudyOp) ? null : "A notebook change is not valid.";
};

const devToken = matching(DEV_TOKEN, "The dev suite's token");

const devSettings: Check = (value) => {
  const bad = "The dev settings are not valid.";
  if (!isObject(value)) return bad;
  for (const [k, v] of Object.entries(value)) {
    if (k === "dry_run" && (v === null || typeof v === "boolean")) continue;
    if (k === "model" && (v === "configured" || v === "replay" || v === "none")) continue;
    return bad;
  }
  return null;
};

const oneOf =
  (what: string, allowed: readonly string[]): Check =>
  (value) =>
    typeof value === "string" && allowed.includes(value) ? null : `${what} is not valid.`;

const task = text("The task", MAX_TASK);
const minutes = whole("Minutes", 1, MAX_MINUTES);
const overrideId = matching(OVERRIDE_ID, "The override conversation's id");

/** Each method's arguments, in order: one check per argument. */
const ARGUMENTS: Record<Method, Check[]> = {
  status: [],
  apps: [],
  start: [task, minutes, profile],
  end: [text("The reason", MAX_REASON)],
  pause: [],
  resume: [],
  compileProfile: [task, minutes],
  overrideOpen: [key],
  overrideSay: [overrideId, text("What you say", MAX_SAY)],
  overrideFallback: [overrideId],
  overrideClose: [overrideId],
  summary: [date],
  explain: [date, time, whole("The window", 1, MAX_WINDOW_S)],
  candidates: [],
  label: [matching(CANDIDATE_ID, "The case's id"), label],
  acceptLabels: [],
  notebook: [],
  notebookApply: [studyOps],
  devUnlock: [text("The password", MAX_PASSWORD)],
  devLock: [devToken],
  devState: [devToken],
  devSet: [devToken, devSettings],
  devStart: [devToken, task, minutes],
  devPass: [devToken, key, whole("Minutes", 1, 240)],
  devVerdict: [devToken, key, oneOf("The verdict", ["on", "off", "unsure"])],
  devRung: [devToken, key, oneOf("The rung", ["notify", "warn", "freeze", "close"])],
};

/** Why `args` can't be relayed to `method`, or null when they can. */
export function checkArguments(method: Method, args: unknown[]): string | null {
  const checks = ARGUMENTS[method];
  if (args.length !== checks.length) {
    return `${method} takes ${checks.length} argument${checks.length === 1 ? "" : "s"}.`;
  }
  for (const [i, check] of checks.entries()) {
    const problem = check(args[i]);
    if (problem !== null) return problem;
  }
  return null;
}

// --- the bridge --------------------------------------------------------------------------

/** The real thing: the daemon on its control socket, and the commands. */
export function liveApi(daemon = new DaemonClient(), commands = new Commands()): WardenApi {
  return {
    status: () => daemon.status(),
    apps: () => daemon.apps(),
    start: (t, m, p) => daemon.start(t, m, p),
    end: (reason) => daemon.end(reason),
    pause: () => daemon.pause(),
    resume: () => daemon.resume(),
    compileProfile: (t, m) => commands.compileProfile(t, m),
    overrideOpen: (k) => daemon.overrideOpen(k),
    overrideSay: (id, said) => daemon.overrideSay(id, said),
    overrideFallback: (id) => daemon.overrideFallback(id),
    overrideClose: (id) => daemon.overrideClose(id),
    summary: (d) => commands.summary(d),
    explain: (d, t, w) => commands.explain(d, t, w),
    candidates: () => commands.candidates(),
    label: (id, l) => commands.label(id, l),
    acceptLabels: () => commands.acceptLabels(),
    notebook: () => daemon.notebook(),
    notebookApply: (ops) => daemon.notebookApply(ops),
    devUnlock: (password) => daemon.devUnlock(password),
    devLock: (token) => daemon.devLock(token),
    devState: (token) => daemon.dev("dev_state", token, {}),
    devSet: (token, settings) => daemon.dev("dev_set", token, { ...settings }),
    devStart: (token, t, m) => daemon.dev("dev_start", token, { task: t, minutes: m }),
    devPass: (token, k, m) => daemon.dev("dev_pass", token, { key: k, minutes: m }),
    devVerdict: (token, k, v) => daemon.dev("dev_verdict", token, { key: k, verdict: v }),
    devRung: (token, k, r) => daemon.dev("dev_rung", token, { key: k, rung: r }),
  };
}

/** One handler per method on `ipc`: only `pages` are answered, and only valid arguments. */
export function registerBridge(
  ipc: IpcMainLike = ipcMain,
  api: WardenApi = liveApi(),
  pages: readonly string[] = appPages(),
): void {
  for (const method of METHODS) {
    const relay = api[method] as (...args: unknown[]) => Promise<Result<unknown>>;
    ipc.handle(channel(method), async (event, ...args): Promise<Result<unknown>> => {
      try {
        if (!fromAppPage(event, pages)) return failed(REFUSED);
        const problem = checkArguments(method, args);
        if (problem !== null) return failed(problem);
        return await relay(...args);
      } catch (error) {
        return failed(`The window's bridge failed: ${String(error).slice(0, 200)}`);
      }
    });
  }
}
