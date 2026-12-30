import { describe, expect, it } from "vitest";

import { runStatus } from "./run-status";

describe("runStatus", () => {
  it.each([
    ["awaiting_approval", "Needs approval", "amber"],
    ["approved", "Approved", "green"],
    ["completed", "Completed", "green"],
    ["rejected", "Rejected", "red"],
    ["expired", "Expired", "grey"]
  ])("%s reads %s in %s", (status, label, tone) => {
    expect(runStatus(status)).toEqual({ label, tone });
  });

  it("humanises a status it does not know, in neutral", () => {
    expect(runStatus("waiting_for_tool")).toEqual({ label: "Waiting for tool", tone: "neutral" });
    expect(runStatus("")).toEqual({ label: "Unknown", tone: "neutral" });
  });
});
