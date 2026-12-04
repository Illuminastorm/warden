/**
 * A live check of the bridge against a private test daemon, never the user's own:
 *
 *   scripts/test-daemon.sh DIR &        (the replay model, a dry run, its own folders)
 *   WARDEN_GUI_LIVE_RUNTIME=DIR/run npx vitest run src/main/live.test.ts
 *
 * status → start (no profile) → apps → end through ./daemon.ts, then summary and explain of
 * that session through ./commands.ts, reading DIR/data's database. No model is asked.
 * Skipped unless WARDEN_GUI_LIVE_RUNTIME is set.
 */
import { dirname, join, resolve } from "node:path";
import { describe, expect, it } from "vitest";
import type { AppRow, Status } from "../shared/api";
import { Commands } from "./commands";
import { DaemonClient } from "./daemon";

const runtime = process.env.WARDEN_GUI_LIVE_RUNTIME;
const REAL_RUNTIME = `/run/user/${process.getuid?.()}`;

// Status, SessionStatus and AppRow in src/shared/api.ts.
const STATUS_KEYS = [
  "browser",
  "dry_run",
  "focus_adapter",
  "model",
  "now",
  "pid",
  "session",
  "tick_s",
];
const SESSION_KEYS = [
  "apps",
  "blocked",
  "ends_at",
  "focus_adapter",
  "focused",
  "frozen",
  "id",
  "minutes",
  "names",
  "offtask",
  "overrides_left",
  "overrides_max",
  "overrides_used",
  "passes",
  "remaining_s",
  "sensed_at",
  "started_at",
  "strikes",
  "task",
  "triggers",
  "watching_since",
];
const ROW_KEYS = [
  "cpu_pct",
  "focused",
  "frozen",
  "gpu_pct",
  "is_game_likely",
  "key",
  "kind",
  "name",
  "offtask_since",
  "pass_until",
  "reason",
  "rss_mb",
  "rung",
  "source",
  "strikes",
  "title",
  "verdict",
];
const MODEL_KEYS = ["backend", "cause", "fallback", "last_failure", "reason", "since", "state"];

const sorted = (value: object) => Object.keys(value).sort();
const sleep = (ms: number) => new Promise((done) => setTimeout(done, ms));

function localDate(seconds: number): string {
  const d = new Date(seconds * 1000);
  const two = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`;
}

function localTime(seconds: number): string {
  const d = new Date(seconds * 1000);
  const two = (n: number) => String(n).padStart(2, "0");
  return `${two(d.getHours())}:${two(d.getMinutes())}:${two(d.getSeconds())}`;
}

describe.skipIf(!runtime)("the bridge against a test daemon", () => {
  const dir = dirname(resolve(runtime ?? "."));
  const daemon = new DaemonClient({ socketPath: join(resolve(runtime ?? "."), "warden.sock") });

  it("is never pointed at the user's real daemon", () => {
    expect(resolve(runtime ?? ".")).not.toBe(REAL_RUNTIME);
    expect(daemon.socketPath.startsWith(`${REAL_RUNTIME}/`)).toBe(false);
  });

  it("runs status → start → apps → end, then summary and explain", async () => {
    const before = await daemon.status();
    if (!before.ok) throw new Error(before.error);
    expect(sorted(before.value)).toEqual(STATUS_KEYS);
    expect(sorted(before.value.model)).toEqual(MODEL_KEYS);
    expect(before.value.dry_run).toBe(true);
    expect(before.value.session).toBeNull();

    const started = await daemon.start("bridge live check", 5, null);
    if (!started.ok) throw new Error(started.error);
    const session = (started.value as Status).session;
    expect(session).not.toBeNull();
    expect(sorted(session ?? {})).toEqual(SESSION_KEYS);
    expect(session?.task).toBe("bridge live check");

    let rows: AppRow[] = [];
    let sensedAt: number | null = null;
    for (let i = 0; i < 50 && sensedAt === null; i++) {
      const apps = await daemon.apps();
      if (!apps.ok) throw new Error(apps.error);
      ({ sensed_at: sensedAt, apps: rows } = apps.value);
      if (sensedAt === null) await sleep(200);
    }
    expect(sensedAt).not.toBeNull();
    expect(rows.length).toBeGreaterThan(0);
    for (const row of rows) expect(sorted(row)).toEqual(ROW_KEYS);
    expect(rows.every((row) => !row.frozen && row.rung === null)).toBe(true);

    const notBlocked = await daemon.overrideOpen("nothing-is-blocked");
    expect(!notBlocked.ok && notBlocked.error).toMatch(/isn't blocked/);
    expect(await daemon.overrideClose("0123")).toEqual({ ok: true, value: { closed: false } });

    const ended = await daemon.end("live check done");
    if (!ended.ok) throw new Error(ended.error);
    expect(ended.value.stopped).toBe(true);
    expect(ended.value.status.session).toBeNull();
    const after = await daemon.apps();
    expect(after).toEqual({ ok: true, value: { sensed_at: null, apps: [] } });

    // The commands, on the test daemon's own folders: they only read its database.
    const commands = new Commands({
      env: {
        ...process.env,
        XDG_RUNTIME_DIR: resolve(runtime ?? "."),
        XDG_CONFIG_HOME: join(dir, "config"),
        XDG_DATA_HOME: join(dir, "data"),
        WARDEN_BIN: resolve(__dirname, "..", "..", "..", ".venv", "bin", "warden"),
      },
    });
    const at = session?.started_at ?? 0;
    const summary = await commands.summary(localDate(at));
    if (!summary.ok) throw new Error(summary.error);
    const ours = summary.value.sessions.find((s) => s.session_id === session?.id);
    expect(ours?.task).toBe("bridge live check");
    expect(ours?.end_reason).toBe("live check done");

    // A whole second inside the session (it ran for a tick or more, waiting for apps).
    const inside = Math.ceil(at);
    const explained = await commands.explain(localDate(inside), localTime(inside), 60);
    if (!explained.ok) throw new Error(explained.error);
    expect(explained.value.session?.session_id).toBe(session?.id);
    expect(explained.value.entries.some((e) => e.kind === "session_start")).toBe(true);
  }, 30_000);
});
