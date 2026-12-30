import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WorkspaceUserProvider } from "@/hooks/use-workspace-user";
import { ApiError } from "@/lib/api";
import type { PlatformDefaults } from "@/lib/limits";
import type { OrganizationItem } from "@/lib/organizations";

import DefaultModelsPage from "./default-models-page";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const line = (id: number, before: unknown, after: unknown, name: string | null = "Pritam Prachurya") => ({ id, at: "2026-11-05T16:09:00Z", actor_id: "user_01M3QA88ZZD14605RTZK7YSYXB", actor_name: name, actor_role: "supervisor" as const, about: "organization" as const, workspace_id: null, field: "default_models", before, after });
const BASE: PlatformDefaults = {
  default_models: ["haiku"],
  available_models: ["haiku", "luna"],
  models: [
    { name: "haiku", model_id: "claude-haiku-5-5", provider: "anthropic", input_per_million_usd: 0.1, output_per_million_usd: 0.5 },
    { name: "luna", model_id: "gpt-6-luna", provider: "openai", input_per_million_usd: 0.1, output_per_million_usd: 0.5 }
  ],
  organizations_with_own_list: 1,
  audit: [line(2, ["haiku"], ["haiku", "luna"]), line(1, null, ["haiku"])]
};
const ORGS: OrganizationItem[] = [
  { tenant_id: "org_a", name: "A", models_from: "default" },
  { tenant_id: "org_b", name: "B", models_from: "all" },
  { tenant_id: "org_c", name: "C", models_from: "own" }
];

let current: PlatformDefaults;
let refusal: Error | null;
let orgs: OrganizationItem[] | Error;

function serve() {
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    if (path === "/platform/organizations") { if (orgs instanceof Error) throw orgs; return orgs; }
    expect(path).toBe("/platform/limits/defaults");
    if (init?.method === "PUT") {
      if (refusal) throw refusal;
      const models = JSON.parse(String(init.body)).default_models as string[] | null;
      current = { ...current, default_models: models, audit: [line(9, current.default_models, models), ...current.audit] };
      return current;
    }
    return current;
  });
}
const puts = () => apiRequest.mock.calls.filter(([, init]) => (init as RequestInit | undefined)?.method === "PUT").map(([, init]) => JSON.parse(String((init as RequestInit).body)));

function open(platform = true) {
  const user = { workos_id: "u1", tenant_id: "org_platform", role: "member", platform: platform ? { role: "supervisor", permissions: [] } : null };
  return render(<WorkspaceUserProvider user={user}><DefaultModelsPage /></WorkspaceUserProvider>);
}

beforeEach(() => { apiRequest.mockReset(); current = BASE; refusal = null; orgs = ORGS; serve(); });
afterEach(cleanup);

