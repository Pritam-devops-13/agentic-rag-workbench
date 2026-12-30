import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import ChatPage from "./chat-page";

const authenticatedFetch = vi.fn();
const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  authenticatedFetch: (...args: unknown[]) => authenticatedFetch(...args),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const done = (extra: Record<string, unknown> = {}) => ({ model: "haiku", total_tokens: 15, input_tokens: 11, output_tokens: 4, style: "balanced", latency_s: 2.1, cached: false, ...extra });
function answer(data = done()): Response {
  const body = `event: token\ndata: ${JSON.stringify({ content: "Done." })}\n\nevent: done\ndata: ${JSON.stringify(data)}\n\n`;
  return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}
const bodies = () => authenticatedFetch.mock.calls.map((call) => JSON.parse(String((call[1] as RequestInit).body)));
async function send(text: string) {
  fireEvent.change(screen.getByPlaceholderText("Message the assistant…"), { target: { value: text } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send" })); });
  await screen.findAllByText("Done.");
}
const tray = async () => { await screen.findByRole("button", { name: /haiku/ }); return within(screen.getByRole("group", { name: "Chat settings" })); }; // the panel at the right is open to start with

beforeEach(() => {
  authenticatedFetch.mockReset();
  apiRequest.mockReset();
  window.localStorage.clear();
  apiRequest.mockImplementation(async (path: string) => (path === "/chat/models" ? { default: "haiku", models: ["haiku", "luna"] } : { items: [], next_cursor: null, has_more: false }));
  authenticatedFetch.mockImplementation(async () => answer());
});
afterEach(cleanup);

describe("Chat reply style", () => {
  it("is on Balanced to start, and sends it with the question", async () => {
    render(<ChatPage />);
    expect(await screen.findByRole("button", { name: /haiku/ })).toHaveTextContent("Balanced");
    await send("hi");
    expect(bodies()[0]).toMatchObject({ style: "balanced" });
    expect(bodies()[0].custom).toBeUndefined();
  });

  it("offers Precise, Balanced, Creative and Custom in plain words, with no technical terms", async () => {
    render(<ChatPage />);
    const t = await tray();
    for (const name of ["Precise", "Balanced", "Creative", "Custom"]) expect(t.getByRole("radio", { name: new RegExp(`^${name}`) })).toBeInTheDocument();
    expect(t.getByText(/Short, focused and consistent/)).toBeInTheDocument();
    expect(screen.queryByText(/temperature|top p|top_p|top k|max tokens/i)).toBeNull();
  });

  it("sends the preset chosen and remembers it in this browser", async () => {
    render(<ChatPage />);
    fireEvent.click((await tray()).getByRole("radio", { name: /^Precise/ }));
    expect(screen.getByRole("button", { name: /haiku/ })).toHaveTextContent("Precise");
    await send("hi");
    expect(bodies()[0]).toMatchObject({ style: "precise" });
    cleanup();
    render(<ChatPage />);
    expect(await screen.findByRole("button", { name: /haiku/ })).toHaveTextContent("Precise");
  });

  it("shows Custom's controls only for Custom, in plain words, and every slider can be moved at once", async () => {
    render(<ChatPage />);
    const t = await tray();
    expect(t.queryByRole("group", { name: "Custom settings" })).toBeNull();
    fireEvent.click(t.getByRole("radio", { name: /^Custom/ }));
    const custom = within(screen.getByRole("group", { name: "Custom settings" }));
    for (const label of ["Creativity", "Variety of wording", "Reply length"]) expect(custom.getByLabelText(label)).toBeEnabled(); // no tick box to untick first
    expect(custom.queryByRole("checkbox")).toBeNull();
    expect(screen.queryByText(/model's default|Model default/)).toBeNull();
  });

  it("starts the sliders where a sensible answer is, and says them in words", async () => {
    render(<ChatPage />);
    const t = await tray();
    fireEvent.click(t.getByRole("radio", { name: /^Custom/ }));
    expect(t.getByLabelText("Creativity")).toHaveValue("0.8");
    expect(t.getByLabelText("Variety of wording")).toHaveValue("0.9");
    expect(t.getByLabelText("Reply length")).toHaveValue("1024");
    expect(t.getByText("about 770 words at most")).toBeInTheDocument();
  });

  it("sends all three Custom values, as moved", async () => {
    render(<ChatPage />);
    const t = await tray();
    fireEvent.click(t.getByRole("radio", { name: /^Custom/ }));
    fireEvent.change(t.getByLabelText("Creativity"), { target: { value: "0.3" } });
    fireEvent.change(t.getByLabelText("Reply length"), { target: { value: "512" } });
    expect(t.getByText("about 380 words at most")).toBeInTheDocument(); // words, not tokens
    await send("hi");
    expect(bodies()[0]).toMatchObject({ style: "custom", custom: { temperature: 0.3, top_p: 0.9, max_tokens: 512 } });
  });

  it("tells a person up front that some models use only one of creativity and variety", async () => {
    render(<ChatPage />);
    const t = await tray();
    fireEvent.click(t.getByRole("radio", { name: /^Custom/ }));
    expect(t.getByText(/Some models use only one of these two/)).toBeInTheDocument();
  });

  it("puts the sliders back where they start, staying on Custom", async () => {
    render(<ChatPage />);
    const t = await tray();
    fireEvent.click(t.getByRole("radio", { name: /^Custom/ }));
    fireEvent.change(t.getByLabelText("Creativity"), { target: { value: "0.1" } });
    fireEvent.click(t.getByRole("button", { name: "Reset sliders" }));
    expect(t.getByLabelText("Creativity")).toHaveValue("0.8");
    expect(t.getByRole("radio", { name: /^Custom/ })).toBeChecked();
  });

  it("gives each style a card with an icon, a plain description and a short tag, and marks the chosen one", async () => {
    render(<ChatPage />);
    const t = await tray();
    const precise = t.getByRole("radio", { name: /^Precise/ }).closest("label") as HTMLElement;
    expect(within(precise).getByText("Short · consistent")).toBeInTheDocument();
    expect(precise.querySelector("svg")).not.toBeNull();
    expect(t.getByRole("radio", { name: /^Balanced/ }).closest("label")).toHaveClass("is-on");
    fireEvent.click(t.getByRole("radio", { name: /^Creative/ }));
    expect(t.getByRole("radio", { name: /^Creative/ }).closest("label")).toHaveClass("is-on");
    expect(t.getByRole("radio", { name: /^Balanced/ }).closest("label")).not.toHaveClass("is-on");
  });

  it("forgets a remembered style that does not fit, and keeps what does", async () => {
    window.localStorage.setItem("chat-reply-style", JSON.stringify({ style: "custom", custom: { temperature: 9, top_p: 0.5, max_tokens: 100 } }));
    render(<ChatPage />);
    await tray();
    await send("hi");
    expect(bodies()[0]).toMatchObject({ style: "custom", custom: { temperature: 0.8, top_p: 0.5, max_tokens: 96 } }); // 9 is out of range: where it starts; 100 put on the slider's step
  });

  it("never lets a slider stop a question from being sent", async () => {
    render(<ChatPage />);
    const t = await tray();
    fireEvent.click(t.getByRole("radio", { name: /^Custom/ }));
    fireEvent.change(t.getByLabelText("Reply length"), { target: { value: "100" } }); // off its step
    await send("hi");
    expect(bodies()).toHaveLength(1);
    expect(bodies()[0].custom.max_tokens).toBe(96);
  });

  it("is a panel at the left of the conversation, starting below the header and level with the chat, not in the composer", async () => {
    render(<ChatPage />);
    const panel = (await tray(), screen.getByRole("group", { name: "Chat settings" }));
    expect(panel.closest("form")).toBeNull();
    expect(panel.closest("header")).toBeNull();
    const body = panel.parentElement as HTMLElement;
    expect(body).toHaveClass("chat-body--settings"); // beside the conversation, in the same row
    expect(body.previousElementSibling?.tagName).toBe("HEADER"); // under the header, not beside it
    expect(Array.from(body.children).map((child) => child.tagName === "ASIDE" ? "settings" : "conversation")).toEqual(["settings", "conversation"]); // at the left
  });

  it("is closed with its close button or with the chip, and opened again with the chip", async () => {
    render(<ChatPage />);
    let t = await tray();
    fireEvent.click(t.getByRole("button", { name: "Close settings" }));
    expect(screen.queryByRole("group", { name: "Chat settings" })).toBeNull();
    const chip = screen.getByRole("button", { name: /haiku/ });
    expect(chip).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(chip);
    t = within(screen.getByRole("group", { name: "Chat settings" }));
    expect(screen.getByRole("button", { name: /haiku/ })).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(screen.getByRole("button", { name: /haiku/ }));
    expect(screen.queryByRole("group", { name: "Chat settings" })).toBeNull();
  });

  it("closes with Escape and keeps the settings that were chosen", async () => {
    render(<ChatPage />);
    fireEvent.click((await tray()).getByRole("radio", { name: /^Creative/ }));
    fireEvent.keyDown(screen.getByRole("group", { name: "Chat settings" }), { key: "Escape" });
    expect(screen.queryByRole("group", { name: "Chat settings" })).toBeNull();
    expect(screen.getByRole("button", { name: /haiku/ })).toHaveTextContent("Creative");
  });

  it("remembers whether the panel was left open or closed", async () => {
    render(<ChatPage />);
    fireEvent.click((await tray()).getByRole("button", { name: "Close settings" }));
    cleanup();
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });
    expect(screen.queryByRole("group", { name: "Chat settings" })).toBeNull();
  });

  it("starts closed on a narrow screen, where it would cover the chat, and opens from the chip", async () => {
    Object.defineProperty(window, "matchMedia", { configurable: true, writable: true, value: (query: string) => ({ matches: false, media: query, addEventListener() {}, removeEventListener() {} }) });
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });
    expect(screen.queryByRole("group", { name: "Chat settings" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /haiku/ }));
    expect(screen.getByRole("group", { name: "Chat settings" })).toBeInTheDocument();
    Reflect.deleteProperty(window, "matchMedia"); // jsdom has none: put it back as it was
  });

  it("has no conversation list beside the chat, and no settings in the composer", async () => {
    render(<ChatPage />);
    await tray();
    expect(document.querySelector(".conversation-rail")).toBeNull();
    const composer = screen.getByPlaceholderText("Message the assistant…").closest("form") as HTMLElement;
    expect(within(composer).queryByRole("button", { name: /haiku/ })).toBeNull();
  });
});

