import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { createServer, type Server, type Socket } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  DaemonClient,
  DEFAULT_SAY_TIMEOUT_S,
  defaultSocketPath,
  MAX_REPLY,
  NOT_RUNNING,
  request,
} from "./daemon";

type Request = Record<string, unknown>;
/** How the fake daemon answers one request: a line to send (without "\n"), or nothing. */
type Answer = (req: Request, socket: Socket) => string | undefined | Promise<string | undefined>;

let dir: string;
let server: Server | null;
let requests: Request[];

beforeEach(async () => {
  dir = await mkdtemp(join(tmpdir(), "wgd-"));
  server = null;
  requests = [];
});

afterEach(async () => {
  if (server) await new Promise((resolve) => server?.close(resolve));
  await rm(dir, { recursive: true, force: true });
});

/** A fake daemon on a Unix socket in the temp folder: JSON lines in, `answer`'s lines out. */
async function fakeDaemon(answer: Answer): Promise<string> {
  const path = join(dir, "warden.sock");
  server = createServer((socket) => {
    let buffered = "";
    socket.on("error", () => undefined);
    socket.on("data", async (chunk) => {
      buffered += chunk.toString("utf8");
      let end: number;
      while ((end = buffered.indexOf("\n")) !== -1) {
        const req = JSON.parse(buffered.slice(0, end)) as Request;
        buffered = buffered.slice(end + 1);
        requests.push(req);
        const line = await answer(req, socket);
        if (line !== undefined && !socket.destroyed) socket.write(`${line}\n`);
      }
    });
  });
  await new Promise<void>((resolve) => server?.listen(path, resolve));
  return path;
}

const STATUS = { pid: 42, now: 1, dry_run: true, session: null };
const ok = (value: Record<string, unknown>) => JSON.stringify({ ok: true, ...value });
const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

describe("the socket path", () => {
  it("is $XDG_RUNTIME_DIR/warden.sock when that is absolute", () => {
    expect(defaultSocketPath({ XDG_RUNTIME_DIR: "/run/user/1000" }, 1000)).toBe(
      "/run/user/1000/warden.sock",
    );
    expect(defaultSocketPath({ XDG_RUNTIME_DIR: "/tmp/x/run/" }, 1000)).toBe(
      "/tmp/x/run/warden.sock",
    );
  });

  it("is /run/user/<uid>/warden.sock when it is unset or relative", () => {
    expect(defaultSocketPath({}, 1234)).toBe("/run/user/1234/warden.sock");
    expect(defaultSocketPath({ XDG_RUNTIME_DIR: "" }, 1234)).toBe("/run/user/1234/warden.sock");
    expect(defaultSocketPath({ XDG_RUNTIME_DIR: "run" }, 1234)).toBe("/run/user/1234/warden.sock");
  });

  it("is the default socket path when none is given", () => {
    expect(new DaemonClient().socketPath).toBe(defaultSocketPath());
  });
});

