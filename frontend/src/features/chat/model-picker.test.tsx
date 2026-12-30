import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AgentPanel } from "@/features/agents/run-panels";
import { done, sse } from "@/features/agents/stream-fixtures";

import ChatPage from "./chat-page";

const authenticatedFetch = vi.fn();
const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  authenticatedFetch: (...args: unknown[]) => authenticatedFetch(...args),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const TWO = { default: "luna", models: ["haiku", "luna"] };

function answer(): Response {
  const body = `event: token\ndata: ${JSON.stringify({ content: "Done." })}\n\nevent: done\ndata: ${JSON.stringify({ model: "haiku", total_tokens: 3, latency_s: 0.1, cached: false })}\n\n`;
  return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

const chatBodies = () => authenticatedFetch.mock.calls.map((call) => JSON.parse(String((call[1] as RequestInit).body)));
const agentBodies = () => authenticatedFetch.mock.calls.filter((call) => call[0] === "/chat/agent/stream").map((call) => JSON.parse(String((call[1] as RequestInit).body)));

async function sendChat(text: string) {
  fireEvent.change(screen.getByPlaceholderText("Message the assistant…"), { target: { value: text } });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
  });
  await screen.findAllByText("Done.");
}

function serve(models: unknown, agents: unknown[] = []) {
  apiRequest.mockImplementation(async (path: string) => {
    if (path === "/chat/models") {
      if (models === null) throw new Error("no list");
      return models;
    }
    if (path === "/agents") return agents;
    return { items: [], next_cursor: null, has_more: false };
  });
}

beforeEach(() => {
  authenticatedFetch.mockReset();
  apiRequest.mockReset();
  window.localStorage.clear();
  authenticatedFetch.mockImplementation(async () => answer());
});
afterEach(cleanup);

const openTray = async () => screen.findByRole("group", { name: "Chat settings" }); // the panel at the right is open to start with

describe("Model choice in chat", () => {
  it("shows the model in the header from the start, and offers the allowed models in a dropdown, on the server's default", async () => {
    serve(TWO);
    render(<ChatPage />);
    const chip = await screen.findByRole("button", { name: /luna/ });
    expect(chip).toHaveTextContent("Balanced");
    const select = (await openTray()).querySelector("select") as HTMLSelectElement;
    expect(within(screen.getByRole("group", { name: "Chat settings" })).getByRole("combobox", { name: "Model" })).toBe(select);
    expect(Array.from(select.options).map((option) => option.value)).toEqual(["haiku", "luna"]);
    expect(select.value).toBe("luna");
    expect(within(select.closest("section") as HTMLElement).queryByRole("radio")).toBeNull(); // a list that can grow, not a card for each
    await sendChat("hello");
    expect(chatBodies()[0].model).toBeUndefined(); // the server's default stays the server's
  });

  it("sends the model the person picks and remembers it for next time", async () => {
    serve(TWO);
    render(<ChatPage />);
    fireEvent.change(within(await openTray()).getByRole("combobox", { name: "Model" }), { target: { value: "haiku" } });
    expect(screen.getByRole("button", { name: /haiku/ })).toBeInTheDocument(); // the header follows
    await sendChat("hello");
    expect(chatBodies()[0]).toMatchObject({ question: "hello", model: "haiku" });
    cleanup();
    render(<ChatPage />);
    expect(await screen.findByRole("button", { name: /haiku/ })).toBeInTheDocument();
  });

  it("copes with a long list of models: every one is in the dropdown", async () => {
    const many = Array.from({ length: 25 }, (_, n) => `model-${n}`);
    serve({ default: "model-3", models: many });
    render(<ChatPage />);
    const select = within(await openTray()).getByRole("combobox", { name: "Model" }) as HTMLSelectElement;
    expect(select.options).toHaveLength(25);
    expect(select.value).toBe("model-3");
  });

  it("shows each model by its provider's own id, not the name this app uses, and still sends the name", async () => {
    serve({ default: "Luna_model", models: ["Haiku_model", "Luna_model"], labels: { Haiku_model: "claude-haiku-5-5", Luna_model: "gpt-6-luna" } });
    render(<ChatPage />);
    const chip = await screen.findByRole("button", { name: /gpt-6-luna/ });
    expect(chip).not.toHaveTextContent("Luna_model");
    const select = within(await openTray()).getByRole("combobox", { name: "Model" }) as HTMLSelectElement;
    expect(Array.from(select.options).map((option) => option.textContent)).toEqual(["claude-haiku-5-5", "gpt-6-luna"]);
    expect(Array.from(select.options).map((option) => option.value)).toEqual(["Haiku_model", "Luna_model"]); // what is sent is the name
    fireEvent.change(select, { target: { value: "Haiku_model" } });
    expect(screen.getByRole("button", { name: /claude-haiku-5-5/ })).toBeInTheDocument();
    await sendChat("hello");
    expect(chatBodies()[0]).toMatchObject({ model: "Haiku_model" });
  });

  it("falls back to the name for a model that has no provider id", async () => {
    serve({ default: "by-hand", models: ["by-hand", "Luna_model"], labels: { Luna_model: "gpt-6-luna" } });
    render(<ChatPage />);
    const select = within(await openTray()).getByRole("combobox", { name: "Model" }) as HTMLSelectElement;
    expect(Array.from(select.options).map((option) => option.textContent)).toEqual(["by-hand", "gpt-6-luna"]);
  });

  it("ignores a remembered model that is no longer allowed", async () => {
    window.localStorage.setItem("chat-model", "retired-model");
    serve(TWO);
    render(<ChatPage />);
    expect(await screen.findByRole("button", { name: /luna/ })).toBeInTheDocument();
    await sendChat("hello");
    expect(chatBodies()[0].model).toBeUndefined();
  });

  it("still shows the chip with a single model, and with no list at all, and still chats", async () => {
    serve({ default: "luna", models: ["luna"] });
    render(<ChatPage />);
    expect(await screen.findByRole("button", { name: /luna/ })).toBeInTheDocument();
    const tray = within(await openTray());
    expect(tray.queryByRole("combobox")).toBeNull(); // nothing to choose between: just its name
    expect(tray.getByText("luna")).toBeInTheDocument();
    cleanup();
    serve(null);
    render(<ChatPage />);
    await act(async () => {});
    expect(screen.getByRole("button", { name: /Model\s*Balanced/ })).toBeInTheDocument(); // the chip is there even with no list
    await sendChat("hello");
    expect(chatBodies()[0].model).toBeUndefined();
  });
});

