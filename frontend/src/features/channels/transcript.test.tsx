import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { formatDateTime } from "@/lib/format";
import type { ChannelMessage } from "@/lib/channels";

import { Transcript } from "./transcript";

let labels: Record<string, string> = {};
vi.mock("@/lib/api", () => ({ apiRequest: async () => ({ labels }) }));

const question = (seq: number, email: string | null = "ada@example.com", content = `question ${seq}`): ChannelMessage => ({ seq, role: "user", content, created_at: "2026-11-02T10:00:00Z", author_email: email, model: null, citations: [] });
const answer = (seq: number, extra: Partial<ChannelMessage> = {}): ChannelMessage => ({ seq, role: "assistant", content: `answer ${seq}`, created_at: "2026-11-02T10:00:05Z", author_email: null, model: "gpt-4o", citations: [], ...extra });

const props = { hasMore: false, loadingEarlier: false, earlierFailure: null, onLoadEarlier: vi.fn(async () => true), pending: null, me: "ada@example.com", unsaved: [] };

afterEach(cleanup);

describe("Transcript content", () => {
  it("names the model of an answer by what its provider calls it", async () => {
    labels = { "gpt-4o": "gpt-4o-2024-08-06" };
    render(<Transcript {...props} messages={[answer(2)]} />);
    expect(await screen.findByText("gpt-4o-2024-08-06")).toBeInTheDocument();
    labels = {};
  });

  it("shows who asked and when, and the model and the sources of each answer", () => {
    render(<Transcript {...props} messages={[
      question(1, "bob@example.com"),
      answer(2, { citations: [{ filename: "leave.pdf", location: "Section 2", document_id: "d1", version: 3, page_number: 4 }, { filename: "faq.md", location: "Intro", document_id: "d2", version: 1, page_number: null }] })
    ]} />);
    const [first, second] = screen.getAllByRole("article");
    expect(within(first).getByText("bob@example.com")).toBeInTheDocument();
    expect(within(first).getByText(formatDateTime("2026-11-02T10:00:00Z"))).toBeInTheDocument();
    expect(within(first).getByText("question 1")).toBeInTheDocument();
    expect(within(second).getByText("gpt-4o")).toBeInTheDocument();
    expect(within(second).getByText("answer 2")).toBeInTheDocument();
    expect(within(second).getByText("Sources")).toBeInTheDocument();
    expect(within(second).getByText("[1] leave.pdf · Page 4 · v3")).toBeInTheDocument();
    expect(within(second).getByText("[2] faq.md · Intro · v1")).toBeInTheDocument();
  });

  it("lists the passages an answer cites as its sources and keeps the others apart, under the numbers the answer uses", () => {
    const cite = (filename: string, cited: boolean) => ({ filename, location: "Intro", document_id: filename, version: 1, page_number: null, cited });
    render(<Transcript {...props} messages={[answer(2, { citations: [cite("a.md", false), cite("b.md", true), cite("c.md", false)] })]} />);
    expect(screen.getByText("Sources")).toBeInTheDocument();
    expect(screen.getByText("[2] b.md · Intro · v1")).toBeInTheDocument();
    const more = screen.getByText("Also searched, not cited in the answer (2)").closest("details")!;
    expect(more).not.toHaveAttribute("open");
    expect(within(more).getByText("[1] a.md · Intro · v1")).toBeInTheDocument();
    expect(within(more).getByText("[3] c.md · Intro · v1")).toBeInTheDocument();
  });

  it("calls the list Searched, and says so, under an answer that cites none of its passages", () => {
    const cite = (filename: string) => ({ filename, location: "Intro", document_id: filename, version: 1, page_number: null, cited: false });
    render(<Transcript {...props} messages={[answer(2, { citations: [cite("a.md"), cite("b.md")] })]} />);
    expect(screen.getByText("Searched")).toBeInTheDocument();
    expect(screen.getByText("None of these passages is cited in the answer.")).toBeInTheDocument();
    expect(screen.queryByText("Sources")).toBeNull();
    expect(screen.getByText("[1] a.md · Intro · v1")).toBeInTheDocument();
    expect(screen.getByText("[2] b.md · Intro · v1")).toBeInTheDocument();
  });

  it("shows the answer's formatting through the chat's message renderer", () => {
    render(<Transcript {...props} messages={[answer(2, { content: "Take **ten** days." })]} />);
    expect(screen.getByText("ten").tagName).toBe("STRONG");
  });

  it("names a question whose author was erased without an address", () => {
    render(<Transcript {...props} messages={[question(1, null)]} />);
    expect(screen.getByText("A former member")).toBeInTheDocument();
  });

  it("shows no Sources list under an answer that cites nothing", () => {
    render(<Transcript {...props} messages={[answer(2)]} />);
    expect(screen.queryByText("Sources")).toBeNull();
  });

  it("shows the question being answered at once, under this person's address", () => {
    render(<Transcript {...props} messages={[]} pending="How many days?" />);
    expect(screen.getByText("How many days?")).toBeInTheDocument();
    expect(screen.getByText("ada@example.com")).toBeInTheDocument();
    expect(screen.getByText(/searching this workspace/i)).toBeInTheDocument();
  });

  it("says plainly that an answer that was not saved is not seen by the others", () => {
    render(<Transcript {...props} messages={[]} unsaved={[{ key: 1, question: "Why?", answer: "Because.", model: "gpt-4o", citations: [] }]} />);
    expect(screen.getByText("Why?")).toBeInTheDocument();
    expect(screen.getByText("Because.")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(/not saved in the channel, so the other members cannot see it/i);
  });

  it("offers earlier messages only when there are some, and says when they could not be read", () => {
    const { rerender } = render(<Transcript {...props} messages={[question(5)]} />);
    expect(screen.queryByRole("button", { name: "Load earlier messages" })).toBeNull();
    rerender(<Transcript {...props} messages={[question(5)]} hasMore earlierFailure={{ kind: "unavailable", message: "Channels are temporarily unavailable." }} />);
    expect(screen.getByRole("button", { name: "Load earlier messages" })).toBeEnabled();
    expect(screen.getByRole("alert")).toHaveTextContent("Channels are temporarily unavailable.");
    rerender(<Transcript {...props} messages={[question(5)]} hasMore loadingEarlier />);
    expect(screen.getByRole("button", { name: "Loading…" })).toBeDisabled();
  });

  it("asks for earlier messages", () => {
    const onLoadEarlier = vi.fn(async () => true);
    render(<Transcript {...props} messages={[question(5)]} hasMore onLoadEarlier={onLoadEarlier} />);
    fireEvent.click(screen.getByRole("button", { name: "Load earlier messages" }));
    expect(onLoadEarlier).toHaveBeenCalledTimes(1);
  });
});

describe("Transcript scrolling", () => {
  /** jsdom has no layout: give the box a size and a scroll position that can be read and set. */
  function layout(box: HTMLElement) {
    const state = { top: 0, height: 1000 };
    Object.defineProperty(box, "scrollHeight", { configurable: true, get: () => state.height });
    Object.defineProperty(box, "clientHeight", { configurable: true, get: () => 400 });
    Object.defineProperty(box, "scrollTop", { configurable: true, get: () => state.top, set: (value: number) => { state.top = value; } });
    return state;
  }

  it("keeps the end in view when a message arrives and the reader is at the bottom", () => {
    const { rerender } = render(<Transcript {...props} messages={[question(1), answer(2)]} />);
    const box = screen.getByRole("log");
    const view = layout(box);
    view.top = 600; // at the end of 1000 high, 400 visible
    fireEvent.scroll(box);
    view.height = 1200;
    rerender(<Transcript {...props} messages={[question(1), answer(2), question(3)]} />);
    expect(view.top).toBe(1200);
  });

  it("leaves a reader who scrolled up where they are", () => {
    const { rerender } = render(<Transcript {...props} messages={[question(1), answer(2)]} />);
    const box = screen.getByRole("log");
    const view = layout(box);
    view.top = 100;
    fireEvent.scroll(box);
    view.height = 1200;
    rerender(<Transcript {...props} messages={[question(1), answer(2), question(3), answer(4)]} />);
    expect(view.top).toBe(100);
  });

  it("brings the reader to the end when they ask, even from further up", () => {
    const { rerender } = render(<Transcript {...props} messages={[question(1), answer(2)]} />);
    const box = screen.getByRole("log");
    const view = layout(box);
    view.top = 100;
    fireEvent.scroll(box);
    view.height = 1300;
    rerender(<Transcript {...props} messages={[question(1), answer(2)]} pending="my question" />);
    expect(view.top).toBe(1300);
  });

  it("goes back to following the end once the reader scrolls down again", () => {
    const { rerender } = render(<Transcript {...props} messages={[question(1)]} />);
    const box = screen.getByRole("log");
    const view = layout(box);
    view.top = 100;
    fireEvent.scroll(box);
    view.top = 590;
    fireEvent.scroll(box);
    view.height = 1500;
    rerender(<Transcript {...props} messages={[question(1), answer(2)]} />);
    expect(view.top).toBe(1500);
  });

  it("keeps what the reader was looking at in place when earlier messages are put in front", async () => {
    const onLoadEarlier = vi.fn(async () => true);
    const { rerender } = render(<Transcript {...props} messages={[question(5), answer(6)]} hasMore onLoadEarlier={onLoadEarlier} />);
    const box = screen.getByRole("log");
    const view = layout(box);
    view.top = 0;
    fireEvent.scroll(box);
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Load earlier messages" })); });
    view.height = 1800; // 800 pixels of older messages were added above
    rerender(<Transcript {...props} messages={[question(3), answer(4), question(5), answer(6)]} hasMore onLoadEarlier={onLoadEarlier} />);
    expect(view.top).toBe(800);
  });
});