describe("Chat after a failed answer", () => {
  it("leaves no empty answer behind, and the next question goes through with a clean history", async () => {
    authenticatedFetch.mockImplementationOnce(async () => new Response(`event: error\ndata: ${JSON.stringify({ message: "The model could not answer. Reference: r1" })}\n\n`, { status: 200, headers: { "Content-Type": "text/event-stream" } }));
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });
    fireEvent.change(screen.getByPlaceholderText("Message the assistant…"), { target: { value: "first" } });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send" })); });
    expect(await screen.findByRole("alert")).toHaveTextContent("The model could not answer");
    expect(screen.queryByText("Assistant")).toBeNull(); // no empty answer is left where the failed one was
    expect(screen.getByText("first")).toBeInTheDocument(); // the question stays, so the person can see what to ask again
  });

  it("sends the next question with no empty turn in its history", async () => {
    authenticatedFetch.mockImplementationOnce(async () => new Response(`event: error\ndata: ${JSON.stringify({ message: "The model could not answer. Reference: r1" })}\n\n`, { status: 200, headers: { "Content-Type": "text/event-stream" } }));
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });
    fireEvent.change(screen.getByPlaceholderText("Message the assistant…"), { target: { value: "first" } });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send" })); });
    await screen.findByRole("alert");
    await send("second");
    const history = bodies()[1].history as Array<{ content: string }>;
    expect(history.every((turn) => turn.content.trim() !== "")).toBe(true);
    expect(history).toEqual([]); // the failed exchange is not carried
  });
});

