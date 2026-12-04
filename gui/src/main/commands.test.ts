import { chmod, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  Commands,
  findRepo,
  findWarden,
  findWardenEval,
  lastLine,
  parseCandidates,
} from "./commands";

/**
 * A fake `warden` / `warden-eval` / `uv`: writes its arguments (NUL-separated) to
 * $FAKE_ARGS, then does what $FAKE_MODE says. Never the real thing: no model, no database.
 */
const FAKE = `#!/bin/sh
printf '%s\\0' "$@" > "$FAKE_ARGS"
case "$FAKE_MODE" in
  json) cat "$FAKE_OUT" ;;
  quiet) ;;
  fail) echo "a first line" >&2; echo "warden: no history yet" >&2; echo "" >&2; exit 1 ;;
  silent-fail) exit 3 ;;
  slow) sleep 5 ;;
  garbled) echo "Compiling a task profile..." ;;
  big) head -c 5000 /dev/zero | tr '\\0' 'x' ;;
esac
`;

let dir: string;
let repo: string;
let bin: string;
let argsFile: string;
let outFile: string;

beforeEach(async () => {
  dir = await mkdtemp(join(tmpdir(), "wgc-"));
  repo = join(dir, "repo");
  bin = join(dir, "bin");
  argsFile = join(dir, "args");
  outFile = join(dir, "out.json");
  await mkdir(join(repo, "evals"), { recursive: true });
  await mkdir(bin);
  await script(join(bin, "warden"));
});

afterEach(async () => {
  await rm(dir, { recursive: true, force: true });
});

async function script(path: string): Promise<void> {
  await writeFile(path, FAKE);
  await chmod(path, 0o755);
}

/** Commands on the fake `warden` and the fake repo, in `mode`. */
function commands(mode: string, extra: Record<string, string> = {}, options = {}): Commands {
  const env = {
    PATH: `${bin}:/usr/bin:/bin`,
    WARDEN_REPO: repo,
    FAKE_MODE: mode,
    FAKE_ARGS: argsFile,
    FAKE_OUT: outFile,
    ...extra,
  };
  return new Commands({ env, home: join(dir, "home"), ...options });
}

async function argv(): Promise<string[]> {
  const raw = await readFile(argsFile, "utf8");
  return raw.split("\0").slice(0, -1);
}

async function answer(value: unknown): Promise<void> {
  await writeFile(outFile, JSON.stringify(value));
}

const PROFILE = {
  profile: {
    task: "physics worksheet",
    minutes: 45,
    allowed_apps: ["zathura"],
    allowed_domains: ["desmos.com"],
    keywords: ["physics"],
    forbidden: ["steam"],
  },
  compiled: true,
  error: null,
};
const SUMMARY = { date: "2026-12-03", sessions: [], total: { sessions: 0 } };
const EXPLANATION = { at: 1, since: 0, until: 2, entries: [], origins: [], ladders: [] };

describe("finding the programs", () => {
  it("takes $WARDEN_BIN, else warden on PATH, else ~/.local/bin/warden", () => {
    expect(findWarden({ WARDEN_BIN: "/opt/w/warden", PATH: bin }, "/home/u")).toBe("/opt/w/warden");
    expect(findWarden({ PATH: `/nowhere:${bin}` }, "/home/u")).toBe(join(bin, "warden"));
    expect(findWarden({ PATH: "/nowhere" }, "/home/u")).toBe("/home/u/.local/bin/warden");
    expect(findWarden({}, "/home/u")).toBe("/home/u/.local/bin/warden");
  });

  it("takes $WARDEN_REPO, else the folder above gui/", () => {
    expect(findRepo({ WARDEN_REPO: "/src/warden" }, "/x/gui")).toBe("/src/warden");
    expect(findRepo({}, "/x/warden/gui")).toBe("/x/warden");
    const gui = resolve(__dirname, "..", "..");
    expect(new Commands({ env: {} }).repo).toBe(resolve(gui, ".."));
  });

  it("runs the repo's own warden-eval, else uv run --project <repo> warden-eval", async () => {
    await script(join(bin, "uv"));
    expect(findWardenEval(repo, { PATH: bin }, "/home/u")).toEqual({
      file: join(bin, "uv"),
      prefix: ["run", "--project", repo, "warden-eval"],
    });
    expect(findWardenEval(repo, { PATH: "/nowhere" }, "/home/u").file).toBe(
      "/home/u/.local/bin/uv",
    );
    await mkdir(join(repo, ".venv", "bin"), { recursive: true });
    await script(join(repo, ".venv", "bin", "warden-eval"));
    expect(findWardenEval(repo, { PATH: bin }, "/home/u")).toEqual({
      file: join(repo, ".venv", "bin", "warden-eval"),
      prefix: [],
    });
  });
});