describe("Default model access", () => {
  it("asks nothing and says so for anyone who is not the supervisor", () => {
    open(false);
    expect(screen.getByRole("alert")).toHaveTextContent("Only the platform supervisor can set the default models");
    expect(apiRequest).not.toHaveBeenCalled();
  });

  it("is its own page, with a way back to the organizations", async () => {
    open();
    expect(await screen.findByRole("heading", { name: "Default model access", level: 1 })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Organizations" })).toHaveAttribute("href", "/app/organizations");
    expect(screen.getByRole("link", { name: "Back to organizations" })).toHaveAttribute("href", "/app/organizations");
    expect(screen.queryByRole("table", { name: "Organizations" })).toBeNull(); // the list is not on this page
  });

  it("says who it applies to and how many organizations have their own list", async () => {
    open();
    expect(await screen.findByText(/Applies to organizations without a custom model list, including new organizations\./)).toBeInTheDocument();
    expect(screen.getByText("1 organization has their own list")).toBeInTheDocument();
  });

  it("starts on the saved policy: selected models, with the saved ones ticked and the provider id shown", async () => {
    open();
    expect(await screen.findByLabelText(/Selected models/)).toBeChecked();
    const rows = within(screen.getByRole("group", { name: "Models" }));
    expect(rows.getByLabelText("claude-haiku-5-5")).toBeChecked();
    expect(rows.getByLabelText("gpt-6-luna")).not.toBeChecked();
    expect(rows.getByText("anthropic")).toBeInTheDocument();
    expect(screen.getByText("1 selected")).toBeInTheDocument();
    expect(screen.getByText("New models stay unavailable until you select them.")).toBeInTheDocument();
  });

  it("starts on All models when no default list is set, with every model shown but not editable, and warns what that means", async () => {
    current = { ...BASE, default_models: null };
    open();
    expect(await screen.findByLabelText(/All models/)).toBeChecked();
    const rows = within(screen.getByRole("group", { name: "Models" }));
    expect(rows.getByLabelText("claude-haiku-5-5")).toBeDisabled();
    expect(screen.getByRole("note")).toHaveTextContent("A model added to the platform later is open to every organization without its own list at once.");
  });

  it("shows no 'saved' state change until something changes, and Save and Discard are off", async () => {
    open();
    expect(await screen.findByText("All changes saved")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Discard" })).toBeDisabled();
  });

  it("notices a change, saves exactly the ticked models, and goes back to 'All changes saved'", async () => {
    open();
    fireEvent.click(await screen.findByLabelText("gpt-6-luna"));
    expect(screen.getByText("Unsaved changes")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    expect(await screen.findByText(/Saved\. Organizations that follow the default get the change at once\./)).toBeInTheDocument();
    expect(puts()).toEqual([{ default_models: ["haiku", "luna"] }]); // the app's names, never the ids
    expect(await screen.findByText("All changes saved")).toBeInTheDocument();
  });

  it("saves null for All models", async () => {
    open();
    fireEvent.click(await screen.findByLabelText(/All models/));
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(puts()).toEqual([{ default_models: null }]));
  });

  it("discards what was changed", async () => {
    open();
    fireEvent.click(await screen.findByLabelText("gpt-6-luna"));
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(screen.getByLabelText("gpt-6-luna")).not.toBeChecked();
    expect(screen.getByText("All changes saved")).toBeInTheDocument();
    expect(puts()).toEqual([]);
  });

  it("does not call a change reverted by hand a change", async () => {
    open();
    fireEvent.click(await screen.findByLabelText("gpt-6-luna"));
    fireEvent.click(screen.getByLabelText("gpt-6-luna"));
    expect(screen.getByText("All changes saved")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
  });

  it("will not save an empty selection", async () => {
    open();
    fireEvent.click(await screen.findByLabelText("claude-haiku-5-5"));
    expect(screen.getByRole("alert")).toHaveTextContent("Choose at least one model, or switch to All models.");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    expect(screen.queryByText("All changes saved")).toBeNull();
  });

  it("warns which models organizations that follow the default would lose, and how many organizations", async () => {
    current = { ...BASE, default_models: ["haiku", "luna"] };
    open();
    fireEvent.click(await screen.findByLabelText("gpt-6-luna"));
    expect(await screen.findByText(/Saving takes luna away from 2 organizations that follow the default, at once\. Requests for it are then refused\./)).toBeInTheDocument();
  });

  it("warns without a count when the organizations could not be read, and not at all when nothing is taken away", async () => {
    orgs = new ApiError("down", 503);
    current = { ...BASE, default_models: ["haiku", "luna"] };
    open();
    fireEvent.click(await screen.findByLabelText("gpt-6-luna"));
    expect(await screen.findByText(/away from every organization that follows the default/)).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("gpt-6-luna")); // put it back
    expect(screen.queryByText(/Saving takes/)).toBeNull();
  });

  it("shows the server's own words if it refuses, and keeps what was changed", async () => {
    refusal = new ApiError("Not a model the platform offers: gpt-9.", 422);
    open();
    fireEvent.click(await screen.findByLabelText("gpt-6-luna"));
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("Not a model the platform offers: gpt-9.")).toBeInTheDocument();
    expect(screen.getByLabelText("gpt-6-luna")).toBeChecked();
    expect(screen.getByText("Unsaved changes")).toBeInTheDocument(); // not "saved"
  });

  it("describes recent changes in words: added, switched, with who and when", async () => {
    open();
    const list = within(await screen.findByRole("list", { name: "Changes to the default models" }));
    expect(list.getByText("Added gpt-6-luna")).toBeInTheDocument();
    expect(list.getByText("Switched to selected models")).toBeInTheDocument();
    expect(list.getByText("+ claude-haiku-5-5")).toBeInTheDocument(); // what it started with
    expect(list.getAllByText("Pritam Prachurya · Platform supervisor · 5 Nov 2026, 16:09 UTC")).toHaveLength(2);
    expect(screen.queryByText(/user_01M3QA88/)).toBeNull(); // the id is not shown when there is a name
  });

  it("falls back to the role and the end of the id for a person WorkOS no longer has", async () => {
    current = { ...BASE, audit: [line(5, ["haiku"], ["haiku", "luna"], null)] };
    open();
    expect(await screen.findByText("Platform supervisor · former member 7YSYXB" + " · 5 Nov 2026, 16:09 UTC")).toBeInTheDocument();
  });

  it("says removed and switched to all models too, and when nothing has been changed", async () => {
    current = { ...BASE, audit: [line(3, ["haiku", "luna"], null), line(2, ["haiku", "luna"], ["haiku"])] };
    open();
    expect(await screen.findByText("Switched to all models")).toBeInTheDocument();
    expect(screen.getByText("Removed gpt-6-luna")).toBeInTheDocument();
    cleanup();
    current = { ...BASE, audit: [] };
    open();
    expect(await screen.findByText("Nothing has been changed yet.")).toBeInTheDocument();
  });

  it("offers a search and select-all only when there are many models", async () => {
    const many = Array.from({ length: 8 }, (_, n) => `m${n}`);
    current = { ...BASE, available_models: many, models: undefined, default_models: ["m0", "m1"] };
    open();
    fireEvent.change(await screen.findByLabelText("Search models"), { target: { value: "m7" } });
    expect(within(screen.getByRole("group", { name: "Models" })).getAllByRole("checkbox").filter((box) => box.getAttribute("aria-label") !== "Select all models")).toHaveLength(1);
    fireEvent.change(screen.getByLabelText("Search models"), { target: { value: "" } });
    expect(screen.getByText("2 of 8 selected")).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Select all models"));
    expect(screen.getByText("8 of 8 selected")).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Select all models"));
    expect(screen.getByText("0 of 8 selected")).toBeInTheDocument();
  });

  it("reports a failure to load", async () => {
    apiRequest.mockImplementation(async (path: string) => { if (path === "/platform/organizations") return []; throw new ApiError("Limits are temporarily unavailable. Try again shortly.", 503); });
    open();
    expect(await screen.findByText("Limits are temporarily unavailable. Try again shortly.")).toBeInTheDocument();
  });
});
