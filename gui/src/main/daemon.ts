/**
 * The daemon's control-socket client (Chunk 19), speaking `src/warden/control.py`'s protocol
 * as the `warden` command does: one JSON object on one line out, one line back, on a fresh
 * connection per request (so a slow override answer never holds up a status poll).
 *
 * - The socket is Python's `default_socket_path()`: `$XDG_RUNTIME_DIR/warden.sock` when that
 *   is absolute, else `/run/user/<uid>/warden.sock`.
 * - No socket file, or nobody listening on it: `notRunning`, "Warden isn't running.".
 * - `{"ok": false, "error": ...}`: that error. A reply that isn't a JSON object, is over
 *   1 MiB or isn't the shape asked for: an error. Nothing ever rejects or throws.
 * - 5 s per request, except `override_say`, which waits the conversation's `say_timeout_s`
 *   (from its `override_open` reply, remembered per id) plus 5 s.
 *
 * It only relays: what a request may do is the daemon's to decide.
 */
import { createConnection } from "node:net";
import { isAbsolute, join } from "node:path";
import type {
  AppsReply,
  EndReply,
  OverrideFallbackReply,
  OverrideOpened,
  OverrideReply,
  ProfileLists,
  Result,
  Status,
  DevState,
  DevUnlocked,
  StudyData,
  StudyOp,
} from "../shared/api";

export const NOT_RUNNING = "Warden isn't running.";
export const TIMEOUT_MS = 5_000;
/** Added to a conversation's `say_timeout_s`: the daemon's own deadline comes first. */
export const SAY_MARGIN_MS = 5_000;
/** The daemon's `say_timeout_s` with its default config, for an id this bridge didn't open. */
export const DEFAULT_SAY_TIMEOUT_S = 85;
export const MAX_REPLY = 1024 * 1024; // bytes, as control.MAX_REPLY
export const MAX_REQUEST = 64 * 1024; // bytes, as control.MAX_LINE
const MAX_SAY_TIMEOUT_S = 3_600;
const REMEMBERED_IDS = 16;

export type Reply = Record<string, unknown>;

export function failed(
  error: string,
  notRunning = false,
): { ok: false; error: string; notRunning: boolean } {
  return { ok: false, error, notRunning };
}

export function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Python's `warden.control.default_socket_path()`. */
export function defaultSocketPath(
  env: NodeJS.ProcessEnv = process.env,
  uid: number = process.getuid?.() ?? 0,
): string {
  const runtime = env.XDG_RUNTIME_DIR ?? "";
  return join(isAbsolute(runtime) ? runtime : `/run/user/${uid}`, "warden.sock");
}

/** One request on its own connection: the reply without its `"ok"`, or why there is none. */
export function request(
  socketPath: string,
  message: Record<string, unknown>,
  timeoutMs: number = TIMEOUT_MS,
): Promise<Result<Reply>> {
  const line = `${JSON.stringify(message)}\n`;
  if (Buffer.byteLength(line) > MAX_REQUEST) {
    return Promise.resolve(failed("The request is too long for Warden."));
  }
  return new Promise((resolve) => {
    const chunks: Buffer[] = [];
    let size = 0;
    let done = false;
    const socket = createConnection({ path: socketPath });
    const finish = (result: Result<Reply>): void => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      socket.destroy();
      resolve(result);
    };
    const timer = setTimeout(
      () => finish(failed(`Warden didn't answer within ${seconds(timeoutMs)} s.`)),
      timeoutMs,
    );
    socket.on("connect", () => socket.write(line));
    socket.on("data", (chunk: Buffer) => {
      const end = chunk.indexOf(0x0a);
      const part = end === -1 ? chunk : chunk.subarray(0, end);
      size += part.length;
      if (size > MAX_REPLY) {
        finish(failed("Warden's reply is too long."));
        return;
      }
      chunks.push(part);
      if (end !== -1) finish(parse(Buffer.concat(chunks).toString("utf8")));
    });
    socket.on("error", (error: NodeJS.ErrnoException) => {
      if (error.code === "ENOENT" || error.code === "ECONNREFUSED") {
        finish(failed(NOT_RUNNING, true));
      } else {
        finish(failed(`Can't reach Warden at ${socketPath}: ${error.code ?? error.message}.`));
      }
    });
    socket.on("close", () => finish(failed("Warden hung up without answering.")));
  });
}

