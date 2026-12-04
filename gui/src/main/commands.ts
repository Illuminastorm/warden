/**
 * The `warden` and `warden-eval` commands the window runs (Chunk 19), and the candidates file
 * it reads. Each runs with `execFile`: an argument array, never a shell, with a timeout and
 * a cap on its output; its stdout is parsed as JSON. Nothing ever rejects or throws: every
 * failure is a `Result` error in one line.
 *
 * - `warden` is `$WARDEN_BIN`, else `warden` on `PATH`, else `~/.local/bin/warden`.
 * - The repo is `$WARDEN_REPO`, else the folder above `gui/`.
 * - `warden-eval` is `<repo>/.venv/bin/warden-eval`, else `uv run --project <repo> warden-eval`.
 * - A non-zero exit gives the last line of its stderr.
 *
 * `warden profile` asks the model (and fails open by itself); `summary` and `explain` read
 * Warden's database read-only; `warden-eval label` and `accept` edit the eval files. None of
 * them acts on an app.
 */
import { execFile, type ExecFileException } from "node:child_process";
import { accessSync, constants, statSync } from "node:fs";
import { readFile, stat } from "node:fs/promises";
import { homedir } from "node:os";
import { delimiter, join, resolve } from "node:path";
import type {
  AcceptReply,
  Candidate,
  CompiledProfile,
  DaySummary,
  Explanation,
  Label,
  Result,
} from "../shared/api";
import { failed, isObject, seconds } from "./daemon";

export type CommandName = "profile" | "summary" | "explain" | "label" | "accept";

/** How long each command may run, in ms: `profile` asks the model (and its fallback). */
export const TIMEOUTS_MS: Record<CommandName, number> = {
  profile: 120_000,
  summary: 30_000,
  explain: 30_000,
  label: 60_000, // `uv run` may have to sync the project first
  accept: 60_000,
};
/** The most output (stdout, and stderr) a command may print, in bytes. */
export const MAX_OUTPUT: Record<CommandName, number> = {
  profile: 1024 * 1024,
  summary: 16 * 1024 * 1024,
  explain: 16 * 1024 * 1024,
  label: 1024 * 1024,
  accept: 1024 * 1024,
};
export const MAX_CANDIDATES_BYTES = 32 * 1024 * 1024;
const MAX_ERROR = 300; // characters of an error line
const CONTROL = /[\u0000-\u001f\u007f-\u009f\u2028\u2029]/g;

export interface CommandOptions {
  env?: NodeJS.ProcessEnv;
  home?: string;
  /** The `gui/` folder; the repo defaults to the folder above it. */
  guiDir?: string;
  timeoutsMs?: Partial<Record<CommandName, number>>;
  maxOutput?: Partial<Record<CommandName, number>>;
}

/** A program and the arguments that come before a command's own. */
export interface Program {
  file: string;
  prefix: string[];
}

function executable(path: string): boolean {
  try {
    accessSync(path, constants.X_OK);
    return true;
  } catch {
    return false;
  }
}

/** `path` if it is a folder, else undefined (the current folder). */
function folder(path: string): string | undefined {
  try {
    return statSync(path).isDirectory() ? path : undefined;
  } catch {
    return undefined;
  }
}

/** `name` in a folder of `$PATH`, if it is there and executable. */
export function onPath(name: string, env: NodeJS.ProcessEnv): string | null {
  for (const dir of (env.PATH ?? "").split(delimiter)) {
    if (!dir) continue;
    const path = join(dir, name);
    if (executable(path)) return path;
  }
  return null;
}

export function findWarden(env: NodeJS.ProcessEnv, home: string): string {
  return env.WARDEN_BIN || onPath("warden", env) || join(home, ".local", "bin", "warden");
}

export function findRepo(env: NodeJS.ProcessEnv, guiDir: string): string {
  return env.WARDEN_REPO ? resolve(env.WARDEN_REPO) : resolve(guiDir, "..");
}