describe("the argument arrays", () => {
  it("warden profile TASK <N>m --json, the task after --", async () => {
    await answer(PROFILE);
    expect(await commands("json").compileProfile("physics worksheet", 45)).toEqual({
      ok: true,
      value: PROFILE,
    });
    expect(await argv()).toEqual(["profile", "--json", "--", "physics worksheet", "45m"]);
    await commands("json").compileProfile("--help me", 5);
    expect(await argv()).toEqual(["profile", "--json", "--", "--help me", "5m"]);
  });

  it("warden summary --date D --json", async () => {
    await answer(SUMMARY);
    expect(await commands("json").summary("2026-12-03")).toEqual({ ok: true, value: SUMMARY });
    expect(await argv()).toEqual(["summary", "--date", "2026-12-03", "--json"]);
  });

  it("warden explain D T --window <N>s --json", async () => {
    await answer(EXPLANATION);
    const result = await commands("json").explain("2026-12-03", "10:04:31", 30);
    expect(result).toEqual({ ok: true, value: EXPLANATION });
    expect(await argv()).toEqual([
      "explain",
      "2026-12-03",
      "10:04:31",
      "--window",
      "30s",
      "--json",
    ]);
  });

  it("warden-eval label ID on|off|clear, through uv run", async () => {
    await script(join(bin, "uv"));
    const run = commands("quiet");
    expect(await run.label("steam-d17da338", "on")).toEqual({ ok: true, value: null });
    expect(await argv()).toEqual([
      "run",
      "--project",
      repo,
      "warden-eval",
      "label",
      "steam-d17da338",
      "on",
    ]);
    await run.label("steam-d17da338", "off");
    expect((await argv()).slice(4)).toEqual(["label", "steam-d17da338", "off"]);
    await run.label("steam-d17da338", null);
    expect((await argv()).slice(4)).toEqual(["label", "steam-d17da338", "clear"]);
  });

  it("warden-eval accept --json, the repo's own when it has one", async () => {
    await mkdir(join(repo, ".venv", "bin"), { recursive: true });
    await script(join(repo, ".venv", "bin", "warden-eval"));
    await answer({ moved: 2, left: 5 });
    expect(await commands("json").acceptLabels()).toEqual({
      ok: true,
      value: { moved: 2, left: 5 },
    });
    expect(await argv()).toEqual(["accept", "--json"]);
  });
});

describe("failures", () => {
  it("a non-zero exit gives the last line of stderr", async () => {
    expect(await commands("fail").summary("2026-12-03")).toEqual({
      ok: false,
      error: "warden: no history yet",
      notRunning: false,
    });
  });

  it("a non-zero exit with nothing on stderr says which command failed", async () => {
    const result = await commands("silent-fail").explain("2026-12-03", "10:00", 60);
    expect(!result.ok && result.error).toBe("warden explain failed (exit code 3).");
  });

  it("a command that runs too long is stopped", async () => {
    const run = commands("slow", {}, { timeoutsMs: { summary: 200 } });
    const started = Date.now();
    const result = await run.summary("2026-12-03");
    expect(!result.ok && result.error).toBe("warden summary took longer than 0.2 s.");
    expect(Date.now() - started).toBeLessThan(3000);
  });

  it("output that isn't JSON is an error", async () => {
    const result = await commands("garbled").compileProfile("essay", 30);
    expect(!result.ok && result.error).toBe("warden profile printed something that isn't JSON.");
  });

  it("JSON of the wrong shape is an error", async () => {
    await answer({ profile: "nope" });
    const result = await commands("json").compileProfile("essay", 30);
    expect(!result.ok && result.error).toBe("warden profile printed JSON of the wrong shape.");
  });

  it("output over the cap is an error", async () => {
    const result = await commands("big", {}, { maxOutput: { summary: 1000 } }).summary(
      "2026-12-03",
    );
    expect(!result.ok && result.error).toBe("warden summary printed too much.");
  });

  it("a missing warden says so", async () => {
    const result = await commands("json", { WARDEN_BIN: join(dir, "missing", "warden") }).summary(
      "2026-12-03",
    );
    expect(!result.ok && result.error).toMatch(/was not found \(set WARDEN_BIN\)\.$/);
  });

  it("the last line of stderr is one line, without control characters, capped", () => {
    expect(lastLine("one\ntwo\r\n\n")).toBe("two");
    expect(lastLine("bad \u001b[31mred\u0007")).toBe("bad  [31mred");
    expect(lastLine("x".repeat(500))).toHaveLength(300);
    expect(lastLine("")).toBe("");
  });
});

describe("candidates", () => {
  const app = {
    id: "steam-d17da338",
    task: "physics worksheet",
    app: { name: "steam" },
    label: null,
    source: "db:3f2a",
  };
  const tab = {
    id: "www-youtube-com-fadeb527",
    task: "essay",
    tab: { domain: "www.youtube.com", title: "A video" },
    label: "off",
    source: "db:3f2a",
  };

  it("reads <repo>/evals/candidates.jsonl, skipping bad lines", async () => {
    const lines = [
      JSON.stringify(app),
      "{not json",
      "",
      JSON.stringify({ ...app, id: "no-label", label: "maybe" }),
      JSON.stringify({ ...app, id: "both", tab: tab.tab }),
      JSON.stringify({ ...app, id: "neither", app: null }),
      JSON.stringify({ task: "no id", app: { name: "x" }, label: null, source: "s" }),
      JSON.stringify([1, 2]),
      "   ",
      JSON.stringify(tab),
    ];
    await writeFile(join(repo, "evals", "candidates.jsonl"), `${lines.join("\n")}\n`);
    expect(await commands("quiet").candidates()).toEqual({ ok: true, value: [app, tab] });
  });

  it("no file is no candidates", async () => {
    expect(await commands("quiet").candidates()).toEqual({ ok: true, value: [] });
  });

  it("an unreadable file is an error", async () => {
    await mkdir(join(repo, "evals", "candidates.jsonl"));
    const result = await commands("quiet").candidates();
    expect(!result.ok && result.error).toMatch(/^Can't read .*candidates\.jsonl: EISDIR\.$/);
  });

  it("parses lines on their own", () => {
    expect(parseCandidates(`${JSON.stringify(tab)}\n\n{}\n`)).toEqual([tab]);
  });
});
