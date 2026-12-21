import { describe, expect, it } from "vitest";
import { breaksFor, breaksHint, breaksLeftLine } from "./PauseControls";
import { sampleSession } from "../test/fakeApi";

describe("breaks", () => {
  it.each([
    [20, 0],
    [30, 1],
    [45, 1],
    [90, 3],
  ])("a %i-min session gets %i", (minutes, n) => {
    expect(breaksFor(minutes)).toBe(n);
  });

  it("says what the planned length earns", () => {
    expect(breaksHint(45)).toBe("You get 1 break of 5 min (one per 30 min of study).");
    expect(breaksHint(90)).toBe("You get 3 breaks of 5 min (one per 30 min of study).");
    expect(breaksHint(20)).toBe("No breaks in a session this short (one per 30 min of study).");
    expect(breaksHint(60, { minutes: 10, every_minutes: 60 })).toBe(
      "You get 1 break of 10 min (one per 60 min of study).",
    );
  });

  it("counts what is left, and says nothing for an older daemon", () => {
    expect(breaksLeftLine(sampleSession({ pauses_used: 1, pauses_max: 3 }))).toBe(
      "2 of 3 breaks left",
    );
    expect(breaksLeftLine(sampleSession({ pauses_used: 0, pauses_max: 0 }))).toBe(
      "No breaks in this session",
    );
    expect(breaksLeftLine(sampleSession())).toBeNull();
  });
});
