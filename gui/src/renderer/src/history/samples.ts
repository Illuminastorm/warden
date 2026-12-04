/**
 * Sample replies for the history screens' tests, in the shapes `warden summary --json`,
 * `warden explain --json` and `evals/candidates.jsonl` give. Times are local, so the
 * tests read the same in any time zone.
 */
import type {
  Candidate,
  DaySummary,
  Entry,
  Explanation,
  Origin,
  SessionSummary,
  WakeInfo,
} from "../../../shared/api";

/** 2026-12-03 at a local time. */
export function at(h: number, m: number, s = 0): number {
  return new Date(2026, 11, 3, h, m, s).getTime() / 1000;
}

export const A = "3c9e5a10b7d24f6e8a1c0d2e3f4a5b6c";
export const B = "8d1f2a3b4c5d4e6f9a0b1c2d3e4f5a6b";
export const HOLLOW = "app-hollow-peak-4411.scope";
export const RACER = "app-pixel-racer-5120.scope";
export const VIDEOS = "videos.example.com";

const NO_WAKES = { count: 0, failed: 0, p50_s: null, errors: [] };
const NO_OVERRIDES = {
  asked: 0,
  granted: 0,
  denied: 0,
  minutes: 0,
  used: 0,
  allowed: 3,
  items: [],
};

export function sampleSession(over: Partial<SessionSummary> = {}): SessionSummary {
  return {
    session_id: A,
    task: "statistics homework",
    started_at: at(9, 30),
    ends_at: at(10, 15),
    ended_at: at(10, 12, 5),
    end: at(10, 12, 5),
    running: false,
    planned_s: 2700,
    actual_s: 2525,
    ended_early: true,
    early_s: 175,
    end_reason: "finished the problem set",
    method: "focus",
    time: { on_s: 1862, off_s: 541, pass_s: 240, unknown_s: 122 },
    distractions: [
      { name: "Hollow Peak", keys: [HOLLOW], off_s: 301, episodes: 2 },
      { name: VIDEOS, keys: [VIDEOS], off_s: 240, episodes: 1 },
    ],
    actions: [
      { kind: "notify", count: 3, dry_run: 3 },
      { kind: "warn", count: 1, dry_run: 1 },
    ],
    overrides: {
      asked: 2,
      granted: 1,
      denied: 1,
      minutes: 5,
      used: 1,
      allowed: 3,
      items: [
        {
          ts: at(9, 51, 12),
          session_id: A,
          key: VIDEOS,
          name: VIDEOS,
          decision: "grant",
          minutes: 5,
          reason: "a lecture on regression for question 4",
        },
        {
          ts: at(10, 2, 40),
          session_id: A,
          key: HOLLOW,
          name: "Hollow Peak",
          decision: "deny",
          minutes: null,
          reason: "a game does not help with the homework",
        },
      ],
    },
    wakes: { count: 9, failed: 1, p50_s: 3.8, errors: ["timed out after 30 s"] },
    ...over,
  };
}

export function sampleDay(): DaySummary {
  const second = sampleSession({
    session_id: B,
    task: "read chapter 4",
    started_at: at(14, 0),
    ends_at: at(14, 30),
    ended_at: at(14, 30),
    end: at(14, 30),
    planned_s: 1800,
    actual_s: 1800,
    ended_early: false,
    early_s: 0,
    end_reason: null,
    method: "running",
    time: { on_s: 1560, off_s: 180, pass_s: 0, unknown_s: 60 },
    distractions: [
      { name: "telegram-desktop", keys: ["app-telegram-2290.scope"], off_s: 180, episodes: 1 },
    ],
    actions: [{ kind: "notify", count: 2, dry_run: 1 }],
    overrides: NO_OVERRIDES,
    wakes: { count: 3, failed: 0, p50_s: 2.9, errors: [] },
  });
  const first = sampleSession();
  return {
    date: "2026-12-03",
    sessions: [first, second],
    total: {
      sessions: 2,
      planned_s: 4500,
      actual_s: 4325,
      time: { on_s: 3422, off_s: 721, pass_s: 240, unknown_s: 182 },
      distractions: [...first.distractions, ...second.distractions],
      actions: [
        { kind: "notify", count: 5, dry_run: 4 },
        { kind: "warn", count: 1, dry_run: 1 },
      ],
      overrides: { ...first.overrides, allowed: 6, items: [] },
      wakes: { count: 12, failed: 1, p50_s: 3.4, errors: ["timed out after 30 s"] },
    },
  };
}

