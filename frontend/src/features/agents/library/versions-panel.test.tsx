import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { RegistryAgentVersion } from "@/lib/types";

import { EVALUATION } from "@/lib/agent-evaluation-fixture";

import { VersionsPanel } from "./versions-panel";

const VERSIONS: RegistryAgentVersion[] = [
  { version: 1, production: false, staging: false },
  { version: 2, production: true, staging: false },
  { version: 3, production: false, staging: true }
];

afterEach(cleanup);

function panel(over: Partial<React.ComponentProps<typeof VersionsPanel>> = {}) {
  const onPromote = vi.fn();
  const onTry = vi.fn();
  render(<VersionsPanel name="billing" versions={VERSIONS} busy={false} onPromote={onPromote} onTry={onTry} {...over} />);
  return { onPromote, onTry };
}

const row = (version: number) => screen.getByRole("row", { name: new RegExp(`^v${version}\\b`) });

describe("VersionsPanel", () => {
  it("lists the newest version first and says which is live and which is waiting", () => {
    panel();
    const rows = screen.getAllByRole("row").slice(1);
    expect(rows.map((item) => within(item).getByText(/^v\d$/).textContent)).toEqual(["v3", "v2", "v1"]);
    expect(within(row(2)).getByText("Live")).toBeInTheDocument();
    expect(within(row(3)).getByText("Staging")).toBeInTheDocument();
    expect(within(row(1)).getByText("Earlier version")).toBeInTheDocument();
  });

  it("makes a version live only after it is confirmed", () => {
    const { onPromote } = panel();
    fireEvent.click(screen.getByRole("button", { name: "Promote version 3" }));
    expect(onPromote).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Make v3 live" }));
    expect(onPromote).toHaveBeenCalledWith(3);
  });

  it("calls going back to an earlier version a roll back", () => {
    const { onPromote } = panel();
    expect(screen.getByRole("button", { name: "Promote version 3" })).toHaveTextContent("Promote");
    const back = screen.getByRole("button", { name: "Roll back to version 1" });
    expect(back).toHaveTextContent("Roll back");
    fireEvent.click(back);
    fireEvent.click(screen.getByRole("button", { name: "Make v1 live" }));
    expect(onPromote).toHaveBeenCalledWith(1);
  });

  it("can be cancelled after asking", () => {
    const { onPromote } = panel();
    fireEvent.click(screen.getByRole("button", { name: "Promote version 3" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onPromote).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Promote version 3" })).toBeInTheDocument();
  });

  it("offers no promotion for the live version, but lets any version be tried", () => {
    const { onTry } = panel();
    expect(within(row(2)).queryByRole("button", { name: /Promote|Roll back/ })).not.toBeInTheDocument();
    fireEvent.click(within(row(2)).getByRole("button", { name: "Try version 2" }));
    fireEvent.click(within(row(3)).getByRole("button", { name: "Try version 3" }));
    expect(onTry.mock.calls).toEqual([[2], [3]]);
  });

  it("does nothing while another change is in progress", () => {
    panel({ busy: true });
    for (const button of screen.getAllByRole("button")) expect(button).toBeDisabled();
  });

  it("shows each version's evaluation, or that it has none", () => {
    panel({ versions: [...VERSIONS.slice(0, 2), { ...VERSIONS[2], evaluation: EVALUATION }] });
    expect(within(row(3)).getByText("0.90 (+0.20 vs v2)")).toBeInTheDocument();
    expect(within(row(2)).getByText("Not evaluated")).toBeInTheDocument();
  });

  it("marks a warning, and a score that no longer applies", () => {
    panel({ versions: [VERSIONS[0], { ...VERSIONS[1], evaluation: { ...EVALUATION, warnings: ["lower"] } }, { ...VERSIONS[2], evaluation: { ...EVALUATION, out_of_date: ["moved"] } }] });
    expect(within(row(2)).getByText(/warning/)).toBeInTheDocument();
    expect(within(row(3)).getByText(/out of date/)).toBeInTheDocument();
  });

  it("offers an evaluation only when it is allowed, and says which version is being evaluated", () => {
    panel();
    expect(screen.queryByRole("button", { name: /Evaluate version/ })).not.toBeInTheDocument();
    cleanup();
    const onEvaluate = vi.fn();
    panel({ onEvaluate, evaluating: 3 });
    fireEvent.click(within(row(1)).getByRole("button", { name: "Evaluate version 1" }));
    expect(onEvaluate).toHaveBeenCalledWith(1);
    expect(within(row(3)).getByText("Evaluating…")).toBeInTheDocument();
  });

  it("puts the evaluation, its warnings and anything out of date in front of the person confirming a promotion", () => {
    panel({ versions: [VERSIONS[0], VERSIONS[1], { ...VERSIONS[2], evaluation: { ...EVALUATION, warnings: ["The average score is 0.20 lower."], out_of_date: ["agent_step was v1 and is v2 now."] } }] });
    fireEvent.click(screen.getByRole("button", { name: "Promote version 3" }));
    const confirm = screen.getByRole("group", { name: "Confirm making version 3 live" });
    expect(within(confirm).getByText(/Evaluation: 0.90/)).toBeInTheDocument();
    expect(within(confirm).getByText("The average score is 0.20 lower.")).toBeInTheDocument();
    expect(within(confirm).getByText("agent_step was v1 and is v2 now.")).toBeInTheDocument();
    expect(within(confirm).getByRole("button", { name: "Make v3 live" })).toBeEnabled(); // a warning never blocks
  });

  it("says when the version being promoted was never evaluated, and still lets it go live", () => {
    panel();
    fireEvent.click(screen.getByRole("button", { name: "Promote version 3" }));
    const confirm = screen.getByRole("group", { name: "Confirm making version 3 live" });
    expect(within(confirm).getByText(/Not evaluated yet/)).toBeInTheDocument();
    expect(within(confirm).getByRole("button", { name: "Make v3 live" })).toBeEnabled();
  });

  it("shows on a version that went live past the gate, when and why, and nothing for other promotions", () => {
    const record = { mode: "require_eval", at: "2026-12-15T10:00:00+00:00", by: "u1", reasons: ["It has not been evaluated."] };
    panel({ versions: [
      { ...VERSIONS[0], promotion: { ...record, outcome: "passed" } },
      { ...VERSIONS[1], promotion: { ...record, outcome: "overridden", override_reason: "Needed for the launch tomorrow." } },
      { ...VERSIONS[2], promotion: { ...record, outcome: "ungated" } }
    ] });
    expect(within(row(2)).getByText("Made live past the evaluation gate on 2026-12-15: Needed for the launch tomorrow.")).toHaveAttribute("title", "By u1. It has not been evaluated.");
    expect(within(row(1)).queryByText(/past the evaluation gate/)).toBeNull();
    expect(within(row(3)).queryByText(/past the evaluation gate/)).toBeNull();
  });

  it("says 'Was made live' once an overridden version is no longer the live one", () => {
    panel({ versions: [{ ...VERSIONS[0], promotion: { outcome: "overridden", mode: "require_eval", at: "2026-12-15T10:00:00+00:00", reasons: [], override_reason: "Needed for the launch." } }, VERSIONS[1], VERSIONS[2]] });
    expect(within(row(1)).getByText(/^Was made live past the evaluation gate/)).toBeInTheDocument();
  });

  describe("when the server's evaluation gate would refuse a version", () => {
    const REFUSED = { passed: false, reasons: ["It has not been evaluated.", "Only 3 question(s) were run; at least 5 are needed."] };
    const gated = (gate: { passed: boolean; reasons: string[] } | null, evaluation = undefined as RegistryAgentVersion["evaluation"]) => [VERSIONS[0], VERSIONS[1], { ...VERSIONS[2], gate, evaluation }];
    const confirm = () => screen.getByRole("group", { name: "Confirm making version 3 live" });
    const open = () => fireEvent.click(screen.getByRole("button", { name: "Promote version 3" }));
    const reasonBox = () => screen.getByLabelText(/Why make it live anyway/);
    const goAhead = () => screen.getByRole("button", { name: "Make v3 live anyway" });

    it("says why, and keeps the button off until a reason is written", () => {
      panel({ versions: gated(REFUSED) });
      open();
      expect(within(confirm()).getByText(/does not pass this server's evaluation gate/)).toBeInTheDocument();
      expect(within(confirm()).getByText("It has not been evaluated.")).toBeInTheDocument();
      expect(within(confirm()).getByText("Only 3 question(s) were run; at least 5 are needed.")).toBeInTheDocument();
      expect(screen.queryByText(/You can still make it live/)).toBeNull(); // not true here without a reason
      expect(screen.queryByRole("button", { name: "Make v3 live" })).toBeNull();
      expect(goAhead()).toBeDisabled();
      expect(screen.getByText("At least 10 characters (0 so far).")).toBeInTheDocument();
    });

    it("sends the reason, trimmed, with the version", () => {
      const { onPromote } = panel({ versions: gated(REFUSED) });
      open();
      fireEvent.change(reasonBox(), { target: { value: "   The old version is wrong about refunds.  " } });
      expect(screen.getByText(/of 300 characters/)).toBeInTheDocument();
      expect(goAhead()).toBeEnabled();
      fireEvent.click(goAhead());
      expect(onPromote).toHaveBeenCalledWith(3, "The old version is wrong about refunds.");
    });

    it("does not take a reason made of spaces, or one that is too short", () => {
      const { onPromote } = panel({ versions: gated(REFUSED) });
      open();
      fireEvent.change(reasonBox(), { target: { value: " ".repeat(40) } });
      expect(goAhead()).toBeDisabled();
      fireEvent.change(reasonBox(), { target: { value: "too short" } });
      expect(goAhead()).toBeDisabled();
      fireEvent.click(goAhead());
      expect(onPromote).not.toHaveBeenCalled();
    });

    it("does not take a reason longer than the server does, and says so", () => {
      panel({ versions: gated(REFUSED) });
      open();
      fireEvent.change(reasonBox(), { target: { value: "x".repeat(301) } });
      expect(goAhead()).toBeDisabled();
      expect(screen.getByText("The most is 300 characters (301).")).toBeInTheDocument();
    });

    it("goes off when another change starts while the reason is being written", () => {
      const versions = gated(REFUSED);
      const { rerender } = render(<VersionsPanel name="billing" versions={versions} busy={false} onPromote={vi.fn()} onTry={vi.fn()} />);
      open();
      fireEvent.change(reasonBox(), { target: { value: "A reason that is long enough." } });
      expect(goAhead()).toBeEnabled();
      rerender(<VersionsPanel name="billing" versions={versions} busy onPromote={vi.fn()} onTry={vi.fn()} />);
      expect(goAhead()).toBeDisabled();
      expect(reasonBox()).toHaveValue("A reason that is long enough."); // what was typed is not lost
    });

    it("forgets the reason when the person backs out", () => {
      panel({ versions: gated(REFUSED) });
      open();
      fireEvent.change(reasonBox(), { target: { value: "A reason that is long enough." } });
      fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
      open();
      expect(reasonBox()).toHaveValue("");
      expect(goAhead()).toBeDisabled();
    });

    it("shows the score but leaves its notes to the gate's reasons, which already say them", () => {
      panel({ versions: gated({ passed: false, reasons: ["The evaluation is out of date: agent_step was v1 and is v2 now."] }, { ...EVALUATION, warnings: ["The average score is 0.20 lower."], out_of_date: ["agent_step was v1 and is v2 now."] }) });
      open();
      expect(within(confirm()).getByText(/Evaluation: 0.90/)).toBeInTheDocument();
      expect(within(confirm()).queryByText("The average score is 0.20 lower.")).toBeNull();
      expect(within(confirm()).getAllByText(/agent_step was v1 and is v2 now/)).toHaveLength(1);
    });

    it("opens as a row of its own under the version, not in the narrow Actions cell", () => {
      panel({ versions: gated(REFUSED) });
      open();
      const cell = confirm().closest("td");
      expect(cell).toHaveAttribute("colspan", "4"); // the reasons and the text box need the table's whole width
      expect(cell).not.toHaveClass("people-table__actions");
      expect(within(row(3)).queryByRole("button", { name: /Promote version 3|Make v3/ })).toBeNull(); // the row itself offers no second button
    });

    it("keeps the plain confirmation in the Actions cell for a version that passes", () => {
      panel({ versions: gated({ passed: true, reasons: [] }, EVALUATION) });
      open();
      expect(confirm().closest("td")).toHaveClass("people-table__actions");
    });

    it("asks for nothing when the version passes the gate", () => {
      const { onPromote } = panel({ versions: gated({ passed: true, reasons: [] }, EVALUATION) });
      open();
      expect(screen.queryByLabelText(/Why make it live anyway/)).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Make v3 live" }));
      expect(onPromote).toHaveBeenCalledWith(3);
    });

    it("does not call an older version a roll back when the server gates it, because it was never live", () => {
      panel({ versions: [{ ...VERSIONS[0], gate: { passed: false, reasons: ["It has never been live, so promoting it is not a rollback.", "It has not been evaluated."] } }, VERSIONS[1], VERSIONS[2]] });
      expect(screen.queryByRole("button", { name: "Roll back to version 1" })).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Promote version 1" }));
      expect(screen.getByText("It has never been live, so promoting it is not a rollback.")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Make v1 live anyway" })).toBeDisabled();
    });

    it("asks for nothing when there is no gate to pass (it is off, or this is a roll back)", () => {
      const { onPromote } = panel({ versions: gated(null) });
      fireEvent.click(screen.getByRole("button", { name: "Roll back to version 1" }));
      expect(screen.queryByLabelText(/Why make it live anyway/)).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Make v1 live" }));
      expect(onPromote).toHaveBeenCalledWith(1);
    });
  });
});