function parse(text: string): Result<Reply> {
  let reply: unknown;
  try {
    reply = JSON.parse(text);
  } catch {
    return failed("Warden's reply is garbled: it isn't JSON.");
  }
  if (!isObject(reply)) return failed("Warden's reply is garbled: it isn't a JSON object.");
  if (reply.ok !== true) {
    const error = typeof reply.error === "string" && reply.error ? reply.error : "Warden refused.";
    return failed(error);
  }
  const { ok: _ok, ...value } = reply;
  return { ok: true, value };
}

/** `ms` in seconds, to a tenth: "5", "0.2". */
export function seconds(ms: number): string {
  return String(Math.round(ms / 100) / 10);
}

const UNEXPECTED = "Warden's reply isn't what the window expects.";

/** `result`'s value through `get`, which gives undefined when the reply has the wrong shape. */
function shaped<T>(result: Result<Reply>, get: (reply: Reply) => T | undefined): Result<T> {
  if (!result.ok) return result;
  const value = get(result.value);
  return value === undefined ? failed(UNEXPECTED) : { ok: true, value };
}

export interface DaemonOptions {
  /** Default: `defaultSocketPath()`. */
  socketPath?: string;
  timeoutMs?: number;
  sayMarginMs?: number;
}

/** The daemon's commands, typed as `WardenApi` (src/shared/api.ts) has them. */
export class DaemonClient {
  readonly socketPath: string;
  private readonly timeoutMs: number;
  private readonly sayMarginMs: number;
  /** Each open conversation's `say_timeout_s`, by id (the newest few). */
  private readonly sayTimeouts = new Map<string, number>();

  constructor(options: DaemonOptions = {}) {
    this.socketPath = options.socketPath ?? defaultSocketPath();
    this.timeoutMs = options.timeoutMs ?? TIMEOUT_MS;
    this.sayMarginMs = options.sayMarginMs ?? SAY_MARGIN_MS;
  }

  ask(cmd: string, args: Record<string, unknown> = {}, timeoutMs = this.timeoutMs) {
    return request(this.socketPath, { ...args, cmd }, timeoutMs);
  }

  async status(): Promise<Result<Status>> {
    return shaped(await this.ask("status"), (r) =>
      isObject(r.status) ? (r.status as unknown as Status) : undefined,
    );
  }

  async apps(): Promise<Result<AppsReply>> {
    return shaped(await this.ask("apps"), (r) =>
      Array.isArray(r.apps) ? ({ sensed_at: r.sensed_at, apps: r.apps } as AppsReply) : undefined,
    );
  }

  /** `profile` null starts with an empty profile, as `warden start --no-profile` does. */
  async start(
    task: string,
    minutes: number,
    profile: ProfileLists | null,
  ): Promise<Result<Status>> {
    const args: Record<string, unknown> = { task, minutes };
    if (profile !== null) args.profile = profile;
    return shaped(await this.ask("start", args), (r) =>
      isObject(r.status) ? (r.status as unknown as Status) : undefined,
    );
  }

  async end(reason: string): Promise<Result<EndReply>> {
    return shaped(await this.ask("end", { reason }), (r) =>
      typeof r.stopped === "boolean" && isObject(r.status)
        ? { stopped: r.stopped, status: r.status as unknown as Status }
        : undefined,
    );
  }

