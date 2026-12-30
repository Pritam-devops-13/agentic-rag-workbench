import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { PromptDetail as Detail, PromptVersion } from "@/lib/types";

import { PromptDetail } from "./prompt-detail";

vi.mock("@/lib/api", () => ({ apiRequest: vi.fn() }));

const version = (n: number, template: string, over: Partial<PromptVersion> = {}): PromptVersion => ({ version: n, label: `v${n}`, production: false, staging: false, description: `Notes ${n}`, template, variables: [...template.matchAll(/\{\{ (\w+) \}\}/g)].map((m) => m[1]), ...over });
const OWN: Detail = {
  name: "summary", description: "Summaries", version: 2, label: "v2", variables: ["text"], source: "organization", template: "Summarize {{ text }}.", editable: true,
  versions: [version(1, "Old {{ text }}"), version(2, "Summarize {{ text }}.", { production: true }), version(3, "Briefly summarize {{ text }}.\nBe short.", { staging: true })]
};
const PLATFORM: Detail = { ...OWN, name: "qa", source: "platform", editable: false };

afterEach(cleanup);

function detail(over: Partial<React.ComponentProps<typeof PromptDetail>> = {}) {
  const fns = { onShow: vi.fn(), onNewVersion: vi.fn(), onCustomize: vi.fn(), onDelete: vi.fn(), onPromote: vi.fn() };
  render(<PromptDetail detail={OWN} canManage busy={false} shown={null} {...fns} {...over} />);
  return fns;
}

describe("PromptDetail", () => {
  it("shows what the template is, where it comes from, and its live text with its variables", () => {
    detail();
    expect(screen.getByRole("heading", { name: "summary" })).toBeInTheDocument();
    expect(screen.getByText("Live v2")).toBeInTheDocument();
    expect(screen.getByText("Your organization")).toBeInTheDocument();
    const viewer = screen.getByRole("region", { name: "Template text" });
    expect(within(viewer).getByRole("heading", { name: "v2 (live)" })).toBeInTheDocument();
    expect(within(viewer).getByText("Summarize {{ text }}.")).toBeInTheDocument();
    expect(within(viewer).getByText("text")).toHaveClass("prompt-var");
    expect(screen.queryByText(/Changes from the live version/)).not.toBeInTheDocument();
  });

  it("shows another version with what it changes from the live one", () => {
    detail({ shown: 3 });
    const viewer = screen.getByRole("region", { name: "Template text" });
    expect(within(viewer).getByRole("heading", { name: "v3 (staging)" })).toBeInTheDocument();
    expect(screen.getByText("Changes from the live version (v2)")).toBeInTheDocument();
    expect(screen.getByLabelText("Changes from v2 to v3")).toHaveTextContent("Removed: Summarize {{ text }}.");
    expect(screen.getByLabelText("Changes from v2 to v3")).toHaveTextContent("Added: Be short.");
  });

  it("shows the version waiting on staging when asked for it by name", () => {
    detail({ shown: "staging" });
    expect(screen.getByRole("heading", { name: "v3 (staging)" })).toBeInTheDocument();
  });

  it("goes back to the live version", () => {
    const { onShow } = detail({ shown: 1 });
    fireEvent.click(screen.getByRole("button", { name: "Show the live version" }));
    expect(onShow).toHaveBeenCalledWith(null);
  });

  it("asks to show a version from the table, and shows the live one as 'live' rather than by number", () => {
    const { onShow } = detail();
    fireEvent.click(screen.getByRole("button", { name: "View version 3" }));
    expect(onShow).toHaveBeenLastCalledWith(3);
    cleanup();
    const second = detail({ shown: 3 });
    fireEvent.click(screen.getByRole("button", { name: "View version 2" }));
    expect(second.onShow).toHaveBeenCalledWith(null);
  });

  it("gives an administrator the organization's own template to change, and a preview of the version on show", () => {
    const { onNewVersion, onPromote } = detail({ shown: 3 });
    fireEvent.click(screen.getByRole("button", { name: "New version" }));
    expect(onNewVersion).toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Promote version 3" }));
    fireEvent.click(screen.getByRole("button", { name: "Make v3 live" }));
    expect(onPromote).toHaveBeenCalledWith(3);
    expect(screen.getByRole("region", { name: "Preview summary" })).toBeInTheDocument();
  });

  it("deletes only after the template's name is typed, and can back out", () => {
    const { onDelete } = detail();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    const confirm = screen.getByRole("button", { name: "Delete template" });
    expect(confirm).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Type summary to delete it for good/), { target: { value: "summar" } });
    expect(confirm).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Type summary to delete it for good/), { target: { value: "summary" } });
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onDelete).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(screen.getByLabelText(/Type summary/)).toHaveValue("");
    fireEvent.change(screen.getByLabelText(/Type summary/), { target: { value: "summary" } });
    fireEvent.click(screen.getByRole("button", { name: "Delete template" }));
    expect(onDelete).toHaveBeenCalledTimes(1);
  });

  it("offers a platform template only to be customized, never changed or deleted, and no preview", () => {
    const { onCustomize } = detail({ detail: PLATFORM });
    expect(screen.getByText("Platform template")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Customize" }));
    expect(onCustomize).toHaveBeenCalled();
    for (const name of ["New version", "Delete", "Delete template"]) expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Preview qa" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Promote version/ })).not.toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /^View version/ }).length).toBeGreaterThan(0);
  });

  it("lets a member read every version, and offers nothing to change", () => {
    detail({ canManage: false, shown: 3 });
    expect(screen.getByLabelText("Changes from v2 to v3")).toBeInTheDocument();
    for (const name of ["New version", "Delete", "Customize"]) expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Promote|Roll back/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Preview summary" })).not.toBeInTheDocument();
  });

  it("does nothing while another change is in progress", () => {
    detail({ busy: true });
    expect(screen.getByRole("button", { name: "New version" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Delete" })).toBeDisabled();
  });

  it("shows gating chip and staged override notice linking to eval datasets", () => {
    const pending: Detail = {
      ...OWN,
      name: "qa",
      version: 1,
      label: "v1",
      gate_enabled: true,
      gate_dataset: "qa-v3",
      override_pending: true,
      versions: [version(1, "Org override {{ text }}", { staging: true })]
    };
    detail({ detail: pending });
    expect(screen.getByText("Override pending (v1)")).toBeInTheDocument();
    expect(screen.getByText("Gated: qa-v3")).toBeInTheDocument();
    expect(screen.getByText(/has not replaced the live platform template yet/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Manage eval datasets" })).toHaveAttribute("href", "/app/datasets");
    expect(screen.getByRole("heading", { name: "v1 (staging)" })).toBeInTheDocument();
  });
});
