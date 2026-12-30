import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { PromptVersion } from "@/lib/types";

import { PromptVersions } from "./prompt-versions";

const version = (n: number, over: Partial<PromptVersion> = {}): PromptVersion => ({ version: n, label: `v${n}`, production: false, staging: false, description: `Version ${n} notes`, template: `t${n}`, variables: [], ...over });
const VERSIONS = [version(1), version(2, { production: true }), version(3, { staging: true, description: "" })];

afterEach(cleanup);

function panel(over: Partial<React.ComponentProps<typeof PromptVersions>> = {}) {
  const onShow = vi.fn();
  const onPromote = vi.fn();
  render(<PromptVersions name="summary" versions={VERSIONS} shown={2} canManage busy={false} onShow={onShow} onPromote={onPromote} {...over} />);
  return { onShow, onPromote };
}
const row = (label: string) => screen.getByRole("row", { name: new RegExp(`^${label}\\b`) });

describe("PromptVersions", () => {
  it("lists the newest first and says which is live and which is waiting", () => {
    panel();
    expect(screen.getAllByRole("row").slice(1).map((item) => within(item).getByText(/^v\d$/).textContent)).toEqual(["v3", "v2", "v1"]);
    expect(within(row("v2")).getByText("Live")).toBeInTheDocument();
    expect(within(row("v3")).getByText("Staging")).toBeInTheDocument();
    expect(within(row("v1")).getByText("Earlier version")).toBeInTheDocument();
    expect(within(row("v3")).getByText("No description")).toBeInTheDocument();
  });

  it("marks the version on show, which cannot be shown again", () => {
    panel();
    expect(row("v2")).toHaveAttribute("aria-current", "true");
    expect(within(row("v2")).getByRole("button", { name: "View version 2" })).toBeDisabled();
    expect(within(row("v2")).getByRole("button", { name: "View version 2" })).toHaveTextContent("Showing");
  });

  it("shows any version when asked", () => {
    const { onShow } = panel();
    fireEvent.click(within(row("v3")).getByRole("button", { name: "View version 3" }));
    expect(onShow).toHaveBeenCalledWith(3);
  });

  it("makes a version live only after it is confirmed, and calls going back a roll back", () => {
    const { onPromote } = panel();
    fireEvent.click(screen.getByRole("button", { name: "Promote version 3" }));
    expect(onPromote).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Make v3 live" }));
    expect(onPromote).toHaveBeenCalledWith(3);
    const back = screen.getByRole("button", { name: "Roll back to version 1" });
    expect(back).toHaveTextContent("Roll back");
    fireEvent.click(back);
    fireEvent.click(screen.getByRole("button", { name: "Make v1 live" }));
    expect(onPromote).toHaveBeenLastCalledWith(1);
  });

  it("can be cancelled after asking", () => {
    const { onPromote } = panel();
    fireEvent.click(screen.getByRole("button", { name: "Promote version 3" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onPromote).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Promote version 3" })).toBeInTheDocument();
  });

  it("lets someone who may only read look at every version and change none", () => {
    panel({ canManage: false });
    expect(screen.getAllByRole("button", { name: /^View version/ })).toHaveLength(3);
    expect(screen.queryByRole("button", { name: /Promote|Roll back/ })).not.toBeInTheDocument();
  });

  it("offers no promotion for the live version, and nothing while busy", () => {
    panel({ busy: true });
    expect(within(row("v2")).queryByRole("button", { name: /Promote|Roll back/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Promote version 3" })).toBeDisabled();
  });
});