  async pause(): Promise<Result<Status>> {
    return shaped(await this.ask("pause", {}), (r) =>
      isObject(r.status) ? (r.status as unknown as Status) : undefined,
    );
  }

  async resume(): Promise<Result<{ resumed: boolean; status: Status }>> {
    return shaped(await this.ask("resume", {}), (r) =>
      typeof r.resumed === "boolean" && isObject(r.status)
        ? { resumed: r.resumed, status: r.status as unknown as Status }
        : undefined,
    );
  }

  async overrideOpen(key: string): Promise<Result<OverrideOpened>> {
    const result = shaped(await this.ask("override_open", { app_id: key }), (r) =>
      typeof r.id === "string" && isObject(r.app) ? (r as unknown as OverrideOpened) : undefined,
    );
    if (result.ok) this.remember(result.value.id, result.value.say_timeout_s);
    return result;
  }

  /** Waits the conversation's `say_timeout_s` plus a margin: the model may take a while. */
  async overrideSay(id: string, text: string): Promise<Result<OverrideReply>> {
    const reply = await this.ask("override_say", { id, text }, this.sayWaitMs(id));
    return shaped(reply, (r) =>
      typeof r.over === "boolean" ? (r as unknown as OverrideReply) : undefined,
    );
  }

  async overrideFallback(id: string): Promise<Result<OverrideFallbackReply>> {
    return shaped(await this.ask("override_fallback", { id }), (r) =>
      isObject(r.decision) ? (r as unknown as OverrideFallbackReply) : undefined,
    );
  }

  async overrideClose(id: string): Promise<Result<{ closed: boolean }>> {
    this.sayTimeouts.delete(id);
    return shaped(await this.ask("override_close", { id }), (r) =>
      typeof r.closed === "boolean" ? { closed: r.closed } : undefined,
    );
  }

  async notebook(): Promise<Result<StudyData>> {
    return shaped(await this.ask("notebook"), (r) =>
      isObject(r.notebook) ? (r.notebook as unknown as StudyData) : undefined,
    );
  }

  async notebookApply(ops: StudyOp[]): Promise<Result<{ applied: number }>> {
    return shaped(await this.ask("notebook_apply", { ops }), (r) =>
      typeof r.applied === "number" ? { applied: r.applied } : undefined,
    );
  }

  async devUnlock(password: string): Promise<Result<DevUnlocked>> {
    return shaped(await this.ask("dev_unlock", { password }), (r) =>
      typeof r.token === "string" && isObject(r.dev)
        ? { token: r.token, dev: r.dev as unknown as DevState }
        : undefined,
    );
  }

  async devLock(token: string): Promise<Result<null>> {
    return shaped(await this.ask("dev_lock", { token }), () => null);
  }

  /** Any other dev command: its reply's `dev` state. */
  async dev(cmd: string, token: string, args: Record<string, unknown>): Promise<Result<DevState>> {
    return shaped(await this.ask(cmd, { ...args, token }), (r) =>
      isObject(r.dev) ? (r.dev as unknown as DevState) : undefined,
    );
  }

  /** How long `overrideSay` waits for `id`, in ms. */
  sayWaitMs(id: string): number {
    return (this.sayTimeouts.get(id) ?? DEFAULT_SAY_TIMEOUT_S) * 1000 + this.sayMarginMs;
  }

  private remember(id: string, sayTimeoutS: unknown): void {
    const good = typeof sayTimeoutS === "number" && Number.isFinite(sayTimeoutS) && sayTimeoutS > 0;
    this.sayTimeouts.delete(id);
    this.sayTimeouts.set(
      id,
      good ? Math.min(sayTimeoutS, MAX_SAY_TIMEOUT_S) : DEFAULT_SAY_TIMEOUT_S,
    );
    for (const old of this.sayTimeouts.keys()) {
      if (this.sayTimeouts.size <= REMEMBERED_IDS) break;
      this.sayTimeouts.delete(old);
    }
  }
}