describe("a request", () => {
  it("sends one JSON line and gives the reply without its ok", async () => {
    const path = await fakeDaemon(() => ok({ status: STATUS }));
    const daemon = new DaemonClient({ socketPath: path });
    expect(await daemon.status()).toEqual({ ok: true, value: STATUS });
    expect(requests).toEqual([{ cmd: "status" }]);
  });

  it("gives an error reply's error", async () => {
    const path = await fakeDaemon(() =>
      JSON.stringify({ ok: false, error: "no session is running" }),
    );
    const daemon = new DaemonClient({ socketPath: path });
    expect(await daemon.overrideFallback("abc")).toEqual({
      ok: false,
      error: "no session is running",
      notRunning: false,
    });
  });

  it("gives an error for a reply that isn't ok without saying why", async () => {
    const path = await fakeDaemon(() => JSON.stringify({ ok: "yes" }));
    const result = await request(path, { cmd: "status" });
    expect(result).toEqual({ ok: false, error: "Warden refused.", notRunning: false });
  });

  it("gives up after its timeout", async () => {
    const path = await fakeDaemon(() => undefined);
    const daemon = new DaemonClient({ socketPath: path, timeoutMs: 100 });
    const started = Date.now();
    const result = await daemon.status();
    expect(result).toEqual({
      ok: false,
      error: "Warden didn't answer within 0.1 s.",
      notRunning: false,
    });
    expect(Date.now() - started).toBeLessThan(2000);
  });

  it("says Warden isn't running when there is no socket", async () => {
    const daemon = new DaemonClient({ socketPath: join(dir, "nobody.sock") });
    expect(await daemon.status()).toEqual({ ok: false, error: NOT_RUNNING, notRunning: true });
    expect(NOT_RUNNING).toBe("Warden isn't running.");
  });

  it("says Warden isn't running when nobody listens on the socket", async () => {
    const path = join(dir, "warden.sock");
    await writeFile(path, ""); // a leftover that isn't listened on: connect() is refused
    const result = await new DaemonClient({ socketPath: path }).apps();
    expect(result).toEqual({ ok: false, error: NOT_RUNNING, notRunning: true });
  });

  it("gives an error for a garbled reply", async () => {
    const path = await fakeDaemon(() => "this is not JSON");
    const result = await new DaemonClient({ socketPath: path }).status();
    expect(result).toMatchObject({ ok: false, notRunning: false });
    expect(!result.ok && result.error).toMatch(/garbled/);
  });

  it("gives an error for a reply that isn't a JSON object", async () => {
    const path = await fakeDaemon(() => "[1, 2, 3]");
    const result = await new DaemonClient({ socketPath: path }).status();
    expect(!result.ok && result.error).toMatch(/isn't a JSON object/);
  });

  it("gives an error for a reply over 1 MiB, and stops reading it", async () => {
    const path = await fakeDaemon((_req, socket) => {
      socket.write(`{"ok": true, "status": "${"x".repeat(MAX_REPLY)}`);
      return undefined;
    });
    const result = await new DaemonClient({ socketPath: path }).status();
    expect(result).toEqual({ ok: false, error: "Warden's reply is too long.", notRunning: false });
  });

  it("gives an error when the daemon hangs up without answering", async () => {
    const path = await fakeDaemon((_req, socket) => {
      socket.end();
      return undefined;
    });
    const result = await new DaemonClient({ socketPath: path }).status();
    expect(!result.ok && result.error).toBe("Warden hung up without answering.");
  });

  it("gives an error for a reply of the wrong shape", async () => {
    const path = await fakeDaemon(() => ok({ nothing: 1 }));
    const result = await new DaemonClient({ socketPath: path }).status();
    expect(!result.ok && result.error).toBe("Warden's reply isn't what the window expects.");
  });

  it("refuses to send a request over 64 KiB", async () => {
    const path = await fakeDaemon(() => ok({ status: STATUS }));
    const result = await request(path, { cmd: "start", task: "x".repeat(70_000) });
    expect(!result.ok && result.error).toBe("The request is too long for Warden.");
    expect(requests).toEqual([]);
  });

  it("a request can't change its own cmd", async () => {
    const path = await fakeDaemon(() => ok({ closed: false }));
    await new DaemonClient({ socketPath: path }).ask("override_close", { cmd: "end", id: "x" });
    expect(requests).toEqual([{ cmd: "override_close", id: "x" }]);
  });
});

describe("the commands", () => {
  it("relays apps", async () => {
    const path = await fakeDaemon(() => ok({ sensed_at: 5, apps: [{ key: "a" }] }));
    const result = await new DaemonClient({ socketPath: path }).apps();
    expect(result).toEqual({ ok: true, value: { sensed_at: 5, apps: [{ key: "a" }] } });
    expect(requests).toEqual([{ cmd: "apps" }]);
  });

  it("starts with the profile's lists, or none for an empty profile", async () => {
    const path = await fakeDaemon(() => ok({ status: STATUS }));
    const daemon = new DaemonClient({ socketPath: path });
    const lists = { allowed_apps: ["zathura"], allowed_domains: [], keywords: [], forbidden: [] };
    expect(await daemon.start("essay", 45, lists)).toEqual({ ok: true, value: STATUS });
    expect(await daemon.start("essay", 45, null)).toEqual({ ok: true, value: STATUS });
    expect(requests).toEqual([
      { cmd: "start", task: "essay", minutes: 45, profile: lists },
      { cmd: "start", task: "essay", minutes: 45 },
    ]);
  });

  it("ends with the reason", async () => {
    const path = await fakeDaemon(() => ok({ stopped: true, status: STATUS }));
    const result = await new DaemonClient({ socketPath: path }).end("done early");
    expect(result).toEqual({ ok: true, value: { stopped: true, status: STATUS } });
    expect(requests).toEqual([{ cmd: "end", reason: "done early" }]);
  });

  it("opens, falls back and closes an override by id", async () => {
    const opened = {
      id: "c0ffee",
      app: { key: "steam", name: "steam", status: "frozen" },
      say_timeout_s: 85,
    };
    const path = await fakeDaemon((req) => {
      if (req.cmd === "override_open") return ok(opened);
      if (req.cmd === "override_fallback") return ok({ decision: { action: "grant" } });
      return ok({ closed: true });
    });
    const daemon = new DaemonClient({ socketPath: path });
    expect(await daemon.overrideOpen("steam")).toEqual({ ok: true, value: opened });
    expect((await daemon.overrideFallback("c0ffee")).ok).toBe(true);
    expect(await daemon.overrideClose("c0ffee")).toEqual({ ok: true, value: { closed: true } });
    expect(requests).toEqual([
      { cmd: "override_open", app_id: "steam" },
      { cmd: "override_fallback", id: "c0ffee" },
      { cmd: "override_close", id: "c0ffee" },
    ]);
  });
});

describe("the notebook and the dev suite", () => {
  it("relays the notebook and its operations", async () => {
    const notebook = { subjects: [], tasks: [], log: [], goalMinutes: 120 };
    const socketPath = await fakeDaemon((req) =>
      req.cmd === "notebook" ? ok({ notebook }) : ok({ applied: 1 }),
    );
    const client = new DaemonClient({ socketPath });
    expect(await client.notebook()).toEqual({ ok: true, value: notebook });
    const op = { op: "goal" as const, minutes: 90 };
    expect(await client.notebookApply([op])).toEqual({ ok: true, value: { applied: 1 } });
    expect(requests.at(-1)).toEqual({ cmd: "notebook_apply", ops: [op] });
  });

  it("unlocks with the password and sends the token with each dev command", async () => {
    const dev = { config_dry_run: true, dry_run: null, model: "none", test_session: false };
    const socketPath = await fakeDaemon((req) =>
      req.cmd === "dev_unlock"
        ? req.password === "grief"
          ? ok({ token: "tok", dev })
          : JSON.stringify({ ok: false, error: "wrong password" })
        : ok({ dev }),
    );
    const client = new DaemonClient({ socketPath });
    expect(await client.devUnlock("nope")).toMatchObject({ ok: false, error: "wrong password" });
    expect(await client.devUnlock("grief")).toEqual({ ok: true, value: { token: "tok", dev } });
    expect(await client.dev("dev_rung", "tok", { key: "k", rung: "warn" })).toEqual({
      ok: true,
      value: dev,
    });
    expect(requests.at(-1)).toEqual({ cmd: "dev_rung", token: "tok", key: "k", rung: "warn" });
    expect(await client.dev("dev_state", "tok", { cmd: "end" })).toMatchObject({ ok: true });
    expect(requests.at(-1)?.cmd).toBe("dev_state"); // an argument can't change the cmd
  });
});

describe("override_say", () => {
  const SAID = { text: "Why?", turn: 1, over: false, failed: null, decision: null };

  it("waits the conversation's say_timeout_s plus 5 s, remembered per id", async () => {
    const path = await fakeDaemon(async (req) => {
      if (req.cmd === "override_open") return ok({ id: "slow", app: {}, say_timeout_s: 0.3 });
      await sleep(250); // longer than the 100 ms other requests may take
      return ok(SAID);
    });
    const daemon = new DaemonClient({ socketPath: path, timeoutMs: 100, sayMarginMs: 100 });
    expect((await daemon.overrideOpen("steam")).ok).toBe(true);
    expect(daemon.sayWaitMs("slow")).toBe(400);
    expect(await daemon.overrideSay("slow", "for the worksheet")).toEqual({
      ok: true,
      value: SAID,
    });
    expect(requests.at(-1)).toEqual({ cmd: "override_say", id: "slow", text: "for the worksheet" });
  });

  it("gives up after say_timeout_s plus the margin", async () => {
    const path = await fakeDaemon(async (req) => {
      if (req.cmd === "override_open") return ok({ id: "stuck", app: {}, say_timeout_s: 0.1 });
      await sleep(1000);
      return ok(SAID);
    });
    const daemon = new DaemonClient({ socketPath: path, timeoutMs: 5000, sayMarginMs: 100 });
    await daemon.overrideOpen("steam");
    const result = await daemon.overrideSay("stuck", "hello");
    expect(!result.ok && result.error).toBe("Warden didn't answer within 0.2 s.");
  });

  it("uses the 5 s margin by default", () => {
    expect(new DaemonClient().sayWaitMs("never-opened")).toBe(DEFAULT_SAY_TIMEOUT_S * 1000 + 5000);
  });

  it("forgets a conversation once it is closed", async () => {
    const path = await fakeDaemon((req) =>
      req.cmd === "override_open"
        ? ok({ id: "one", app: {}, say_timeout_s: 2 })
        : ok({ closed: true }),
    );
    const daemon = new DaemonClient({ socketPath: path, sayMarginMs: 0 });
    await daemon.overrideOpen("steam");
    expect(daemon.sayWaitMs("one")).toBe(2000);
    await daemon.overrideClose("one");
    expect(daemon.sayWaitMs("one")).toBe(DEFAULT_SAY_TIMEOUT_S * 1000);
  });

  it("ignores a say_timeout_s that isn't a positive number", async () => {
    const path = await fakeDaemon(() => ok({ id: "odd", app: {}, say_timeout_s: "soon" }));
    const daemon = new DaemonClient({ socketPath: path, sayMarginMs: 0 });
    await daemon.overrideOpen("steam");
    expect(daemon.sayWaitMs("odd")).toBe(DEFAULT_SAY_TIMEOUT_S * 1000);
  });
});
