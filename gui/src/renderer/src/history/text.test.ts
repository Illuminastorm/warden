import { describe, expect, it } from "vitest";
import { at, everyKind, RACER_WAKE, sampleExplanation, sampleSession } from "./samples";
import {
  actionsText,
  appFacts,
  appText,
  clean,
  dateText,
  dayText,
  entryText,
  focusLine,
  kindText,
  ladderText,
  lengthText,
  overridesText,
  passText,
  sessionHead,
  sessionLine,
  span,
  timeText,
  triggerName,
  wakeOutcome,
  wakesText,
  wakeText,
} from "./text";

describe("clean", () => {
  it("makes one capped line with no control or bidi characters", () => {
    expect(clean("a\nb‮c\u0007d")).toBe("a b c d");
    expect(clean("  lots   of\t space ")).toBe("lots of space");
    expect(clean("abcdefghij", 5)).toBe("abcd…");
    expect(clean(null)).toBe("null");
  });
});

describe("times", () => {
  it("rounds lengths as warden summary does", () => {
    expect(span(0.2)).toBe("0 min");
    expect(span(44.6)).toBe("45 s");
    expect(span(119.3)).toBe("2 min");
    expect(span(175)).toBe("3 min");
    expect(span(3900)).toBe("1 h 05 min");
  });

  it("names days as the CLI does", () => {
    expect(dayText(at(10, 0))).toBe("Thu 3 Dec 2026");
    expect(dateText("2026-12-04")).toBe("Fri 4 Dec 2026");
  });
});

describe("explain's words", () => {
  it("words every kind of entry as warden explain does", () => {
    const lines = everyKind().map(entryText);
    expect(lines).toEqual([
      'Session started: "statistics homework" for 45 min (3c9e5a10).',
      "First look at the session: 9 apps running.",
      "Focus moved to Hollow Peak.",
      "Focus moved to no app.",
      "Hollow Peak got busy (gpu).",
      "Tab moved to forum.example.net.",
      "New app: Pixel Racer (looks like a game: proton).",
      'Verdict: Pixel Racer is off task, by the agent: "a game; the task is statistics homework"',
      'Nudged Pixel Racer: "Back to the homework." (dry run: nothing was done).',
      "Froze Hollow Peak (not done: the app is protected).",
      "The pass for videos.example.com ran out.",
      "Periodic check.",
      'Override granted: videos.example.com for 5 min. Reason: "a lecture for question 4"',
      'Override denied for Hollow Peak. Reason: "a game does not help"',
      'Session ended 3 min early (3c9e5a10). Reason: "finished the problem set"',
    ]);
    expect(everyKind().map(kindText)).toContain("Override");
    expect(appText(everyKind()[0]!)).toBe("");
    expect(appText(everyKind()[2]!)).toBe("Hollow Peak");
  });

  it("words the session, the focus and the ladder", () => {
    const x = sampleExplanation();
    expect(sessionLine(x.session!)).toBe(
      'Session: "statistics homework" (3c9e5a10), from 09:30 to 10:12, ended 3 min early.',
    );
    expect(sessionLine({ ...x.session!, running: true })).toBe(
      'Session: "statistics homework" (3c9e5a10), from 09:30, still running.',
    );
    expect(focusLine(x.focus!)).toBe(
      'In focus: Hollow Peak, window "Hollow Peak". Judged off task by the agent at 09:58:05: ' +
        '"a game; the task is statistics homework"',
    );
    expect(
      focusLine({
        ...x.focus!,
        domain: "videos.example.com",
        name: "videos.example.com",
        app: "chromium",
        verdict: null,
      }),
    ).toBe('In focus: videos.example.com in chromium, tab "Hollow Peak". No verdict yet.');
    expect(ladderText(x.ladders[0]!)).toBe("nudge 09:58:25, warning 10:03:40 (all dry run)");
    expect(
      ladderText({
        ...x.ladders[0]!,
        steps: [
          { ts: at(10, 0), action: "notify", dry_run: true },
          { ts: at(10, 1), action: "freeze", dry_run: false },
        ],
      }),
    ).toBe("nudge 10:00:00 (dry run), freeze 10:01:00");
  });

  it("words a wake and what it did", () => {
    expect(wakeText(RACER_WAKE)).toBe(
      "The agent woke (prompt warden-v2, 3.8 s) and made 3 tool calls.",
    );
    expect(wakeOutcome(RACER_WAKE)).toBe(
      'It worded the nudge for Pixel Racer: "Back to the homework."',
    );
    const failed = { ...RACER_WAKE, calls: [], error: "timed out after 30 s" };
    expect(wakeText(failed)).toBe(
      "The agent woke (prompt warden-v2, 3.8 s) and made no tool calls. It stopped early.",
    );
    expect(wakeOutcome(failed)).toBe(
      "It stopped early: timed out after 30 s. Nothing it decided was used.",
    );
  });
});

describe("summary's words", () => {
  it("words a session as warden summary does", () => {
    const s = sampleSession();
    expect(sessionHead(s)).toBe('"statistics homework" (3c9e5a10), 09:30 to 10:12');
    expect(lengthText(s)).toBe(
      'planned 45 min, took 42 min. Ended 3 min early. Reason: "finished the problem set"',
    );
    expect(timeText(s.time, s.actual_s)).toBe(
      "on task 31 min (74%), off task 9 min (21%), unknown 2 min (5%).",
    );
    expect(passText(s.time)).toBe("Of the time off task, 4 min was on an override pass.");
    expect(actionsText(s.actions)).toBe("3 nudges, 1 warning (all dry run).");
    expect(actionsText([{ kind: "notify", count: 2, dry_run: 1 }])).toBe(
      "2 nudges (1 in dry run).",
    );
    expect(actionsText([])).toBe("none.");
    expect(overridesText(s.overrides)).toBe("2 asked, 1 granted (5 min), 1 denied; 1 of 3 used.");
    expect(wakesText(s.wakes)).toBe("9 wakes, 1 failed (timed out after 30 s), median 3.8 s.");
    expect(wakesText({ count: 0, failed: 0, p50_s: null, errors: [] })).toBe("no wakes.");
  });

  it("words a session still running", () => {
    const s = sampleSession({ running: true, end: at(10, 0), actual_s: 1800 });
    expect(sessionHead(s)).toBe('"statistics homework" (3c9e5a10), from 09:30, still running');
    expect(lengthText(s)).toBe("planned 45 min, 30 min so far, 15 min left.");
  });
});

describe("labels' words", () => {
  it("lists an app's facts and names triggers", () => {
    expect(
      appFacts({
        name: "Hollow Peak",
        cpu_pct: 91.2,
        gpu_pct: null,
        rss_mb: 2310.4,
        running_s: 420,
        focused: true,
        is_game_likely: true,
        game_markers: ["proton"],
      }),
    ).toBe("CPU 91.2%, 2310 MB, running 7 min, focused, looks like a game, game markers: proton");
    expect(appFacts({ name: "x" })).toBe("");
    expect(triggerName(undefined, false)).toBe("new app");
    expect(triggerName(null, true)).toBe("tab change");
    expect(triggerName("session_start", false)).toBe("session start");
  });
});
