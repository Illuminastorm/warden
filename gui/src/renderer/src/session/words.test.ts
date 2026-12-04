import { describe, expect, it } from "vitest";
import { clock } from "../format";
import { NOW, sampleSession, sampleStatus } from "../test/fakeApi";
import {
  blockedText,
  browserLine,
  endedLine,
  errorText,
  minutesText,
  modelLine,
  passLine,
  sentence,
  stalledFor,
  stalledLine,
} from "./words";

describe("session words", () => {
  it("words a failed call as one sentence", () => {
    expect(errorText({ ok: false, error: "anything", notRunning: true })).toBe(
      "Warden isn't running.",
    );
    expect(errorText({ ok: false, error: "no session is\nrunning", notRunning: false })).toBe(
      "No session is running.",
    );
    expect(sentence("done.")).toBe("Done.");
    expect(sentence("")).toBe("The call failed.");
  });

  it("counts minutes as warden status does", () => {
    expect(minutesText(0)).toBe("0 min");
    expect(minutesText(61)).toBe("2 min");
    expect(minutesText(2700)).toBe("45 min");
    expect(minutesText(5400)).toBe("1h30");
  });

  it("words the model's state as warden status does", () => {
    const model = sampleStatus().model;
    expect(modelLine(model)).toBe("Model: answering (Claude Code).");
    expect(modelLine({ ...model, state: "unknown" })).toBe("Model: not asked yet (Claude Code).");
    const down = { ...model, state: "unavailable" as const, reason: "Claude Code is out of usage" };
    expect(modelLine(down)).toBe(
      `Model: not answering since ${clock(model.since!)} (Claude Code is out of usage). ` +
        "Warden takes no action on apps it can't judge.",
    );
    expect(modelLine({ ...down, state: "fallback", since: null })).toBe(
      "Model: the fallback (ollama) is answering (Claude Code is out of usage).",
    );
  });

  it("words the browser extension", () => {
    expect(browserLine({ listening: true, connected: 2 })).toBe("Browser extension: connected");
    expect(browserLine({ listening: true, connected: 0 })).toBe("Browser extension: not connected");
    expect(browserLine({ listening: false, connected: 0 })).toContain("server not running");
  });

  it("notices a session that isn't being sensed", () => {
    expect(stalledFor(sampleStatus({ session: sampleSession() }))).toBeNull();
    const quiet = sampleStatus({ session: sampleSession({ sensed_at: NOW - 40 }) });
    expect(stalledFor(quiet)).toBe(40);
    expect(stalledLine(40)).toBe(
      "Not watching: nothing sensed for 40 s (see journalctl --user -u warden).",
    );
    expect(stalledFor(sampleStatus())).toBeNull();
  });

  it("words blocked apps, passes and an ended session as warden override does", () => {
    expect(blockedText({ status: "off-task", strikes: 1 })).toBe("off-task, 1 strike");
    expect(blockedText({ status: "frozen", strikes: 2 })).toBe("frozen, 2 strikes");
    expect(blockedText({ status: "struck", strikes: 0 })).toBe("struck");
    const pass = { key: "app-steam.scope", minutes: 10, until: NOW + 600 };
    expect(passLine("steam", { applied: true, pass, overrides_left: 1 })).toBe(
      `Pass: steam for 10 min, until ${clock(NOW + 600)}. 1 override left.`,
    );
    expect(passLine("steam", { applied: true, pass })).toBe(
      `Pass: steam for 10 min, until ${clock(NOW + 600)}.`,
    );
    expect(endedLine("physics worksheet", 2100)).toBe('Ended "physics worksheet" (35 min early).');
    expect(endedLine("physics worksheet", 0)).toBe('Ended "physics worksheet".');
    expect(endedLine(null, null)).toBe("The session ended.");
  });
});
