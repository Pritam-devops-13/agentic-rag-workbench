import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AgentPanel } from "./run-panels";
import { done, sse } from "./stream-fixtures";

const apiRequest = vi.fn();
const authenticatedFetch = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args),
  authenticatedFetch: (...args: unknown[]) => authenticatedFetch(...args)
}));

// What the closing frame of the run adds to a plain answer.
let reply: Record<string, unknown>;
const bodies = () => authenticatedFetch.mock.calls.filter((call) => call[0] === "/chat/agent/stream").map((call) => JSON.parse(String((call[1] as RequestInit).body)));

beforeEach(() => {
  apiRequest.mockReset();
  authenticatedFetch.mockReset();
  window.localStorage.clear();
  reply = {};
  apiRequest.mockImplementation(async (path: string) => {
    if (path === "/chat/models") return { default: "luna", models: ["haiku", "luna"] };
    if (path === "/agents") return [];
    return {};
  });
  authenticatedFetch.mockImplementation(async () => sse(done(reply)));
});
afterEach(cleanup);

async function run(text = "Explain this") {
  fireEvent.change(screen.getByLabelText("Task"), { target: { value: text } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Run agent" })); });
  await screen.findByText("Agent done");
}
const open = async () => {
  render(<AgentPanel />);
  const summary = await screen.findByText(/How should it answer\?/, { selector: "summary" });
  fireEvent.click(summary);
  return within(summary.closest("details") as HTMLElement);
};

describe("Agent chat reply style", () => {
  it("starts on the agent's own, which sends nothing, so an agent runs as its author made it", async () => {
    render(<AgentPanel />);
    expect(await screen.findByText(/How should it answer\?/, { selector: "summary" })).toBeInTheDocument();
    expect(screen.getByText("Agent's own", { selector: "summary strong" })).toBeInTheDocument();
    await run();
    expect(bodies()[0].style).toBeUndefined();
    expect(bodies()[0].custom).toBeUndefined();
  });

  it("is tucked away until opened, and offers the agent's own beside Precise, Balanced, Creative and Custom", async () => {
    render(<AgentPanel />);
    const details = (await screen.findByText(/How should it answer\?/, { selector: "summary" })).closest("details") as HTMLDetailsElement;
    expect(details.open).toBe(false);
    fireEvent.click(screen.getByText(/How should it answer\?/, { selector: "summary" }));
    const t = within(details);
    for (const name of ["Agent's own", "Precise", "Balanced", "Creative", "Custom"]) expect(t.getByRole("radio", { name: new RegExp(`^${name}`) })).toBeInTheDocument();
    expect(t.getByRole("radio", { name: /^Agent's own/ })).toBeChecked();
    expect(t.getByText(/the settings it was tested with/)).toBeInTheDocument();
  });

  it("sends the style chosen and remembers it, apart from chat's", async () => {
    const t = await open();
    fireEvent.click(t.getByRole("radio", { name: /^Precise/ }));
    await run();
    expect(bodies()[0]).toMatchObject({ style: "precise" });
    expect(window.localStorage.getItem("agent-reply-style")).toContain("precise");
    expect(window.localStorage.getItem("chat-reply-style")).toBeNull();
    cleanup();
    render(<AgentPanel />);
    expect(await screen.findByText("Precise", { selector: "summary strong" })).toBeInTheDocument();
  });

  it("is not changed by a style chosen in chat: it stays the agent's own", async () => {
    window.localStorage.setItem("chat-reply-style", JSON.stringify({ style: "creative", custom: {} }));
    render(<AgentPanel />);
    await screen.findByText(/How should it answer\?/, { selector: "summary" });
    await run();
    expect(bodies()[0].style).toBeUndefined();
  });

  it("offers creativity and a length for Custom, but no variety of wording, which does not apply to an agent", async () => {
    const t = await open();
    fireEvent.click(t.getByRole("radio", { name: /^Custom/ }));
    const custom = within(screen.getByRole("group", { name: "Custom settings" }));
    expect(custom.getByLabelText("Creativity")).toBeEnabled();
    expect(custom.getByLabelText("Reply length")).toBeEnabled();
    expect(custom.queryByLabelText("Variety of wording")).toBeNull();
    expect(custom.getByText(/not to the steps that choose a tool or an agent/)).toBeInTheDocument();
  });

  it("sends only creativity and length for Custom, never variety of wording", async () => {
    const t = await open();
    fireEvent.click(t.getByRole("radio", { name: /^Custom/ }));
    fireEvent.change(screen.getByLabelText("Creativity"), { target: { value: "0.4" } });
    fireEvent.change(screen.getByLabelText("Reply length"), { target: { value: "512" } });
    await run();
    expect(bodies()[0]).toMatchObject({ style: "custom", custom: { temperature: 0.4, max_tokens: 512 } });
    expect(bodies()[0].custom.top_p).toBeUndefined();
  });

  it("says in the result which style the agent answered in, and nothing when it answered as its author made it", async () => {
    reply = { ...reply, style: "precise" };
    render(<AgentPanel />);
    await screen.findByText(/How should it answer\?/, { selector: "summary" });
    await run();
    expect(screen.getByText("Reply style: Precise")).toBeInTheDocument();
    cleanup();
    reply = { ...reply, style: null };
    render(<AgentPanel />);
    await screen.findByText(/How should it answer\?/, { selector: "summary" });
    await run();
    expect(screen.queryByText(/Reply style:/)).toBeNull();
  });
});