describe("Chat ignored settings", () => {
  it("says so under the answer when the model would not take variety of wording with creativity", async () => {
    authenticatedFetch.mockImplementation(async () => answer(done({ ignored_settings: ["top_p"] })));
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });
    await send("hi");
    expect(screen.getByText("Variety of wording was not applied: this model accepts only one of creativity and variety.")).toBeInTheDocument();
  });

  it("says nothing when every setting was used", async () => {
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });
    await send("hi");
    expect(screen.queryByText(/was not applied/)).toBeNull();
  });
});

describe("Chat tokens", () => {
  it("shows under each answer what it used: sent and written, the style and the time", async () => {
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });
    await send("hi");
    expect(screen.getByText("haiku · Balanced · 15 tokens (11 sent, 4 written) · 2.1s")).toBeInTheDocument();
  });

  it("shows just the total when the provider gave no split, and says when it was cached", async () => {
    authenticatedFetch.mockImplementation(async () => answer(done({ input_tokens: null, output_tokens: null, style: null, cached: true })));
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });
    await send("hi");
    expect(screen.getByText("haiku · 15 tokens · 2.1s · cached")).toBeInTheDocument();
  });

  it("totals this chat's tokens above the conversation, answer by answer", async () => {
    render(<ChatPage />);
    await screen.findByRole("button", { name: /haiku/ });
    expect(screen.queryByLabelText("Tokens used in this chat")).toBeNull();
    await send("one");
    expect(screen.getByLabelText("Tokens used in this chat")).toHaveTextContent("This chat: 1 answer · 15 tokens");
    await send("two");
    expect(screen.getByLabelText("Tokens used in this chat")).toHaveTextContent("This chat: 2 answers · 30 tokens");
  });
});