export function findWardenEval(repo: string, env: NodeJS.ProcessEnv, home: string): Program {
  const venv = join(repo, ".venv", "bin", "warden-eval");
  if (executable(venv)) return { file: venv, prefix: [] };
  const uv = onPath("uv", env) ?? join(home, ".local", "bin", "uv");
  return { file: uv, prefix: ["run", "--project", repo, "warden-eval"] };
}

/** `text`'s last non-empty line, on one line and capped: what a failed command said. */
export function lastLine(text: string): string {
  const lines = text.split(/\r?\n/).map((line) => line.replace(CONTROL, " ").trim());
  const line = lines.filter((l) => l.length > 0).pop() ?? "";
  return line.length <= MAX_ERROR ? line : `${line.slice(0, MAX_ERROR - 1)}…`;
}

export function isCandidate(value: unknown): value is Candidate {
  if (!isObject(value)) return false;
  if (typeof value.id !== "string" || !value.id || typeof value.task !== "string") return false;
  if (!(value.label === null || value.label === "on" || value.label === "off")) return false;
  if (typeof value.source !== "string") return false;
  const app = isObject(value.app) && typeof value.app.name === "string";
  const tab = isObject(value.tab) && typeof value.tab.domain === "string";
  return app !== tab; // exactly one of them
}

/** The lines of a candidates file that are candidates; the others are skipped. */
export function parseCandidates(text: string): Candidate[] {
  const found: Candidate[] = [];
  for (const line of text.split("\n")) {
    if (!line.trim()) continue;
    let value: unknown;
    try {
      value = JSON.parse(line);
    } catch {
      continue;
    }
    if (isCandidate(value)) found.push(value);
  }
  return found;
}

const isList = (value: unknown): boolean =>
  Array.isArray(value) && value.every((entry) => typeof entry === "string");

function isCompiledProfile(value: unknown): value is CompiledProfile {
  if (!isObject(value) || !isObject(value.profile) || typeof value.compiled !== "boolean") {
    return false;
  }
  const profile = value.profile;
  return (
    typeof profile.task === "string" &&
    typeof profile.minutes === "number" &&
    ["allowed_apps", "allowed_domains", "keywords", "forbidden"].every((k) => isList(profile[k])) &&
    (value.error === null || typeof value.error === "string")
  );
}

const isDaySummary = (value: unknown): value is DaySummary =>
  isObject(value) && Array.isArray(value.sessions) && isObject(value.total);

const isExplanation = (value: unknown): value is Explanation =>
  isObject(value) && Array.isArray(value.entries) && Array.isArray(value.origins);

const isAcceptReply = (value: unknown): value is AcceptReply =>
  isObject(value) && typeof value.moved === "number" && typeof value.left === "number";

/** `warden` and `warden-eval`, typed as `WardenApi` (src/shared/api.ts) has them. */
export class Commands {
  private readonly env: NodeJS.ProcessEnv;
  private readonly home: string;
  private readonly guiDir: string;
  private readonly timeoutsMs: Record<CommandName, number>;
  private readonly maxOutput: Record<CommandName, number>;

  constructor(options: CommandOptions = {}) {
    this.env = options.env ?? process.env;
    this.home = options.home ?? homedir();
    // src/main/ in tests, out/main/ when built: gui/ is two folders up either way.
    this.guiDir = options.guiDir ?? resolve(__dirname, "..", "..");
    this.timeoutsMs = { ...TIMEOUTS_MS, ...options.timeoutsMs };
    this.maxOutput = { ...MAX_OUTPUT, ...options.maxOutput };
  }

  get repo(): string {
    return findRepo(this.env, this.guiDir);
  }

  /** The task goes after `--`, so one that starts with a dash is still the task. */
  compileProfile(task: string, minutes: number): Promise<Result<CompiledProfile>> {
    const args = ["profile", "--json", "--", task, `${minutes}m`];
    return this.json("profile", this.warden(), args, isCompiledProfile);
  }

  summary(date: string): Promise<Result<DaySummary>> {
    return this.json("summary", this.warden(), ["summary", "--date", date, "--json"], isDaySummary);
  }

