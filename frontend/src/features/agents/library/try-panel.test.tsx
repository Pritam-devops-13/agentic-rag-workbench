import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { RegistryAgentVersion } from "@/lib/types";

import { TryPanel } from "./try-panel";

const apiRequest = vi.fn();
vi.mock("@/lib/api", () => ({ apiRequest: (...args: unknown[]) => apiRequest(...args) }));
let mlflowConfigured = false;
vi.mock("@/lib/consoles", () => ({ isConsoleConfigured: () => mlflowConfigured, consoleUrl: () => "https://mlflow.example.org/ui" }));

const VERSIONS: RegistryAgentVersion[] = [
  { version: 1, production: true, staging: false },
  { version: 2, production: false, staging: true }
];
const ANSWER = { final_answer: "144", trace: ["[agent] answered"], model: "local", total_tokens: 30, agent: "billing", agent_chain: ["front", "billing"], agent_versions: { front: 2, billing: 1 } };

beforeEach(() => { apiRequest.mockReset(); mlflowConfigured = false; });
afterEach(cleanup);

function panel(over: Partial<React.ComponentProps<typeof TryPanel>> = {}) {
  const onChoice = vi.fn();
  render(<TryPanel name="front" versions={VERSIONS} choice="live" onChoice={onChoice} {...over} />);
  return { onChoice };
}
const ask = (text: string) => {
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
};