describe("Chat page layout", () => {
  it("has one compact header: the title and the tabs together, with no eyebrow and no subtitle", async () => {
    render(<ChatPage />);
    const header = (await screen.findByRole("heading", { name: "Chat", level: 1 })).closest("header") as HTMLElement;
    expect(within(header).getByRole("navigation", { name: "Chat modes" })).toBeInTheDocument();
    expect(screen.queryByText("AI workspace")).toBeNull();
    expect(screen.queryByText("Ask a question or continue a conversation.")).toBeNull();
  });

  it("puts the notice under the composer, not in the header", async () => {
    apiRequest.mockImplementation(async (path: string) => {
      if (path === "/chat/models") return { default: "haiku", models: ["haiku", "luna"] };
      if (path === "/chat-review/notice") return { enabled: true, text: "Administrators may open your chats." };
      return { items: [], next_cursor: null, has_more: false };
    });
    render(<ChatPage />);
    const notice = await screen.findByText("Administrators may open your chats.");
    const composer = screen.getByPlaceholderText("Message the assistant…").closest("form") as HTMLElement;
    expect(composer.compareDocumentPosition(notice) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy(); // after the composer
    expect(notice.closest("header")).toBeNull();
  });
});

describe("Chat page wording", () => {
  it("calls the tabs New chat and History, not 'streaming' and 'history + sharing'", async () => {
    render(<ChatPage />);
    const tabs = within(await screen.findByRole("navigation", { name: "Chat modes" }));
    expect(tabs.getByRole("button", { name: "New chat" })).toBeInTheDocument();
    expect(tabs.getByRole("button", { name: "History" })).toBeInTheDocument();
    expect(screen.queryByText("streaming")).toBeNull();
  });
});
