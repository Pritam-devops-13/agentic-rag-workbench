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

/** A response whose chunks the test sends one at a time, as a model would. */
function controlled() {
  const encoder = new TextEncoder();
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const body = new ReadableStream<Uint8Array>({ start(c) { controller = c; } });
  return {
    response: new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }),
    token: (content: string) => controller.enqueue(encoder.encode(`event: token\ndata: ${JSON.stringify({ content })}\n\n`)),
    done: () => { controller.enqueue(encoder.encode(`event: done\ndata: ${JSON.stringify({ model: "haiku", total_tokens: 9, latency_s: 1 })}\n\n`)); controller.close(); }
  };
}

/** The scrolling list, made to look like a tall one that is scrolled to `scrollTop`, with a spy on where it is told to go. */
function tallList(scrollTop: number) {
  const list = document.querySelector(".message-list") as HTMLElement;
  const scrollTo = vi.fn();
  Object.defineProperty(list, "scrollHeight", { configurable: true, value: 5000 });
  Object.defineProperty(list, "clientHeight", { configurable: true, value: 400 });
  Object.defineProperty(list, "scrollTop", { configurable: true, writable: true, value: scrollTop });
  Object.defineProperty(list, "scrollTo", { configurable: true, value: scrollTo });
  return { list, scrollTo, scrollTo_: (top: number) => { list.scrollTop = top; fireEvent.scroll(list); } };
}