describe("TryPanel", () => {
  it("runs the live version by naming only the agent, and does not save the try to the history", async () => {
    apiRequest.mockResolvedValue(ANSWER);
    panel();
    ask(" What is 12 * 12? ");
    await screen.findByText("144");
    expect(apiRequest).toHaveBeenCalledWith("/chat/agent", { method: "POST", body: JSON.stringify({ question: "What is 12 * 12?", agent: "front", save_history: false }) });
  });

  it("asks for the version that was chosen, staging by name and an older one by number", async () => {
    apiRequest.mockResolvedValue(ANSWER);
    panel({ choice: "staging" });
    ask("hi");
    await waitFor(() => expect(apiRequest).toHaveBeenCalled());
    expect(JSON.parse((apiRequest.mock.calls[0][1] as { body: string }).body)).toMatchObject({ agent_version: "staging" });
    cleanup();
    apiRequest.mockClear();
    panel({ choice: "1" });
    ask("hi");
    await waitFor(() => expect(apiRequest).toHaveBeenCalled());
    expect(JSON.parse((apiRequest.mock.calls[0][1] as { body: string }).body)).toMatchObject({ agent_version: "1" });
  });

  it("offers the versions to choose from, and reports the choice", () => {
    const { onChoice } = panel();
    const options = screen.getAllByRole("option").map((option) => option.textContent);
    expect(options).toEqual(["The live version", "Staging (v2)", "Version 2", "Version 1 (live)"]);
    fireEvent.change(screen.getByLabelText("Version to run"), { target: { value: "staging" } });
    expect(onChoice).toHaveBeenCalledWith("staging");
  });

  it("offers no choice to someone who may only run what is live", () => {
    panel({ versions: [] });
    expect(screen.queryByLabelText("Version to run")).not.toBeInTheDocument();
  });

  it("shows who answered, with the version each ran, and the steps", async () => {
    apiRequest.mockResolvedValue(ANSWER);
    panel();
    ask("hi");
    expect(await screen.findByRole("heading", { name: "front v2 → billing v1" })).toBeInTheDocument();
    expect(screen.getByText("local · 30 tokens")).toBeInTheDocument();
    expect(screen.getByText("Steps · 1")).toBeInTheDocument();
  });

  it("shows which prompt versions the answer was made with", async () => {
    apiRequest.mockResolvedValue({ ...ANSWER, prompt_versions: { agent_supervisor_select: "v1", agent_step: "v2" } });
    panel();
    ask("hi");
    expect(await screen.findByText("Prompts: agent_step v2, agent_supervisor_select v1")).toBeInTheDocument();
  });

  it("shows no prompt line when the answer reports none", async () => {
    apiRequest.mockResolvedValue(ANSWER);
    panel();
    ask("hi");
    await screen.findByText("144");
    expect(screen.queryByText(/Prompts:/)).not.toBeInTheDocument();
  });

  it("says why when the agent could not answer", async () => {
    apiRequest.mockImplementation(async () => { throw new Error("Unknown agent or version."); });
    panel({ choice: "9" });
    ask("hi");
    expect(await screen.findByRole("alert")).toHaveTextContent("Unknown agent or version.");
  });

  it("does not run an empty question", () => {
    panel();
    expect(screen.getByRole("button", { name: "Run" })).toBeDisabled();
    expect(apiRequest).not.toHaveBeenCalled();
  });

  it("shows the model, the tokens and how long the run took under the answer", async () => {
    apiRequest.mockResolvedValue({ ...ANSWER, latency_s: 1.2345 });
    panel();
    ask("What is 12 * 12?");
    expect(await screen.findByText("local · 30 tokens · 1.23s")).toBeInTheDocument();
  });

  it("leaves out the time when an older API does not send it", async () => {
    apiRequest.mockResolvedValue(ANSWER);
    panel();
    ask("What is 12 * 12?");
    expect(await screen.findByText("local · 30 tokens")).toBeInTheDocument();
  });

  it("shows only the model, tokens and time under an answer, never a cost, even if the API sends one", async () => {
    apiRequest.mockResolvedValue({ ...ANSWER, latency_s: 1.23, cost_usd: 0.0012 });
    panel();
    ask("hi");
    expect(await screen.findByText("local · 30 tokens · 1.23s")).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/\$\d|\$0/);
  });

  describe("run details", () => {
    const writeText = vi.fn();
    beforeEach(() => {
      writeText.mockReset();
      writeText.mockResolvedValue(undefined);
      Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    });

    it("lists the steps in an expander and copies them", async () => {
      apiRequest.mockResolvedValue({ ...ANSWER, trace: ["[router] picked billing", "[billing] answered"] });
      panel();
      ask("hi");
      const summary = await screen.findByText("Run details");
      expect(summary.closest("details")).not.toHaveAttribute("open");
      fireEvent.click(summary);
      expect(summary.closest("details")).toHaveAttribute("open");
      expect(screen.getByText("Steps · 2")).toBeInTheDocument();
      expect(screen.getByText("[router] picked billing")).toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: "Copy steps" }));
      await waitFor(() => expect(writeText).toHaveBeenCalledWith("[router] picked billing\n[billing] answered"));
    });

    it("shows the trace id with a copy button when the run has one", async () => {
      apiRequest.mockResolvedValue({ ...ANSWER, trace_id: "tr-abc123" });
      panel();
      ask("hi");
      await screen.findByText("Run details");
      expect(screen.getByText("tr-abc123")).toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: "Copy trace id" }));
      await waitFor(() => expect(writeText).toHaveBeenCalledWith("tr-abc123"));
    });

    it("says so when no steps or trace were recorded", async () => {
      apiRequest.mockResolvedValue({ ...ANSWER, trace: [] });
      panel();
      ask("hi");
      await screen.findByText("Run details");
      expect(screen.getByText("No steps were recorded for this run.")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Copy steps" })).toBeNull();
      expect(screen.queryByRole("button", { name: "Copy trace id" })).toBeNull();
    });

    it("links to MLflow only when this installation has an address for it", async () => {
      apiRequest.mockResolvedValue({ ...ANSWER, trace_id: "tr-abc123" });
      panel();
      ask("hi");
      await screen.findByText("Run details");
      expect(screen.queryByRole("link", { name: "Open MLflow" })).toBeNull();
      cleanup();
      mlflowConfigured = true;
      panel();
      ask("hi");
      await screen.findByText("Run details");
      const link = screen.getByRole("link", { name: "Open MLflow" });
      expect(link).toHaveAttribute("href", "https://mlflow.example.org/ui");
      expect(link).toHaveAttribute("target", "_blank");
    });
  });
});
