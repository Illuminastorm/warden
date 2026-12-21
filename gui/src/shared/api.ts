/**
 * The contract between Warden's window (the renderer), its bridge (Electron's main process
 * and preload) and Warden itself. Frozen for the GUI wave, like `src/warden/models.py`: a
 * chunk that needs it changed stops and reports the change it needs.
 *
 * The shapes mirror what Warden already sends:
 * - the daemon's control-socket replies (`src/warden/daemon.py`: `status`, `start`, `end`,
 *   `open_override`, `override_say`, `override_fallback`, `close_override`) and the new
 *   `apps` command (Chunk 19);
 * - `warden profile TASK DURATION --json` (Chunk 19);
 * - `warden summary --json` and `warden explain --json` (`src/warden/summary.py`,
 *   `src/warden/explain.py`);
 * - `evals/candidates.jsonl` and `warden-eval label` / `warden-eval accept --json` (Chunk 21);
 * - the study notebook (`notebook`, `notebook_apply`: `src/warden/notebook.py`) and the dev
 *   suite (`dev_*`: `src/warden/dev.py`, the daemon's `_dev_command`).
 *
 * Times are Unix seconds (floats), as the daemon sends them. Text that came from the
 * desktop (app names, window titles, domains, reasons) is untrusted: render it as text,
 * never as HTML.
 */

// --- results ----------------------------------------------------------------------------

/** Every bridge call resolves to one of these; none rejects. */
export type Result<T> =
  | { ok: true; value: T }
  | {
      ok: false;
      /** One plain sentence for the user, e.g. "Warden isn't running". */
      error: string;
      /** True when no daemon answered on the control socket. */
      notRunning: boolean;
    };

// --- status (`{"cmd": "status"}`) -------------------------------------------------------

export type ModelState = "unknown" | "ok" | "fallback" | "unavailable";

/** The model's last failure (`llm/health.py` `Failure`), kept across sessions for doctor. */
export interface ModelFailure {
  at: number;
  backend: string;
  cause: string;
  reason: string;
}

export interface ModelHealth {
  state: ModelState;
  since: number | null;
  backend: string;
  fallback: string | null;
  cause: string | null;
  /** A fixed phrase ("out of usage", "not logged in", ...), never the raw error. */
  reason: string | null;
  last_failure: ModelFailure | null;
}

export type BlockedStatus = "frozen" | "off-task" | "struck";

/** An app or site an override pass may be asked for. */
export interface BlockedApp {
  key: string;
  name: string;
  status: BlockedStatus;
  strikes: number;
}

export interface PassInForce {
  key: string;
  name: string;
  until: number;
}

export interface FocusedApp {
  app_id: string;
  name: string;
  title: string | null;
}

export interface SessionStatus {
  id: string;
  /** A test session from the dev suite; false (or absent, from an older daemon): a lesson. */
  test?: boolean;
  task: string;
  minutes: number;
  started_at: number;
  ends_at: number;
  /** Stands still during a break. */
  remaining_s: number;
  /** When the break ends on its own; null (or absent, from an older daemon) while watching. */
  paused_until?: number | null;
  /** Breaks taken, and allowed (one per 30 min of the planned length). Absent from an older
   * daemon. */
  pauses_used?: number;
  pauses_max?: number;
  pause_minutes?: number;
  focus_adapter: string | null;
  /** How many apps are running, or null before the first sense. */
  apps: number | null;
  focused: FocusedApp | null;
  triggers: number;
  offtask: string[];
  frozen: string[];
  strikes: Record<string, number>;
  overrides_used: number;
  overrides_max: number;
  overrides_left: number;
  sensed_at: number | null;
  watching_since: number | null;
  /** Display name per app id or domain. */
  names: Record<string, string>;
  blocked: BlockedApp[];
  passes: PassInForce[];
}

