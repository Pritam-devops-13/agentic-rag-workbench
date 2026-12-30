import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { PersonWorkspace, WorkspaceColumn } from "@/lib/people-workspaces";
import type { AccessRole, OrgMember } from "@/lib/types";

import { PeopleTable } from "./people-table";

const ROLES: AccessRole[] = [
  { slug: "admin", name: "Admin", resource_type: "organization", permissions: [], assignable: true },
  { slug: "member", name: "Member", resource_type: "organization", permissions: [], assignable: true },
  { slug: "student", name: "Student", resource_type: "organization", permissions: [], assignable: false },
  { slug: "conversation-viewer", name: "Viewer", resource_type: "conversation", permissions: [], assignable: false }
];
const PEOPLE: OrgMember[] = [
  { user_id: "root", name: "Root Admin", email: "root@example.com", role: "admin" },
  { user_id: "alice", name: "Alice Ng", email: "alice@example.com", role: "member" },
  { user_id: "bob", name: "Bob Roy", email: "bob@example.com", role: "student" }
];

afterEach(cleanup);

function table(over: Partial<React.ComponentProps<typeof PeopleTable>> = {}) {
  const onChangeRole = vi.fn();
  const onRemove = vi.fn();
  render(<PeopleTable people={PEOPLE} roles={ROLES} selfId="root" busyId={null} onChangeRole={onChangeRole} onRemove={onRemove} {...over} />);
  return { onChangeRole, onRemove };
}

const rowOf = (name: string) => screen.getByText(name).closest("tr") as HTMLElement;