async function ask(text: string) {
  fireEvent.change(screen.getByPlaceholderText("Message the assistant…"), { target: { value: text } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send" })); });
}

beforeEach(() => {
  authenticatedFetch.mockReset();
  apiRequest.mockReset();
  window.localStorage.clear();
  apiRequest.mockImplementation(async (path: string) => (path === "/chat/models" ? { default: "haiku", models: ["haiku"] } : { items: [], next_cursor: null, has_more: false }));
});
afterEach(cleanup);

describe("Chat streaming", () => {
  it("follows an answer down the list while the person is at the bottom", async () => {
    const stream = controlled();
    authenticatedFetch.mockResolvedValue(stream.response);
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });
    const { scrollTo } = tallList(4600);

    await ask("tell me a lot");
    act(() => stream.token("First part of a long answer. ".repeat(10)));

    await waitFor(() => expect(screen.getAllByText(/First part of a long answer/).length).toBeGreaterThan(0));
    expect(scrollTo).toHaveBeenCalledWith({ top: 5000, behavior: "instant" }); // instant: the list's own smooth scrolling would lag
    act(() => stream.done());
  });

  it("stops following once the person scrolls up to read, and resumes when they come back down", async () => {
    const stream = controlled();
    authenticatedFetch.mockResolvedValue(stream.response);
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });
    const { scrollTo, scrollTo_ } = tallList(4600);

    await ask("tell me a lot");
    act(() => stream.token("Alpha beta. ".repeat(20)));
    await waitFor(() => expect(scrollTo).toHaveBeenCalled());

    scrollTo_(300); // scrolled up to re-read something
    scrollTo.mockClear();
    act(() => stream.token("Gamma delta. ".repeat(20)));
    await waitFor(() => expect(document.querySelector(".md")?.textContent).toContain("Gamma delta."), { timeout: 3000 });
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(scrollTo).not.toHaveBeenCalled(); // not pulled back down

    scrollTo_(4600); // back at the bottom
    scrollTo.mockClear();
    act(() => stream.token("Epsilon zeta. ".repeat(20)));
    await waitFor(() => expect(scrollTo).toHaveBeenCalled(), { timeout: 3000 });
    act(() => stream.done());
  });

  it("follows again when the person sends a new question, even after scrolling up", async () => {
    const first = controlled();
    authenticatedFetch.mockResolvedValueOnce(first.response);
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });
    const { scrollTo, scrollTo_ } = tallList(4600);

    await ask("one");
    act(() => first.token("Answer one. "));
    await waitFor(() => expect(scrollTo).toHaveBeenCalled());
    act(() => first.done());
    await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeInTheDocument());

    scrollTo_(0);
    scrollTo.mockClear();
    const second = controlled();
    authenticatedFetch.mockResolvedValueOnce(second.response);
    await ask("two");

    await waitFor(() => expect(scrollTo).toHaveBeenCalled()); // sending asks to see the answer
    act(() => { second.token("Answer two. "); second.done(); });
  });

  describe("Jump to latest", () => {
    const jump = () => screen.queryByRole("button", { name: /jump to latest/i });

    async function readingHigherUp() {
      const stream = controlled();
      authenticatedFetch.mockResolvedValueOnce(stream.response);
      render(<ChatPage />);
      await screen.findByRole("button", { name: /haiku/ });
      const list = tallList(4600);
      await ask("tell me a lot");
      act(() => stream.token("Alpha beta. ".repeat(20)));
      await waitFor(() => expect(list.scrollTo).toHaveBeenCalled());
      list.scrollTo_(300); // scrolled up to re-read something
      list.scrollTo.mockClear();
      return { stream, ...list };
    }

    it("is not offered while the person is at the bottom", async () => {
      const stream = controlled();
      authenticatedFetch.mockResolvedValueOnce(stream.response);
      render(<ChatPage />);
      await screen.findByRole("button", { name: /haiku/ });
      const { scrollTo } = tallList(4600);

      await ask("tell me a lot");
      act(() => stream.token("Alpha beta. ".repeat(20)));
      await waitFor(() => expect(scrollTo).toHaveBeenCalled());

      expect(jump()).toBeNull();
      act(() => stream.done());
    });

    it("is offered as soon as the person scrolls away from the bottom, even with nothing new below, and goes when they return", async () => {
      const { stream, scrollTo_ } = await readingHigherUp();

      expect(jump()).toBeInTheDocument(); // scrolled up: no new text has arrived since, and it is still there to go back down
      scrollTo_(4600);
      expect(jump()).toBeNull();
      act(() => stream.done());
    });

    it("is offered after the answer has finished and nothing more is coming, and takes the person back down", async () => {
      const stream = controlled();
      authenticatedFetch.mockResolvedValueOnce(stream.response);
      render(<ChatPage />);
      await screen.findByRole("button", { name: /haiku/ });
      const { scrollTo, scrollTo_ } = tallList(4600);
      await ask("tell me a lot");
      act(() => { stream.token("The whole answer. ".repeat(10)); stream.done(); });
      await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeInTheDocument()); // the stream has ended
      const whole = "The whole answer. ".repeat(10).trim();
      await waitFor(() => expect(document.querySelector(".md")?.textContent?.trim()).toBe(whole), { timeout: 3000 }); // every character showing
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 60)); }); // and the page has finished with it
      expect(jump()).toBeNull();

      scrollTo_(300); // the person scrolls up to re-read, after everything has arrived
      scrollTo.mockClear();

      fireEvent.click(await screen.findByRole("button", { name: /jump to latest/i }));

      expect(scrollTo).toHaveBeenCalledWith({ top: 5000, behavior: "smooth" });
      expect(jump()).toBeNull();
    });

    it("appears when new text arrives below while the person is reading higher up", async () => {
      const { stream } = await readingHigherUp();

      act(() => stream.token("Gamma delta. ".repeat(20)));

      expect(await screen.findByRole("button", { name: /jump to latest/i })).toBeInTheDocument();
      act(() => stream.done());
    });

    it("brings the person to the newest text and carries on following it", async () => {
      const { stream, scrollTo } = await readingHigherUp();
      act(() => stream.token("Gamma delta. ".repeat(20)));
      fireEvent.click(await screen.findByRole("button", { name: /jump to latest/i }));

      expect(scrollTo).toHaveBeenCalledWith({ top: 5000, behavior: "smooth" });
      expect(jump()).toBeNull();
      scrollTo.mockClear();
      act(() => stream.token("Epsilon zeta. ".repeat(20)));
      await waitFor(() => expect(scrollTo).toHaveBeenCalledWith({ top: 5000, behavior: "instant" }), { timeout: 3000 });
      act(() => stream.done());
    });

    it("goes away when the person scrolls back to the bottom themselves", async () => {
      const { stream, scrollTo_ } = await readingHigherUp();
      act(() => stream.token("Gamma delta. ".repeat(20)));
      await screen.findByRole("button", { name: /jump to latest/i });

      scrollTo_(4600);

      expect(jump()).toBeNull();
      act(() => stream.done());
    });

    it("is gone when a new question is sent", async () => {
      const { stream } = await readingHigherUp();
      act(() => stream.token("Gamma delta. ".repeat(20)));
      await screen.findByRole("button", { name: /jump to latest/i });
      act(() => stream.done());
      await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeInTheDocument());
      authenticatedFetch.mockResolvedValueOnce(controlled().response);

      await ask("and another");

      expect(jump()).toBeNull();
    });

    it("sits outside the list that announces what is added to it, so it is not read out each time", async () => {
      const { stream } = await readingHigherUp();
      act(() => stream.token("Gamma delta. ".repeat(20)));

      const button = await screen.findByRole("button", { name: /jump to latest/i });

      expect(button.closest("[aria-live]")).toBeNull();
      act(() => stream.done());
    });
  });

  it("shows how long the wait has been once an answer is slow to start, and not before", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const stream = controlled();
      authenticatedFetch.mockResolvedValue(stream.response);
      render(<ChatPage />);
      await screen.findByRole("button", { name: /haiku/ });
      await ask("slow one");

      expect(screen.queryByText(/Waiting for the model/)).toBeNull();
      await act(async () => { vi.advanceTimersByTime(6000); });
      expect(screen.getByText(/Waiting for the model… 6 s/)).toBeInTheDocument();

      act(() => stream.token("Finally."));
      await waitFor(() => expect(screen.queryByText(/Waiting for the model/)).toBeNull()); // gone as soon as text arrives
      act(() => stream.done());
    } finally {
      vi.useRealTimers();
    }
  });
});