export interface Status {
  pid: number;
  now: number;
  dry_run: boolean;
  tick_s: number;
  focus_adapter: string | null;
  browser: { listening: boolean; connected: number };
  model: ModelHealth;
  /** The break rule: `minutes` per break, one per `every_minutes` of a session. Absent from
   * an older daemon. */
  pauses?: PauseRule;
  session: SessionStatus | null;
}

export interface PauseRule {
  minutes: number;
  every_minutes: number;
}

// --- apps (`{"cmd": "apps"}`, new in Chunk 19) -----------------------------------------

export type VerdictValue = "on" | "off" | "unsure";
export type VerdictSource = "rule" | "profile" | "memory" | "agent" | "user";
export type Rung = "notify" | "warn" | "freeze" | "close";

/** One row of the app table: what Warden sees and what it made of it. */
export interface AppRow {
  /** The app id, or the domain for a site. */
  key: string;
  kind: "app" | "site";
  name: string;
  focused: boolean;
  /** The window or tab title as the daemon holds it (redacted). */
  title: string | null;
  cpu_pct: number | null;
  gpu_pct: number | null;
  rss_mb: number | null;
  is_game_likely: boolean;
  /** The verdict in force, or null when it hasn't been judged yet. */
  verdict: VerdictValue | null;
  source: VerdictSource | null;
  reason: string | null;
  offtask_since: number | null;
  strikes: number;
  /** The highest rung sent in its open off-task episode. */
  rung: Rung | null;
  frozen: boolean;
  /** When its override pass ends, if one is in force. */
  pass_until: number | null;
}

export interface AppsReply {
  /** When the table was sensed; null with no session or before the first sense. */
  sensed_at: number | null;
  /** Empty with no session. */
  apps: AppRow[];
}

// --- start and end ----------------------------------------------------------------------

/** The editable part of a task profile, as `start` takes it. */
export interface ProfileLists {
  allowed_apps: string[];
  allowed_domains: string[];
  keywords: string[];
  forbidden: string[];
}

export interface TaskProfile extends ProfileLists {
  task: string;
  minutes: number;
}

/** `warden profile TASK DURATION --json` (new in Chunk 19). */
export interface CompiledProfile {
  profile: TaskProfile;
  /** False when the model couldn't be asked: the profile is then empty (fail open). */
  compiled: boolean;
  /** Why it couldn't be compiled, in one line; null when it was. */
  error: string | null;
}

export interface EndReply {
  /** False when there was no session to end. */
  stopped: boolean;
  status: Status;
}

// --- overrides --------------------------------------------------------------------------

export interface OverrideOpened {
  /** The conversation's id: pass it to overrideSay / overrideFallback / overrideClose. */
  id: string;
  app: { key: string; name: string; status: BlockedStatus };
  overrides_left: number;
  overrides_max: number;
  max_minutes: number;
  max_turns: number;
  fallback_minutes: number;
  say_timeout_s: number;
}

export type DecisionKind = "grant" | "deny" | "end_session";

export interface OverrideDecision {
  action: DecisionKind;
  minutes: number | null;
  reason: string;
}

export interface PassGranted {
  key: string;
  minutes: number;
  until: number;
}

/** What the daemon did with a decision: present once a decision was applied. */
export interface Applied {
  applied?: boolean;
  /** Why a grant wasn't applied. */
  why?: string;
  pass?: PassGranted;
  overrides_left?: number;
}

export interface OverrideReply extends Applied {
  /** The desk's words for the user; may be empty. */
  text: string;
  turn: number;
  /** Nothing more to say: decided, out of turns, or failed. */
  over: boolean;
  /** Why the model gave no usable answer; null when it did. */
  failed: string | null;
  unreachable: boolean;
  /** Minutes of the pass the user may take when the model failed; 0 when none is offered. */
  fallback: number;
  /**
   * The decision, when one was made. On "end_session" the daemon does not end the session
   * itself: the client calls `end(decision.reason)`, as `warden override` does.
   */
  decision: OverrideDecision | null;
}

export interface OverrideFallbackReply extends Applied {
  decision: OverrideDecision;
}

