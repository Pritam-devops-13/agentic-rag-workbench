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

/** A response whose frames the test sends one at a time: some text, then the way a stream ends badly. */
function controlled() {
  const encoder = new TextEncoder();
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const body = new ReadableStream<Uint8Array>({ start(c) { controller = c; } });
  const send = (event: string, data: unknown) => controller.enqueue(encoder.encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`));
  return {
    response: new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }),
    token: (content: string) => send("token", { content }),
    error: (data: Record<string, unknown>) => { send("error", data); controller.close(); },
    done: (data: Record<string, unknown>) => { send("done", data); controller.close(); },
    /** The response closes cleanly with no final event, as when a proxy ends it. */
    end: () => controller.close(),
    /** The connection breaks mid-body, as when the replica serving it is killed. */
    drop: () => controller.error(new TypeError("network error"))
  };
}

async function ask(text: string) {
  fireEvent.change(screen.getByPlaceholderText("Message the assistant…"), { target: { value: text } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send" })); });
}

const NOTE = /The answer was cut off before it finished/;

beforeEach(() => {
  authenticatedFetch.mockReset();
  apiRequest.mockReset();
  window.localStorage.clear();
  apiRequest.mockImplementation(async (path: string) => (path === "/chat/models" ? { default: "haiku", models: ["haiku"] } : { items: [], next_cursor: null, has_more: false }));
});
afterEach(cleanup);

describe("An answer that breaks off after part of it was shown", () => {
  it("keeps what arrived and says it was cut off, instead of showing an error over it", async () => {
    const stream = controlled();
    authenticatedFetch.mockResolvedValue(stream.response);
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });

    await ask("explain the gateway");
    act(() => stream.token("The gateway receives every request and "));
    act(() => stream.error({ message: "The answer was cut off before it finished.", interrupted: true, partial_chars: 39, status: 503, model: "haiku", total_tokens: 21, latency_s: 4.2, input_tokens: null, output_tokens: null }));

    await waitFor(() => expect(screen.getByText(NOTE)).toBeInTheDocument(), { timeout: 3000 });
    // The text is painted at a pace (hooks/use-smoothed-text.ts), as for a finished answer, so it is waited for.
    await waitFor(() => expect(document.querySelector(".md")?.textContent).toContain("The gateway receives every request"), { timeout: 3000 });
    expect(screen.queryByRole("alert")).toBeNull(); // not the error banner: the text is kept, with a note under it
    expect(screen.getByRole("button", { name: "Send" })).toBeInTheDocument(); // the composer is free again
  });

  it("keeps the saved conversation going: the next question continues it", async () => {
    const first = controlled();
    authenticatedFetch.mockResolvedValueOnce(first.response);
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });

    await ask("explain the gateway");
    act(() => first.token("The gateway receives "));
    act(() => first.error({ message: "cut off", interrupted: true, partial_chars: 21, status: 503, model: "haiku", total_tokens: 12, latency_s: 1, history_saved: true, conversation_id: "c".repeat(32), message_seq: 2 }));
    await waitFor(() => expect(screen.getByText(NOTE)).toBeInTheDocument(), { timeout: 3000 });

    const second = controlled();
    authenticatedFetch.mockResolvedValueOnce(second.response);
    await ask("and then?");

    const sent = JSON.parse((authenticatedFetch.mock.calls[1][1] as { body: string }).body) as Record<string, unknown>;
    expect(sent.conversation_id).toBe("c".repeat(32));
  });

  it("still shows a failure that came before any text as an error, with no empty bubble left behind", async () => {
    const stream = controlled();
    authenticatedFetch.mockResolvedValue(stream.response);
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });

    await ask("explain the gateway");
    act(() => stream.error({ message: "The model is not answering right now. Please try again shortly.", status: 503, retry_after: 10 }));

    expect(await screen.findByRole("alert")).toHaveTextContent("not answering right now");
    expect(screen.queryByText(NOTE)).toBeNull();
  });
});

describe("A stream that ends with no final event", () => {
  const SHOWN = /The gateway receives every request/;

  it("keeps the text and says it was cut off when the response closes without done or error", async () => {
    const stream = controlled();
    authenticatedFetch.mockResolvedValue(stream.response);
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });

    await ask("explain the gateway");
    act(() => stream.token("The gateway receives every request and "));
    act(() => stream.end());

    await waitFor(() => expect(screen.getByText(NOTE)).toBeInTheDocument(), { timeout: 3000 });
    await waitFor(() => expect(document.querySelector(".md")?.textContent).toMatch(SHOWN), { timeout: 3000 });
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByRole("button", { name: "Send" })).toBeInTheDocument();
  });

  it("says the same when the connection breaks in the middle of the answer, with no error banner over the text", async () => {
    const stream = controlled();
    authenticatedFetch.mockResolvedValue(stream.response);
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });

    await ask("explain the gateway");
    act(() => stream.token("The gateway receives every request and "));
    await waitFor(() => expect(document.querySelector(".md")?.textContent).toMatch(SHOWN), { timeout: 3000 }); // the words are in before the break
    act(() => stream.drop());

    await waitFor(() => expect(screen.getByText(NOTE)).toBeInTheDocument(), { timeout: 3000 });
    expect(screen.queryByRole("alert")).toBeNull();
    expect(document.querySelector(".md")?.textContent).toMatch(SHOWN);
  });

  it("shows an error, and no empty bubble, when it closes before a single word", async () => {
    const stream = controlled();
    authenticatedFetch.mockResolvedValue(stream.response);
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });

    await ask("explain the gateway");
    act(() => stream.end());

    expect(await screen.findByRole("alert")).toHaveTextContent("The connection closed before the answer started");
    expect(screen.queryByText(NOTE)).toBeNull();
    expect(document.querySelector(".md")).toBeNull();
  });

  it("does not flag an answer that ended with done", async () => {
    const stream = controlled();
    authenticatedFetch.mockResolvedValue(stream.response);
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });

    await ask("explain the gateway");
    act(() => stream.token("The gateway receives every request."));
    act(() => stream.done({ model: "haiku", total_tokens: 9, latency_s: 1 }));

    await waitFor(() => expect(document.querySelector(".md")?.textContent).toMatch(SHOWN), { timeout: 3000 });
    expect(screen.queryByText(NOTE)).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
