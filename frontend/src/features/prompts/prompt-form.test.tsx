import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { PromptDraft } from "@/lib/types";

import { PromptForm } from "./prompt-form";

afterEach(cleanup);

function form(over: Partial<React.ComponentProps<typeof PromptForm>> = {}) {
  const onSubmit = vi.fn<(name: string, draft: PromptDraft) => Promise<boolean>>(async () => true);
  const onCancel = vi.fn();
  render(<PromptForm mode="create" initial={{ template: "", description: "" }} busy={false} onSubmit={onSubmit} onCancel={onCancel} {...over} />);
  return { onSubmit, onCancel };
}
const type = (label: string | RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe("PromptForm", () => {
  it("creates a template from what was written, trimmed", async () => {
    const { onSubmit } = form();
    type("Name", "release_notes");
    type("Description", "  Notes for a release ");
    type("Template", "\nWrite notes for {{ change }}.\n");
    fireEvent.click(screen.getByRole("button", { name: "Create template" }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledWith("release_notes", { template: "Write notes for {{ change }}.", description: "Notes for a release" }));
  });

  it("lists the variables the text uses as it is typed", () => {
    form();
    type("Template", "Hi {{ name }}, about {{ topic }} and {{name}}");
    expect(screen.getByText("name")).toHaveClass("prompt-var");
    expect(screen.getByText("topic")).toHaveClass("prompt-var");
    expect(screen.getAllByText(/^(name|topic)$/)).toHaveLength(2);
  });

  it("points at what is wrong, sends nothing, and puts the cursor on the first problem", () => {
    const { onSubmit } = form();
    fireEvent.click(screen.getByRole("button", { name: "Create template" }));
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByText(/Use 2 to 63 characters/)).toBeInTheDocument();
    expect(screen.getByText("Write the template text.")).toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toHaveFocus();
    expect(screen.getByLabelText("Name")).toHaveAttribute("aria-invalid", "true");
  });

  it("refuses the names the platform uses", () => {
    const { onSubmit } = form();
    type("Template", "x");
    for (const reserved of ["options", "agent_step"]) {
      type("Name", reserved);
      fireEvent.click(screen.getByRole("button", { name: "Create template" }));
      expect(screen.getByText(new RegExp(`"${reserved}" is reserved`))).toBeInTheDocument();
    }
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("makes a new version without asking for a name, and says it will wait on staging", async () => {
    const { onSubmit } = form({ mode: "version", name: "summary", initial: { template: "Old {{ text }}", description: "Summaries" } });
    expect(screen.queryByLabelText("Name")).not.toBeInTheDocument();
    expect(screen.getByText(/nothing uses it until you promote it/)).toBeInTheDocument();
    type("Template", "New {{ text }}");
    fireEvent.click(screen.getByRole("button", { name: "Add version" }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledWith("summary", { template: "New {{ text }}", description: "Summaries" }));
  });

  it("keeps the name fixed when the organization customizes a platform template", () => {
    form({ mode: "override", name: "qa", initial: { template: "Answer {{ question }}", description: "" } });
    expect(screen.getByLabelText("Name")).toHaveValue("qa");
    expect(screen.getByLabelText("Name")).toHaveAttribute("readonly");
    expect(screen.getByRole("button", { name: "Save" })).toBeInTheDocument();
  });

  it("shows the size limit, and holds the text to it", () => {
    form({ limits: { template_chars: 50, description_chars: 20, templates_per_organization: 5 } });
    type("Template", "hello");
    expect(screen.getByText(/5 of 50 characters/)).toBeInTheDocument();
    expect(screen.getByLabelText("Template")).toHaveAttribute("maxlength", "50");
    expect(screen.getByLabelText("Description")).toHaveAttribute("maxlength", "20");
  });

  it("cancelling a form that is ready to send does not send it", () => {
    const { onSubmit, onCancel } = form();
    type("Name", "release_notes");
    type("Template", "Notes for {{ change }}");
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("does nothing while busy", () => {
    form({ busy: true });
    expect(screen.getByRole("button", { name: "Create template" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
  });
});