describe("Model names in chat", () => {
  it("names the model under an answer by what its provider calls it", async () => {
    serve({ ...TWO, labels: { haiku: "claude-haiku-5-5", luna: "gpt-6-luna" } });
    render(<ChatPage />);
    await screen.findByRole("button", { name: /gpt-6-luna/ });
    await sendChat("hello");
    expect(screen.getByText(/^claude-haiku-5-5 · 3 tokens/)).toBeInTheDocument();
    expect(screen.queryByText(/^haiku · 3 tokens/)).toBeNull();
  });

  it("falls back to the name for an answer from a model the list has no id for", async () => {
    serve(TWO);
    render(<ChatPage />);
    await screen.findByRole("button", { name: /luna/ });
    await sendChat("hello");
    expect(screen.getByText(/^haiku · 3 tokens/)).toBeInTheDocument();
  });
});

describe("Model picker in agent chat", () => {
  beforeEach(() => authenticatedFetch.mockImplementation(async () => sse(done())));

  async function runAgent(text: string) {
    fireEvent.change(screen.getByLabelText("Task"), { target: { value: text } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Run agent" }));
    });
    await screen.findByText("Agent done");
  }

  it("starts on Auto, which sends no model so the server routes by intent", async () => {
    serve(TWO);
    render(<AgentPanel />);
    const picker = (await screen.findByLabelText("Model")) as HTMLSelectElement;
    expect(Array.from(picker.options).map((option) => option.value)).toEqual(["auto", "haiku", "luna"]);
    expect(picker.value).toBe("auto");
    await runAgent("Explain this");
    expect(agentBodies()[0].model).toBeUndefined();
  });

  it("sends a named model, overriding the routing", async () => {
    serve(TWO);
    render(<AgentPanel />);
    fireEvent.change(await screen.findByLabelText("Model"), { target: { value: "luna" } });
    await runAgent("Explain this");
    expect(agentBodies()[0]).toMatchObject({ question: "Explain this", model: "luna" });
  });

  it("keeps the agent's own model: the picker is locked and no model is sent", async () => {
    serve(TWO, [{ name: "billing", version: 3, model: "haiku" }]);
    render(<AgentPanel />);
    fireEvent.change(await screen.findByLabelText("Model"), { target: { value: "luna" } });
    fireEvent.change(await screen.findByLabelText("Agent"), { target: { value: "billing" } });
    expect(screen.getByLabelText("Model")).toBeDisabled();
    expect(screen.getByText("This agent always uses haiku.")).toBeInTheDocument();
    await runAgent("My invoice?");
    expect(agentBodies()[0].model).toBeUndefined();
  });
});
