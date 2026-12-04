import { describe, expect, it } from "vitest";
import { clock, clockSeconds, countdown, day, duration } from "./format";

describe("format", () => {
  const ts = new Date(2026, 11, 4, 9, 5, 7).getTime() / 1000; // local time

  it("gives local clock times and dates", () => {
    expect(clock(ts)).toBe("09:05");
    expect(clockSeconds(ts)).toBe("09:05:07");
    expect(day(ts)).toBe("2026-12-04");
  });

  it("gives durations in seconds, minutes, then hours", () => {
    expect(duration(0)).toBe("0 s");
    expect(duration(59.4)).toBe("59 s");
    expect(duration(60)).toBe("1 min");
    expect(duration(45 * 60 + 59)).toBe("45 min");
    expect(duration(3600 + 5 * 60)).toBe("1 h 05 min");
    expect(duration(-3)).toBe("0 s");
  });

  it("counts down in m:ss, with hours when there are any", () => {
    expect(countdown(247)).toBe("4:07");
    expect(countdown(3727)).toBe("1:02:07");
    expect(countdown(-1)).toBe("0:00");
  });
});