export function emptyDay(date = "2026-12-04"): DaySummary {
  return {
    date,
    sessions: [],
    total: {
      sessions: 0,
      planned_s: 0,
      actual_s: 0,
      time: { on_s: 0, off_s: 0, pass_s: 0, unknown_s: 0 },
      distractions: [],
      actions: [],
      overrides: { ...NO_OVERRIDES, allowed: 0 },
      wakes: NO_WAKES,
    },
  };
}

export const HOLLOW_ORIGIN: Origin = {
  key: HOLLOW,
  name: "Hollow Peak",
  session_id: A,
  ts: at(9, 58, 5),
  verdict: "off",
  source: "agent",
  reason: "a game; the task is statistics homework",
};

export const RACER_WAKE: WakeInfo = {
  ts: at(10, 4, 31),
  prompt_version: "warden-v2",
  latency_s: 3.8,
  calls: [
    {
      name: "inspect_app",
      args: { app_id: RACER },
      result: '{"name": "Pixel Racer", "cpu_pct": 64.8}',
    },
    {
      name: "remember_verdict",
      args: { app_id: RACER, verdict: "off", reason: "a game" },
      result: "recorded: off",
    },
    {
      name: "notify",
      args: { app_id: RACER, message: "Back to the homework." },
      result: "recorded: the ladder will use this wording",
    },
  ],
  action: "notify",
  action_key: RACER,
  action_name: "Pixel Racer",
  message: "Back to the homework.",
  error: null,
};

/** One entry of each kind, in time order. */
export function everyKind(): Entry[] {
  return [
    {
      ts: at(10, 3, 33),
      session_id: A,
      kind: "session_start",
      task: "statistics homework",
      minutes: 45,
      early_s: null,
      reason: null,
    },
    {
      ts: at(10, 3, 35),
      session_id: A,
      kind: "trigger",
      trigger: "session_start",
      key: null,
      name: null,
      detail: { apps: 9 },
      wake: null,
    },
    {
      ts: at(10, 3, 40),
      session_id: A,
      kind: "trigger",
      trigger: "focus_change",
      key: HOLLOW,
      name: "Hollow Peak",
      detail: {},
      wake: null,
    },
    {
      ts: at(10, 3, 45),
      session_id: A,
      kind: "trigger",
      trigger: "focus_change",
      key: null,
      name: null,
      detail: {},
      wake: null,
    },
    {
      ts: at(10, 3, 50),
      session_id: A,
      kind: "trigger",
      trigger: "spike",
      key: HOLLOW,
      name: "Hollow Peak",
      detail: { resource: "gpu" },
      wake: null,
    },
    {
      ts: at(10, 4, 10),
      session_id: A,
      kind: "trigger",
      trigger: "tab_change",
      key: "forum.example.net",
      name: "forum.example.net",
      detail: {},
      wake: {
        ts: at(10, 4, 10),
        prompt_version: "warden-v2",
        latency_s: 30,
        calls: [{ name: "get_browser_tab", args: {}, result: '{"domain": "forum.example.net"}' }],
        action: null,
        action_key: null,
        action_name: null,
        message: null,
        error: "timed out after 30 s",
      },
    },
    {
      ts: at(10, 4, 31),
      session_id: A,
      kind: "trigger",
      trigger: "new_app",
      key: RACER,
      name: "Pixel Racer",
      detail: { game_likely: true, markers: ["proton"] },
      wake: RACER_WAKE,
    },
    {
      ts: at(10, 4, 31),
      session_id: A,
      kind: "verdict",
      key: RACER,
      name: "Pixel Racer",
      verdict: "off",
      source: "agent",
      reason: "a game; the task is statistics homework",
      scope: "session",
    },
    {
      ts: at(10, 4, 51),
      session_id: A,
      kind: "action",
      action: "notify",
      key: RACER,
      name: "Pixel Racer",
      message: "Back to the homework.",
      dry_run: true,
      ok: null,
      detail: null,
    },
    {
      ts: at(10, 5, 0),
      session_id: A,
      kind: "action",
      action: "freeze",
      key: HOLLOW,
      name: "Hollow Peak",
      message: null,
      dry_run: false,
      ok: false,
      detail: "the app is protected",
    },
    {
      ts: at(10, 5, 2),
      session_id: A,
      kind: "trigger",
      trigger: "pass_expired",
      key: VIDEOS,
      name: VIDEOS,
      detail: {},
      wake: null,
    },
    {
      ts: at(10, 5, 4),
      session_id: A,
      kind: "trigger",
      trigger: "periodic",
      key: null,
      name: null,
      detail: {},
      wake: null,
    },
    {
      ts: at(10, 5, 10),
      session_id: A,
      kind: "override",
      decision: "grant",
      key: VIDEOS,
      name: VIDEOS,
      minutes: 5,
      reason: "a lecture for question 4",
    },
    {
      ts: at(10, 5, 20),
      session_id: A,
      kind: "override",
      decision: "deny",
      key: HOLLOW,
      name: "Hollow Peak",
      minutes: null,
      reason: "a game does not help",
    },
    {
      ts: at(10, 5, 30),
      session_id: A,
      kind: "session_end",
      task: "statistics homework",
      minutes: 45,
      early_s: 175,
      reason: "finished the problem set",
    },
  ];
}

