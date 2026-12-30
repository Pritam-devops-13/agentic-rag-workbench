import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { OrgGroupOverview, OrgMember } from "@/lib/types";

import { GroupsPanel } from "./groups-panel";

const PEOPLE: OrgMember[] = [
  { user_id: "bob", name: "Bob Roy", email: "bob@example.com", role: "member" },
  { user_id: "cara", name: "Cara Lee", email: "cara@example.com", role: "member" },
  { user_id: "dan", name: "Dan Poe", email: "dan@example.com", role: "member" }
];
const FIN: OrgGroupOverview = { id: "group_fin", name: "Finance", description: "Money people", member_ids: ["bob"] };

afterEach(cleanup);

function panel(over: Partial<React.ComponentProps<typeof GroupsPanel>> = {}) {
  const fns = {
    onCreate: vi.fn(async () => true),
    onRename: vi.fn(async () => true),
    onDelete: vi.fn(),
    onAddMember: vi.fn(),
    onRemoveMember: vi.fn()
  };
  render(<GroupsPanel groups={[FIN]} people={PEOPLE} busyId={null} {...fns} {...over} />);
  return fns;
}

const card = () => screen.getByRole("listitem", { name: "Group Finance" });

describe("GroupsPanel", () => {
  it("shows each group with its description and the people in it", () => {
    panel();
    expect(within(card()).getByRole("heading", { name: "Finance" })).toBeInTheDocument();
    expect(within(card()).getByText("Money people")).toBeInTheDocument();
    expect(within(card()).getByText("Bob Roy")).toBeInTheDocument();
    expect(within(card()).getByText("1 person")).toBeInTheDocument();
  });

  it("explains what groups are for when there are none", () => {
    panel({ groups: [] });
    expect(screen.getByText(/give a whole team access/)).toBeInTheDocument();
  });

  it("creates a group from the trimmed name and clears the form only when it worked", async () => {
    const { onCreate } = panel();
    fireEvent.change(screen.getByLabelText("New group"), { target: { value: "  Legal " } });
    fireEvent.change(screen.getByLabelText("Description (optional)"), { target: { value: " Lawyers " } });
    fireEvent.click(screen.getByRole("button", { name: "Create group" }));
    expect(onCreate).toHaveBeenCalledWith("Legal", "Lawyers");
    await waitFor(() => expect((screen.getByLabelText("New group") as HTMLInputElement).value).toBe(""));
  });

  it("keeps what was typed when the group could not be created", async () => {
    const onCreate = vi.fn(async () => false);
    panel({ onCreate });
    fireEvent.change(screen.getByLabelText("New group"), { target: { value: "Finance" } });
    fireEvent.click(screen.getByRole("button", { name: "Create group" }));
    await waitFor(() => expect(onCreate).toHaveBeenCalled());
    expect((screen.getByLabelText("New group") as HTMLInputElement).value).toBe("Finance");
  });

  it("explains and focuses an empty name instead of sending it or looking dead", () => {
    const { onCreate } = panel();
    const button = screen.getByRole("button", { name: "Create group" });
    expect(button).toBeEnabled();
    fireEvent.click(button);
    expect(onCreate).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveTextContent("Enter a name for the group.");
    const input = screen.getByLabelText("New group");
    expect(input).toHaveFocus();
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(input).toHaveAccessibleDescription("Enter a name for the group.");
  });

  it("treats a name of only spaces as empty, and clears the message once something is typed", () => {
    const { onCreate } = panel();
    fireEvent.change(screen.getByLabelText("New group"), { target: { value: "   " } });
    fireEvent.click(screen.getByRole("button", { name: "Create group" }));
    expect(onCreate).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("New group"), { target: { value: "Ops" } });
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("adds only people who are not in the group yet", () => {
    const { onAddMember } = panel();
    const select = within(card()).getByLabelText("Add someone to Finance") as HTMLSelectElement;
    expect([...select.options].map((o) => o.value)).toEqual(["", "cara", "dan"]);
    fireEvent.change(select, { target: { value: "cara" } });
    fireEvent.click(within(card()).getByRole("button", { name: "Add" }));
    expect(onAddMember).toHaveBeenCalledWith(FIN, PEOPLE[1]);
  });

  it("removes a member through the callback", () => {
    const { onRemoveMember } = panel();
    fireEvent.click(within(card()).getByRole("button", { name: "Remove Bob Roy from Finance" }));
    expect(onRemoveMember).toHaveBeenCalledWith(FIN, PEOPLE[0]);
  });

  it("asks twice before deleting, and cancelling deletes nothing", () => {
    const { onDelete } = panel();
    fireEvent.click(within(card()).getByRole("button", { name: "Delete Finance" }));
    expect(onDelete).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onDelete).not.toHaveBeenCalled();
    fireEvent.click(within(card()).getByRole("button", { name: "Delete Finance" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete Finance" }));
    expect(onDelete).toHaveBeenCalledTimes(1);
    expect(onDelete).toHaveBeenCalledWith(FIN);
  });

  it("renames a group", async () => {
    const { onRename } = panel();
    fireEvent.click(within(card()).getByRole("button", { name: "Rename Finance" }));
    fireEvent.change(screen.getByLabelText("New name for Finance"), { target: { value: "Accounts" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(onRename).toHaveBeenCalledWith(FIN, "Accounts"));
  });

  it("does not call the server when saving a rename that changed nothing", () => {
    const { onRename } = panel();
    fireEvent.click(within(card()).getByRole("button", { name: "Rename Finance" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(onRename).not.toHaveBeenCalled();
    expect(within(card()).getByRole("button", { name: "Rename Finance" })).toBeInTheDocument();
  });

  it("shows an id for a member who is no longer in the people list instead of dropping them", () => {
    panel({ groups: [{ ...FIN, member_ids: ["gone_user"] }] });
    expect(within(card()).getByText("gone_user")).toBeInTheDocument();
  });

  it("disables the group that has a call out", () => {
    panel({ busyId: "group_fin" });
    expect(within(card()).getByRole("button", { name: "Delete Finance" })).toBeDisabled();
    expect(within(card()).getByRole("button", { name: "Remove Bob Roy from Finance" })).toBeDisabled();
  });
});