  explain(date: string, time: string, windowS: number): Promise<Result<Explanation>> {
    const args = ["explain", date, time, "--window", `${windowS}s`, "--json"];
    return this.json("explain", this.warden(), args, isExplanation);
  }

  async label(id: string, label: Label | null): Promise<Result<null>> {
    const args = ["label", id, label ?? "clear"];
    const ran = await this.run("label", this.wardenEval(), args);
    return ran.ok ? { ok: true, value: null } : ran;
  }

  acceptLabels(): Promise<Result<AcceptReply>> {
    return this.json("accept", this.wardenEval(), ["accept", "--json"], isAcceptReply);
  }

  /** `<repo>/evals/candidates.jsonl`, read here; no file is no candidates. */
  async candidates(): Promise<Result<Candidate[]>> {
    const path = join(this.repo, "evals", "candidates.jsonl");
    try {
      const info = await stat(path);
      if (info.size > MAX_CANDIDATES_BYTES) return failed(`${path} is too big to read.`);
      return { ok: true, value: parseCandidates(await readFile(path, "utf8")) };
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code;
      if (code === "ENOENT") return { ok: true, value: [] };
      return failed(`Can't read ${path}: ${code ?? String(error)}.`);
    }
  }

  private warden(): Program {
    return { file: findWarden(this.env, this.home), prefix: [] };
  }

  private wardenEval(): Program {
    return findWardenEval(this.repo, this.env, this.home);
  }

  private async json<T>(
    name: CommandName,
    program: Program,
    args: string[],
    check: (value: unknown) => value is T,
  ): Promise<Result<T>> {
    const ran = await this.run(name, program, args);
    if (!ran.ok) return ran;
    let value: unknown;
    try {
      value = JSON.parse(ran.value);
    } catch {
      return failed(`${title(program, args)} printed something that isn't JSON.`);
    }
    if (!check(value)) return failed(`${title(program, args)} printed JSON of the wrong shape.`);
    return { ok: true, value };
  }

  /** Runs `program` with `args`; its stdout, or why it failed. */
  run(name: CommandName, program: Program, args: string[]): Promise<Result<string>> {
    const what = title(program, args);
    const timeout = this.timeoutsMs[name];
    return new Promise((done) => {
      execFile(
        program.file,
        [...program.prefix, ...args],
        {
          env: this.env,
          // warden-eval finds evals/ from its own path, else from the folder it runs in.
          cwd: name === "label" || name === "accept" ? folder(this.repo) : undefined,
          timeout,
          maxBuffer: this.maxOutput[name],
          encoding: "utf8",
          windowsHide: true,
        },
        (error: ExecFileException | null, stdout: string, stderr: string) => {
          if (error === null) {
            done({ ok: true, value: stdout });
          } else if (error.code === "ENOENT") {
            const hint = program.file.endsWith("warden") ? " (set WARDEN_BIN)" : "";
            done(failed(`Can't run ${what}: ${program.file} was not found${hint}.`));
          } else if (error.code === "ERR_CHILD_PROCESS_STDIO_MAXBUFFER") {
            done(failed(`${what} printed too much.`));
          } else if (error.killed) {
            done(failed(`${what} took longer than ${seconds(timeout)} s.`));
          } else if (typeof error.code === "number") {
            done(failed(lastLine(stderr) || `${what} failed (exit code ${error.code}).`));
          } else if (error.signal) {
            done(failed(`${what} was stopped (${error.signal}).`));
          } else {
            done(failed(`Can't run ${what}: ${error.code ?? lastLine(error.message)}.`));
          }
        },
      );
    });
  }
}

/** How a command is named in an error: `warden summary`, `warden-eval label`. */
function title(program: Program, args: string[]): string {
  const tool = program.prefix.includes("warden-eval") || program.file.endsWith("warden-eval");
  return `${tool ? "warden-eval" : "warden"} ${args[0] ?? ""}`.trim();
}