describe("PeopleTable", () => {
  it("lists everyone with their email and marks the caller", () => {
    table();
    expect(screen.getAllByRole("row")).toHaveLength(4);
    expect(within(rowOf("Root Admin")).getByText("(you)")).toBeInTheDocument();
    expect(within(rowOf("Alice Ng")).getByText("alice@example.com")).toBeInTheDocument();
  });

  it("offers only the roles the server says may be given", () => {
    table();
    const select = within(rowOf("Alice Ng")).getByLabelText("Role of Alice Ng") as HTMLSelectElement;
    expect([...select.options].map((option) => option.textContent)).toEqual(["Admin", "Member"]);
  });

  it("shows a role that cannot be assigned as it is, without letting it be picked again", () => {
    table();
    const select = within(rowOf("Bob Roy")).getByLabelText("Role of Bob Roy") as HTMLSelectElement;
    expect(select.value).toBe("student");
    const current = [...select.options].find((option) => option.value === "student");
    expect(current?.textContent).toBe("student (not assignable)");
    expect(current?.disabled).toBe(true);
  });

  it("changes a role through the callback with the person and the new slug", () => {
    const { onChangeRole } = table();
    fireEvent.change(within(rowOf("Alice Ng")).getByLabelText("Role of Alice Ng"), { target: { value: "admin" } });
    expect(onChangeRole).toHaveBeenCalledWith(PEOPLE[1], "admin");
  });

  it("cannot change or remove yourself", () => {
    table();
    const row = rowOf("Root Admin");
    expect(within(row).getByLabelText("Role of Root Admin")).toBeDisabled();
    expect(within(row).getByRole("button", { name: "Remove Root Admin" })).toBeDisabled();
  });

  it("asks twice before removing, and cancelling removes no one", () => {
    const { onRemove } = table();
    fireEvent.click(within(rowOf("Alice Ng")).getByRole("button", { name: "Remove Alice Ng" }));
    expect(onRemove).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onRemove).not.toHaveBeenCalled();
    expect(within(rowOf("Alice Ng")).getByRole("button", { name: "Remove Alice Ng" })).toBeInTheDocument();

    fireEvent.click(within(rowOf("Alice Ng")).getByRole("button", { name: "Remove Alice Ng" }));
    fireEvent.click(screen.getByRole("button", { name: "Remove Alice Ng" }));
    expect(onRemove).toHaveBeenCalledTimes(1);
    expect(onRemove).toHaveBeenCalledWith(PEOPLE[1]);
  });

  it("disables the row that has a call out", () => {
    table({ busyId: "alice" });
    const row = rowOf("Alice Ng");
    expect(within(row).getByLabelText("Role of Alice Ng")).toBeDisabled();
    expect(within(row).getByRole("button", { name: "Remove Alice Ng" })).toBeDisabled();
    expect(within(rowOf("Bob Roy")).getByLabelText("Role of Bob Roy")).toBeEnabled();
  });

  it("filters by name or email", () => {
    table();
    fireEvent.change(screen.getByLabelText("Search people"), { target: { value: "BOB@EX" } });
    expect(screen.queryByText("Alice Ng")).not.toBeInTheDocument();
    expect(screen.getByText("Bob Roy")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Search people"), { target: { value: "nobody" } });
    expect(screen.getByText("No one matches that search.")).toBeInTheDocument();
  });

  it("falls back to plain text when the model is missing, so no select that cannot work is shown", () => {
    table({ roles: [] });
    expect(screen.queryByLabelText("Role of Alice Ng")).not.toBeInTheDocument();
    expect(within(rowOf("Alice Ng")).getByText("member")).toBeInTheDocument();
  });

  it("says so when the organization is empty", () => {
    table({ people: [] });
    expect(screen.getByText("There is no one in this organization yet.")).toBeInTheDocument();
  });

  describe("workspaces column", () => {
    const ws = (name: string, role: string, via: string | null = null): PersonWorkspace => ({ id: name, name, role, roleLabel: role[0].toUpperCase() + role.slice(1), via });
    const ready = (byPerson: Record<string, PersonWorkspace[]>, over: Partial<Extract<WorkspaceColumn, { state: "ready" }>> = {}): WorkspaceColumn => ({
      state: "ready",
      byPerson: new Map(Object.entries(byPerson)),
      known: new Set(["root", "alice", "bob"]),
      truncated: false,
      ...over
    });

    it("has no column unless it is given one", () => {
      table();
      expect(screen.queryByRole("columnheader", { name: "Workspaces" })).toBeNull();
    });

    it("shows each person's workspaces with their role, marks a role through a group, and says All workspaces for an administrator", () => {
      table({ workspaces: ready({ alice: [ws("Finance", "member"), ws("Legal", "owner", "Legal team")] }) });
      expect(screen.getByRole("columnheader", { name: "Workspaces" })).toBeInTheDocument();
      expect(within(rowOf("Alice Ng")).getByText("Finance (member)")).toBeInTheDocument();
      expect(within(rowOf("Alice Ng")).getByText("Legal (owner, via Legal team)")).toBeInTheDocument();
      expect(within(rowOf("Root Admin")).getByText("All workspaces")).toBeInTheDocument();
      expect(within(rowOf("Bob Roy")).getByText("No workspace yet")).toBeInTheDocument();
    });

    it("shows the first two and the rest behind +N more", () => {
      table({ workspaces: ready({ alice: [ws("A", "member"), ws("B", "member"), ws("C", "member"), ws("D", "owner")] }) });
      const row = rowOf("Alice Ng");
      expect(within(row).queryByText("C (member)")).toBeNull();
      fireEvent.click(within(row).getByRole("button", { name: "+2 more" }));
      expect(within(row).getByText("C (member)")).toBeInTheDocument();
      expect(within(row).getByText("D (owner)")).toBeInTheDocument();
      fireEvent.click(within(row).getByRole("button", { name: "Show fewer" }));
      expect(within(row).queryByText("C (member)")).toBeNull();
    });

    it("shows a placeholder while it loads and Unavailable when it failed, and still lists everyone", () => {
      table({ workspaces: { state: "loading" } });
      expect(screen.getAllByRole("row")).toHaveLength(4);
      cleanup();
      table({ workspaces: { state: "unavailable" } });
      expect(screen.getAllByText("Unavailable")).toHaveLength(3);
      expect(screen.getAllByRole("row")).toHaveLength(4);
    });

    it("does not judge someone the overview did not reach, and says when it is capped", () => {
      table({ workspaces: ready({}, { known: new Set(["root"]), truncated: true }) });
      expect(within(rowOf("Alice Ng")).getByText("Not shown")).toBeInTheDocument();
      expect(screen.getByText(/first people only/)).toBeInTheDocument();
    });

    it("shows a hint line and its own empty text", () => {
      table({ people: [], workspaces: ready({}), hint: "Chat only.", emptyText: "No one is waiting." });
      expect(screen.getByText("Chat only.")).toBeInTheDocument();
      expect(screen.getByText("No one is waiting.")).toBeInTheDocument();
    });
  });
});