// --- history (`warden summary --json`) ------------------------------------------------

export interface TimeSplit {
  on_s: number;
  off_s: number;
  pass_s: number;
  unknown_s: number;
}

export interface Distraction {
  name: string;
  keys: string[];
  off_s: number;
  episodes: number;
}

export interface ActionCount {
  kind: string;
  count: number;
  /** How many of them were only logged (dry run). */
  dry_run: number;
}

export interface OverrideItem {
  ts: number;
  session_id: string;
  key: string | null;
  name: string | null;
  decision: string;
  minutes: number | null;
  reason: string;
}

export interface Overrides {
  asked: number;
  granted: number;
  denied: number;
  minutes: number;
  used: number;
  allowed: number;
  items: OverrideItem[];
}

export interface Wakes {
  count: number;
  failed: number;
  p50_s: number | null;
  errors: string[];
}

export interface SessionSummary {
  session_id: string;
  task: string;
  started_at: number;
  ends_at: number;
  ended_at: number | null;
  end: number;
  running: boolean;
  planned_s: number;
  actual_s: number;
  ended_early: boolean;
  early_s: number;
  end_reason: string | null;
  method: "focus" | "running";
  time: TimeSplit;
  distractions: Distraction[];
  actions: ActionCount[];
  overrides: Overrides;
  wakes: Wakes;
}

export interface Totals {
  sessions: number;
  planned_s: number;
  actual_s: number;
  time: TimeSplit;
  distractions: Distraction[];
  actions: ActionCount[];
  overrides: Overrides;
  wakes: Wakes;
}

export interface DaySummary {
  date: string | null;
  sessions: SessionSummary[];
  total: Totals;
}

// --- history (`warden explain --json`) ------------------------------------------------

export type JsonValue =
  string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue };

export interface SessionInfo {
  session_id: string;
  task: string;
  started_at: number;
  ends_at: number;
  ended_at: number | null;
  running: boolean;
}

export interface ToolCall {
  name: string;
  args: Record<string, JsonValue>;
  result: string;
}

export interface WakeInfo {
  ts: number;
  prompt_version: string;
  latency_s: number;
  calls: ToolCall[];
  action: string | null;
  action_key: string | null;
  action_name: string | null;
  message: string | null;
  /** Why it stopped early; then nothing it decided was used. */
  error: string | null;
}

export interface SessionEntry {
  ts: number;
  session_id: string;
  kind: "session_start" | "session_end";
  task: string;
  minutes: number;
  early_s: number | null;
  reason: string | null;
}

export interface TriggerEntry {
  ts: number;
  session_id: string;
  kind: "trigger";
  trigger: string;
  key: string | null;
  name: string | null;
  detail: Record<string, JsonValue>;
  wake: WakeInfo | null;
}

export interface VerdictEntry {
  ts: number;
  session_id: string;
  kind: "verdict";
  key: string;
  name: string;
  verdict: string;
  source: string;
  reason: string;
  scope: string;
}

export interface ActionEntry {
  ts: number;
  session_id: string;
  kind: "action";
  action: string;
  key: string | null;
  name: string | null;
  message: string | null;
  dry_run: boolean;
  ok: boolean | null;
  detail: string | null;
}

export interface OverrideEntry {
  ts: number;
  session_id: string;
  kind: "override";
  decision: string;
  key: string | null;
  name: string | null;
  minutes: number | null;
  reason: string;
}

export type Entry = SessionEntry | TriggerEntry | VerdictEntry | ActionEntry | OverrideEntry;

export interface Origin {
  key: string;
  name: string;
  session_id: string;
  ts: number;
  verdict: string;
  source: string;
  reason: string;
}

export interface LadderStep {
  ts: number;
  action: string;
  dry_run: boolean;
}

export interface Ladder {
  key: string;
  name: string;
  session_id: string;
  steps: LadderStep[];
}

