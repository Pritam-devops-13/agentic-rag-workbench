import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PromptPreview } from "./prompt-preview";

const apiRequest = vi.fn();
vi.mock("@/lib/api", () => ({ apiRequest: (...args: unknown[]) => apiRequest(...args) }));

beforeEach(() => { apiRequest.mockReset(); });
afterEach(cleanup);

describe("PromptPreview", () => {
  it("fills the chosen version in with the values typed, without asking a model", async () => {
    apiRequest.mockResolvedValue({ rendered_prompt: "Summarize Alice met Bob. in short style.", variables: ["style", "text"], missing: [] });
    render(<PromptPreview name="summary" version={3} variables={["style", "text"]} />);
    fireEvent.change(screen.getByLabelText("text"), { target: { value: "Alice met Bob." } });
    fireEvent.change(screen.getByLabelText("style"), { target: { value: "short" } });
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    expect(await screen.findByLabelText("Rendered text")).toHaveTextContent("Summarize Alice met Bob. in short style.");
    expect(apiRequest).toHaveBeenCalledWith("/prompts/summary/preview", { method: "POST", body: JSON.stringify({ variables: { style: "short", text: "Alice met Bob." }, version: 3 }) });
  });

  it("names the variables left empty", async () => {
    apiRequest.mockResolvedValue({ rendered_prompt: "Summarize .", variables: ["text"], missing: ["text"] });
    render(<PromptPreview name="summary" version={1} variables={["text"]} />);
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    expect(await screen.findByText(/Left empty, so they render as nothing: text\./)).toBeInTheDocument();
    expect(JSON.parse((apiRequest.mock.calls[0][1] as { body: string }).body).variables).toEqual({ text: "" });
  });

  it("renders a template with no variables as it is written", async () => {
    apiRequest.mockResolvedValue({ rendered_prompt: "Just text.", variables: [], missing: [] });
    render(<PromptPreview name="plain" version={1} variables={[]} />);
    expect(screen.getByText(/no variables, so it renders as it is written/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    expect(await screen.findByLabelText("Rendered text")).toHaveTextContent("Just text.");
  });

  it("says why when the template cannot be rendered with the values", async () => {
    apiRequest.mockImplementation(async () => { throw new Error("The template cannot be rendered with these values: unsupported operand."); });
    render(<PromptPreview name="maths" version={1} variables={["n"]} />);
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("cannot be rendered with these values");
    expect(screen.queryByLabelText("Rendered text")).not.toBeInTheDocument();
  });
});
