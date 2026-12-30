import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import ChatPage from "./chat-page";

const authenticatedFetch = vi.fn();
const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  authenticatedFetch: (...args: unknown[]) => authenticatedFetch(...args),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const SOURCES = [
  { title: "Delhi schools reopen", url: "https://www.careerindia.com/news/a" },
  { title: "Top stories", url: "https://www.euronews.com/top" }
];

const frame = (event: string, data: unknown) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;

/** A response made of whole events, as the server sends a searched answer: a status, the answer, then done with its sources. */
function sse(...events: Array<[string, unknown]>) {
  return new Response(events.map(([event, data]) => frame(event, data)).join(""), { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

function models(searchable: string[]) {
  apiRequest.mockImplementation(async (path: string) => (path === "/chat/models" ? { default: "haiku", models: ["haiku", "luna"], web_search: searchable } : { items: [], next_cursor: null, has_more: false }));
}

async function ask(text: string) {
  fireEvent.change(screen.getByPlaceholderText("Message the assistant…"), { target: { value: text } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send" })); });
}

const sentBody = () => JSON.parse((authenticatedFetch.mock.calls[0][1] as { body: string }).body);

beforeEach(() => {
  authenticatedFetch.mockReset();
  apiRequest.mockReset();
  window.localStorage.clear();
});
afterEach(cleanup);

describe("Chat web search", () => {
  it("offers no switch when no model may search", async () => {
    models([]);
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });
    expect(screen.queryByRole("button", { name: "Search the web" })).toBeNull();
  });

  it("offers the switch for a model that may search, off at the start, and remembers it", async () => {
    models(["haiku"]);
    render(<ChatPage />);
    const toggle = await screen.findByRole("button", { name: "Search the web" });
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-pressed", "true");
    expect(window.localStorage.getItem("chat-web-search")).toBe("1");
  });

  it("sends web_search with the question only while the switch is on", async () => {
    models(["haiku"]);
    authenticatedFetch.mockImplementation(async () => sse(["done", { model: "haiku", total_tokens: 5, latency_s: 1 }]));
    render(<ChatPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Search the web" }));
    await ask("what is in the news");
    await waitFor(() => expect(authenticatedFetch).toHaveBeenCalled());
    expect(sentBody()).toMatchObject({ question: "what is in the news", web_search: true });
  });

  it("does not send it for a question asked without the switch", async () => {
    models(["haiku"]);
    authenticatedFetch.mockImplementation(async () => sse(["done", { model: "haiku", total_tokens: 5, latency_s: 1 }]));
    render(<ChatPage />);
    await screen.findByRole("button", { name: "Search the web" });
    await ask("hello");
    await waitFor(() => expect(authenticatedFetch).toHaveBeenCalled());
    expect(sentBody()).not.toHaveProperty("web_search");
  });

  it("shows the sources under the answer and opens them in the side panel", async () => {
    models(["haiku"]);
    authenticatedFetch.mockImplementation(async () =>
      sse(["status", { stage: "searching" }], ["token", { content: "Schools reopen today." }], ["done", { model: "haiku", total_tokens: 9, latency_s: 4, sources: SOURCES, web_search: { searches: 1, failed: false } }])
    );
    render(<ChatPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Search the web" }));
    await ask("news?");

    const button = await screen.findByRole("button", { name: /Sources/ }, { timeout: 4000 });
    expect(button).toHaveTextContent("careerindia.com · euronews.com");
    expect(screen.queryByRole("complementary", { name: "Sources" })).toBeNull();

    fireEvent.click(button);
    const panel = screen.getByRole("complementary", { name: "Sources" });
    expect(panel).toHaveTextContent("Delhi schools reopen");
    expect(screen.getAllByRole("link", { name: /Delhi schools reopen/ })[0]).toHaveAttribute("href", "https://www.careerindia.com/news/a");

    fireEvent.click(screen.getByRole("button", { name: "Close sources" }));
    expect(screen.queryByRole("complementary", { name: "Sources" })).toBeNull();
  });

  it("says so when the search itself failed", async () => {
    models(["haiku"]);
    authenticatedFetch.mockImplementation(async () => sse(["token", { content: "From what I know." }], ["done", { model: "haiku", total_tokens: 9, latency_s: 2, sources: [], web_search: { searches: 0, failed: true } }]));
    render(<ChatPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Search the web" }));
    await ask("news?");
    expect(await screen.findByText(/The web search did not work/, undefined, { timeout: 4000 })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Sources/ })).toBeNull();
  });

  it("says when personal details in the message were replaced before the model saw it", async () => {
    models([]);
    authenticatedFetch.mockImplementation(async () => sse(["token", { content: "Hello." }], ["done", { model: "haiku", total_tokens: 4, latency_s: 1, input_redactions: 2 }]));
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });
    await ask("my email is a@b.example");
    expect(await screen.findByText(/Personal details in your message were replaced/, undefined, { timeout: 4000 })).toBeInTheDocument();
  });

  it("says nothing of it for a message with nothing to replace", async () => {
    models([]);
    authenticatedFetch.mockImplementation(async () => sse(["token", { content: "Hello." }], ["done", { model: "haiku", total_tokens: 4, latency_s: 1 }]));
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });
    await ask("hello");
    await screen.findByText("Hello.", undefined, { timeout: 4000 });
    expect(screen.queryByText(/Personal details in your message/)).toBeNull();
  });

  it("shows the help message of a blocked question as the answer, with no pattern shown", async () => {
    models([]);
    authenticatedFetch.mockImplementation(async () => sse(["blocked", { reason: "unsafe_content", categories: ["self_harm"], matched_patterns: [], explanation: "", message: "I'm really sorry you're going through this. [findahelpline.com](https://findahelpline.com)" }]));
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });
    await ask("i want to kill myself");
    expect(await screen.findByText(/really sorry you're going through this/)).toBeInTheDocument();
    // The message is paced onto the page, so the link is a link once its last character is there.
    expect(await screen.findByRole("link", { name: "findahelpline.com" }, { timeout: 4000 })).toHaveAttribute("href", "https://findahelpline.com");
    expect(screen.queryByText(/matched/)).toBeNull();
  });
});