export function sampleExplanation(over: Partial<Explanation> = {}): Explanation {
  return {
    at: at(10, 4, 31),
    since: at(10, 3, 31),
    until: at(10, 5, 31),
    app: null,
    session: {
      session_id: A,
      task: "statistics homework",
      started_at: at(9, 30),
      ends_at: at(10, 15),
      ended_at: at(10, 12, 5),
      running: false,
    },
    focus: {
      ts: at(10, 4, 25),
      key: HOLLOW,
      name: "Hollow Peak",
      app: "Hollow Peak",
      title: "Hollow Peak",
      domain: null,
      verdict: HOLLOW_ORIGIN,
    },
    entries: everyKind(),
    origins: [HOLLOW_ORIGIN],
    ladders: [
      {
        key: HOLLOW,
        name: "Hollow Peak",
        session_id: A,
        steps: [
          { ts: at(9, 58, 25), action: "notify", dry_run: true },
          { ts: at(10, 3, 40), action: "warn", dry_run: true },
        ],
      },
    ],
    before: null,
    after: null,
    ...over,
  };
}

export function sampleCandidates(): Candidate[] {
  return [
    {
      id: "hollow-peak-1a2b3c4d",
      task: "statistics homework",
      profile: {
        allowed_apps: ["zathura"],
        allowed_domains: [],
        keywords: ["regression"],
        forbidden: ["games"],
      },
      app: {
        name: "Hollow Peak",
        title: "Hollow Peak",
        cpu_pct: 91.2,
        gpu_pct: 78.5,
        rss_mb: 2310,
        running_s: 420,
        is_game_likely: true,
        game_markers: ["proton"],
        focused: true,
      },
      label: "off",
      source: "db:3c9e5a10",
    },
    {
      id: "videos-example-com-5e6f7a8b",
      task: "statistics homework",
      tab: { domain: VIDEOS, path: "/watch", title: "Regression in ten minutes" },
      label: null,
      source: "db:3c9e5a10",
      note: "a lecture, or not",
    },
    {
      id: "zathura-9c0d1e2f",
      task: "read chapter 4",
      minutes: 30,
      app: { name: "zathura", title: "chapter4.pdf", cpu_pct: 0.8 },
      trigger: "session_start",
      label: null,
      source: "recording:reading",
    },
  ];
}