export interface FocusInfo {
  ts: number;
  key: string;
  name: string;
  app: string;
  title: string | null;
  domain: string | null;
  verdict: Origin | null;
}

export interface Explanation {
  at: number | null;
  since: number;
  until: number;
  app: string | null;
  session: SessionInfo | null;
  focus: FocusInfo | null;
  entries: Entry[];
  origins: Origin[];
  ladders: Ladder[];
  before: Entry | null;
  after: Entry | null;
}

// --- labelling (`evals/candidates.jsonl`) ---------------------------------------------

export type Label = "on" | "off";

export interface CandidateApp {
  name: string;
  app_id?: string | null;
  title?: string | null;
  cpu_pct?: number;
  gpu_pct?: number | null;
  rss_mb?: number;
  running_s?: number;
  is_game_likely?: boolean;
  game_markers?: string[];
  focused?: boolean;
  own_scope?: boolean;
}

export interface CandidateTab {
  domain: string;
  path?: string;
  title?: string;
}

/** One line of `evals/candidates.jsonl`: exactly one of `app` or `tab`. */
export interface Candidate {
  id: string;
  task: string;
  minutes?: number;
  profile?: ProfileLists | null;
  app?: CandidateApp | null;
  tab?: CandidateTab | null;
  others?: CandidateApp[];
  trigger?: "new_app" | "spike" | "session_start" | "tab_change" | null;
  label: Label | null;
  source: string;
  note?: string;
}

export interface AcceptReply {
  /** Labelled candidates moved into `evals/judge.jsonl`. */
  moved: number;
  /** Candidates left unlabelled. */
  left: number;
}

// --- the study notebook (`notebook`, `notebook_apply`) ------------------------------------

/** The highlighter colours a subject can take. */
export const INKS = ["yellow", "mint", "pink", "blue", "lavender", "peach"] as const;
export type Ink = (typeof INKS)[number];

export interface Subject {
  id: string;
  name: string;
  ink: Ink;
}

export interface Task {
  id: string;
  title: string;
  subjectId: string | null;
  /** YYYY-MM-DD, or null with no due date. */
  due: string | null;
  done: boolean;
}

/** One stretch of studying: with Warden (`warden` is its session id) or without. */
export interface StudyLog {
  id: string;
  subjectId: string | null;
  task: string;
  start: number;
  plannedS: number;
  /** How long it lasted; null while it is still open. */
  seconds: number | null;
  warden: string | null;
}

export interface StudyData {
  subjects: Subject[];
  tasks: Task[];
  log: StudyLog[];
  goalMinutes: number;
}

/** One change to the notebook. Each is idempotent, so a queued one may be sent again. */
export type StudyOp =
  | { op: "put_subject"; subject: Subject }
  | { op: "put_task"; task: Task }
  | { op: "put_log"; entry: StudyLog }
  | { op: "del_subject" | "del_task" | "del_log"; id: string }
  | { op: "goal"; minutes: number };

/** At most this many operations in one `notebookApply` (notebook.MAX_OPS). */
export const MAX_OPS = 200;

// --- the dev suite (`dev_*`) -----------------------------------------------------------------

/** The model test sessions run on: the config's, the replay cassettes, or none at all. */
export type DevModel = "configured" | "replay" | "none";

export interface DevState {
  /** The config file's `dry_run`: what every lesson runs on. */
  config_dry_run: boolean;
  /** Test sessions' own dry run; null: the config's. */
  dry_run: boolean | null;
  model: DevModel;
  test_session: boolean;
  /** Whether actions are only logged right now. */
  effective_dry_run: boolean;
}

export interface DevSettings {
  dry_run?: boolean | null;
  model?: DevModel;
}

export interface DevUnlocked {
  token: string;
  dev: DevState;
}

// --- the bridge -------------------------------------------------------------------------

/**
 * What the preload exposes as `window.warden`. Every method relays to the daemon or runs
 * a `warden` / `warden-eval` command: the window decides nothing itself, so the daemon's
 * limits (pass length, overrides per session, "end with a reason") hold whatever it sends.
 */
