import { describe, expect, it } from "vitest";

import { parseCidrLines, parseDuration, splitDuration } from "./schedule";

describe("schedule helpers", () => {
  it("splits durations into the largest whole unit", () => {
    expect(splitDuration(0)).toEqual({ amount: "0", unit: 1 });
    expect(splitDuration(300)).toEqual({ amount: "5", unit: 60 });
    expect(splitDuration(7200)).toEqual({ amount: "2", unit: 3600 });
    expect(splitDuration(172800)).toEqual({ amount: "2", unit: 86400 });
    expect(splitDuration(90)).toEqual({ amount: "90", unit: 1 });
    expect(splitDuration(3601)).toEqual({ amount: "3601", unit: 1 });
  });

  it("validates duration bounds", () => {
    expect(
      parseDuration("5", 60, { minSeconds: 10, maxSeconds: 2592000, label: "Interval" }),
    ).toEqual({ seconds: 300, error: null });
    expect(
      parseDuration("0", 1, { minSeconds: 10, maxSeconds: 2592000, label: "Interval" }).error,
    ).toBe("Interval must be at least 10 seconds.");
    expect(
      parseDuration("1.5", 60, { minSeconds: 10, maxSeconds: 2592000, label: "Interval" }).error,
    ).toBe("Interval must be a whole, non-negative number.");
    expect(
      parseDuration("", 60, { minSeconds: 10, maxSeconds: 2592000, label: "Interval" }).error,
    ).toBe("Interval is required.");
    expect(
      parseDuration("31", 86400, { minSeconds: 10, maxSeconds: 2592000, label: "Interval" }).error,
    ).toBe("Interval must be at most 30 days.");
  });

  it("parses CIDR textarea lines", () => {
    expect(parseCidrLines(" 203.0.113.0/24 \n\n2001:db8::/32\r\n")).toEqual([
      "203.0.113.0/24",
      "2001:db8::/32",
    ]);
    expect(parseCidrLines("   \n")).toEqual([]);
  });
});
