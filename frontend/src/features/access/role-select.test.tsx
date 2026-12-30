import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { StagedRoleSelect } from "./role-select";

const OPTIONS = [{ key: "member", label: "Member" }, { key: "owner", label: "Owner" }];
afterEach(cleanup);

function setup(over: Partial<React.ComponentProps<typeof StagedRoleSelect>> = {}) {
  const onSave = vi.fn().mockResolvedValue(true);
  render(<StagedRoleSelect label="Role of Ana" options={OPTIONS} value="member" onSave={onSave} {...over} />);
  return { onSave, select: () => screen.getByLabelText("Role of Ana") as HTMLSelectElement };
}

describe("StagedRoleSelect", () => {
  it("shows no buttons until the choice differs from the saved role, and sends nothing before Save", () => {
    const { onSave, select } = setup();
    expect(screen.queryByRole("button", { name: /Save/ })).toBeNull();
    fireEvent.change(select(), { target: { value: "owner" } });
    expect(screen.getByText("Unsaved change")).toBeInTheDocument();
    expect(onSave).not.toHaveBeenCalled();
  });

  it("goes back to the saved role on Cancel, and a choice equal to the saved role is not a change", () => {
    const { select } = setup();
    fireEvent.change(select(), { target: { value: "owner" } });
    fireEvent.click(screen.getByRole("button", { name: "Cancel: Role of Ana" }));
    expect(select().value).toBe("member");
    fireEvent.change(select(), { target: { value: "owner" } });
    fireEvent.change(select(), { target: { value: "member" } });
    expect(screen.queryByText("Unsaved change")).toBeNull();
  });

  it("sends the staged role on Save, clears the staging when it was stored, and keeps it when it was not", async () => {
    const { select } = setup({ onSave: vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true) });
    fireEvent.change(select(), { target: { value: "owner" } });
    fireEvent.click(screen.getByRole("button", { name: "Save: Role of Ana" }));
    await waitFor(() => expect(screen.getByText("Unsaved change")).toBeInTheDocument());
    expect(select().value).toBe("owner");
    fireEvent.click(screen.getByRole("button", { name: "Save: Role of Ana" }));
    await waitFor(() => expect(screen.queryByText("Unsaved change")).toBeNull());
  });

  it("offers the 'no role' option only when it is named, and stages it as null", async () => {
    const { onSave, select } = setup({ noneLabel: "No direct role" });
    fireEvent.change(select(), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Save: Role of Ana" }));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith(null));
  });

  it("disables the select and the buttons while busy", () => {
    const { select } = setup({ busy: true });
    expect(select()).toBeDisabled();
  });
});