export interface WardenApi {
  status(): Promise<Result<Status>>;
  apps(): Promise<Result<AppsReply>>;
  /** `profile` null: start with an empty profile, as `warden start --no-profile`. */
  start(task: string, minutes: number, profile: ProfileLists | null): Promise<Result<Status>>;
  /** `reason` may be "" (skipped), as at `warden end`'s prompt. */
  end(reason: string): Promise<Result<EndReply>>;
  /** One of the session's breaks: Warden thaws what it froze and watches nothing for
   * `pause_minutes`; the end moves out to match. The daemon refuses when none are left. */
  pause(): Promise<Result<Status>>;
  /** Ends a break early; `resumed` false when nothing was paused. */
  resume(): Promise<Result<{ resumed: boolean; status: Status }>>;
  /** Asks the model: takes seconds, and fails open to an empty profile. */
  compileProfile(task: string, minutes: number): Promise<Result<CompiledProfile>>;
  overrideOpen(key: string): Promise<Result<OverrideOpened>>;
  /** Waits up to the conversation's `say_timeout_s` (the bridge remembers it per id). */
  overrideSay(id: string, text: string): Promise<Result<OverrideReply>>;
  overrideFallback(id: string): Promise<Result<OverrideFallbackReply>>;
  overrideClose(id: string): Promise<Result<{ closed: boolean }>>;
  /** `date` is YYYY-MM-DD. */
  summary(date: string): Promise<Result<DaySummary>>;
  /** `date` YYYY-MM-DD, `time` HH:MM or HH:MM:SS (local), `windowS` 1..3600. */
  explain(date: string, time: string, windowS: number): Promise<Result<Explanation>>;
  candidates(): Promise<Result<Candidate[]>>;
  /** `label` null clears it. */
  label(id: string, label: Label | null): Promise<Result<null>>;
  acceptLabels(): Promise<Result<AcceptReply>>;
  notebook(): Promise<Result<StudyData>>;
  /** At most MAX_OPS operations, applied all or none. */
  notebookApply(ops: StudyOp[]): Promise<Result<{ applied: number }>>;
  /** The daemon checks the password; refused while a lesson runs. */
  devUnlock(password: string): Promise<Result<DevUnlocked>>;
  devLock(token: string): Promise<Result<null>>;
  devState(token: string): Promise<Result<DevState>>;
  devSet(token: string, settings: DevSettings): Promise<Result<DevState>>;
  /** Starts a test session (empty profile), which the dev settings apply to. */
  devStart(token: string, task: string, minutes: number): Promise<Result<DevState>>;
  /** A pass in the test session, counting against no override. */
  devPass(token: string, key: string, minutes: number): Promise<Result<DevState>>;
  devVerdict(token: string, key: string, verdict: VerdictValue): Promise<Result<DevState>>;
  /** That rung's action now, through the actuators, honouring dry run. */
  devRung(token: string, key: string, rung: Rung): Promise<Result<DevState>>;
}

/** The IPC channel per method: `warden:<method>`. */
export const METHODS = [
  "status",
  "apps",
  "start",
  "end",
  "pause",
  "resume",
  "compileProfile",
  "overrideOpen",
  "overrideSay",
  "overrideFallback",
  "overrideClose",
  "summary",
  "explain",
  "candidates",
  "label",
  "acceptLabels",
  "notebook",
  "notebookApply",
  "devUnlock",
  "devLock",
  "devState",
  "devSet",
  "devStart",
  "devPass",
  "devVerdict",
  "devRung",
] as const satisfies readonly (keyof WardenApi)[];

export type Method = (typeof METHODS)[number];

export const channel = (method: Method): string => `warden:${method}`;

/** Fails to compile when a WardenApi method has no channel. */
export const EVERY_METHOD_HAS_A_CHANNEL: [Exclude<keyof WardenApi, Method>] extends [never]
  ? true
  : never = true;
