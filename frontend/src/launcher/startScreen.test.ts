import { describe, expect, it } from "vitest";
import { greetingFor } from "./startScreen";

const at = (hour: number, day = 23) => new Date(2026, 11, day, hour);
const every = (phase: "offline" | "connected", now: Date, returning = false) =>
  new Set(Array.from({ length: 40 }, (_, step) => greetingFor(phase, { now, returning, roll: step / 40 })));

describe("greetingFor", () => {
  it.each([
    [5, "Good morning"], [11, "Good morning"], [12, "Good afternoon"], [17, "Good afternoon"],
    [18, "Good evening"], [22, "Good evening"], [23, "Still up?"], [4, "Still up?"],
  ])("at %i o'clock can say %s and no other time of day", (hour, line) => {
    const lines = every("offline", at(hour));
    expect(lines).toContain(line);
    const others = ["Good morning", "Good afternoon", "Good evening", "Still up?"].filter((other) => other !== line);
    for (const other of others) expect(lines).not.toContain(other);
  });

  it("offers the Agent's help only when an Agent can answer", () => {
    expect(every("connected", at(9))).toContain("How can I help?");
    expect(every("offline", at(9))).not.toContain("How can I help?");
  });

  it("welcomes back only a user with projects, and mentions the weekend only then", () => {
    expect(every("offline", at(9), true)).toContain("Welcome back");
    expect(every("offline", at(9))).not.toContain("Welcome back");
    expect(every("offline", at(9, 26))).toContain("Weekend research?");
    expect(every("offline", at(9))).not.toContain("Weekend research?");
  });

  it("says nothing until the model status is known, and stays in range at the top roll", () => {
    expect(greetingFor("checking", { now: at(9), returning: false, roll: 0 })).toBe("");
    expect(greetingFor("offline", { now: at(9), returning: false, roll: 1 })).toBeTruthy();
  });
});
