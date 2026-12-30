import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type { AskResult, Channel, ChannelMessage, ChannelTranscript } from "@/lib/channels";

import { useChannel, useChannelList, useWorkspaces } from "./use-channels";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const channel = (overrides: Partial<Channel> = {}): Channel => ({
  id: "c1",
  project_id: "p1",
  title: "Leave policy",
  message_count: 0,
  created_at: "2026-11-02T09:00:00Z",
  updated_at: "2026-11-02T09:00:00Z",
  can: { ask: true, manage: false },
  ...overrides
});
const message = (seq: number, content = `m${seq}`, extra: Partial<ChannelMessage> = {}): ChannelMessage => ({
  seq,
  role: seq % 2 ? "user" : "assistant",
  content,
  created_at: "2026-11-02T10:00:00Z",
  author_email: seq % 2 ? "ada@example.com" : null,
  model: seq % 2 ? null : "gpt-4o",
  citations: [],
  ...extra
});
const transcript = (messages: ChannelMessage[], extra: Partial<ChannelTranscript> = {}): ChannelTranscript => ({ channel: channel(), messages, has_more: false, ...extra });
const answered = (extra: Partial<AskResult> = {}): AskResult => ({ answer: "Ten days.", model: "gpt-4o", citations: [], history_saved: true, question_seq: 3, answer_seq: 4, ...extra });

const paths = () => apiRequest.mock.calls.map(([path]) => String(path));
const polls = () => paths().filter((path) => path.includes("after_seq"));

beforeEach(() => {
  apiRequest.mockReset();
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("useWorkspaces", () => {
  it("lists the workspaces", async () => {
    apiRequest.mockResolvedValue([{ id: "p1", name: "People", description: "", collection_count: 2, can: { edit: true, manage: false } }]);
    const { result } = renderHook(() => useWorkspaces());
    expect(result.current.loading).toBe(true);
    await waitFor(() => expect(result.current.workspaces).toHaveLength(1));
    expect(result.current).toMatchObject({ loading: false, disabled: false, failure: null });
    expect(apiRequest).toHaveBeenCalledWith("/projects");
  });

  it("is disabled, in words, when the deployment has no workspaces (503)", async () => {
    apiRequest.mockImplementation(async () => { throw new ApiError("Workspaces are not enabled.", 503); });
    const { result } = renderHook(() => useWorkspaces());
    await waitFor(() => expect(result.current.disabled).toBe(true));
    expect(result.current.failure?.message).toBe("Workspaces are not enabled on this deployment.");
    expect(result.current.workspaces).toEqual([]);
  });

  it("can try again after another failure", async () => {
    apiRequest.mockRejectedValueOnce(new ApiError("boom", 500)).mockResolvedValueOnce([]);
    const { result } = renderHook(() => useWorkspaces());
    await waitFor(() => expect(result.current.failure?.kind).toBe("unavailable"));
    act(() => result.current.retry());
    await waitFor(() => expect(result.current.failure).toBeNull());
    expect(apiRequest).toHaveBeenCalledTimes(2);
  });
});

describe("useChannelList", () => {
  it("asks nothing while no workspace is chosen", async () => {
    const { result } = renderHook(() => useChannelList(null));
    await act(async () => { await Promise.resolve(); });
    expect(apiRequest).not.toHaveBeenCalled();
    expect(result.current).toMatchObject({ channels: [], loading: false, failure: null });
  });

  it("lists the channels of the workspace, and never shows another workspace's while the next is loading", async () => {
    let release: (value: Channel[]) => void = () => undefined;
    apiRequest.mockImplementation((path: string) => (path === "/projects/p1/channels" ? Promise.resolve([channel()]) : new Promise<Channel[]>((resolve) => { release = resolve; })));
    const { result, rerender } = renderHook(({ id }) => useChannelList(id), { initialProps: { id: "p1" } });
    await waitFor(() => expect(result.current.channels).toHaveLength(1));

    rerender({ id: "p2" });
    expect(result.current.channels).toEqual([]);
    expect(result.current.loading).toBe(true);
    await act(async () => { release([channel({ id: "c9", project_id: "p2", title: "Other" })]); });
    await waitFor(() => expect(result.current.channels.map((item) => item.id)).toEqual(["c9"]));
  });

  it("starts a channel, puts it first in the list and returns it", async () => {
    apiRequest.mockImplementation(async (path: string, init?: RequestInit) => (init?.method === "POST" ? channel({ id: "c2", title: "New one" }) : [channel()]));
    const { result } = renderHook(() => useChannelList("p1"));
    await waitFor(() => expect(result.current.channels).toHaveLength(1));

    let created: Channel | null = null;
    await act(async () => { created = await result.current.create("New one"); });
    expect(created).toMatchObject({ id: "c2" });
    expect(result.current.channels.map((item) => item.id)).toEqual(["c2", "c1"]);
    expect(apiRequest).toHaveBeenCalledWith("/projects/p1/channels", { method: "POST", body: JSON.stringify({ title: "New one" }) });
  });

  it("says why a channel could not be started and adds nothing", async () => {
    apiRequest.mockImplementation(async (_path: string, init?: RequestInit) => {
      if (init?.method === "POST") throw new ApiError("Forbidden", 403);
      return [channel()];
    });
    const { result } = renderHook(() => useChannelList("p1"));
    await waitFor(() => expect(result.current.channels).toHaveLength(1));
    let created: Channel | null = channel();
    await act(async () => { created = await result.current.create("Nope"); });
    expect(created).toBeNull();
    expect(result.current.createFailure?.message).toMatch(/may not start channels/);
    expect(result.current.channels).toHaveLength(1);
  });

  it("follows a rename and a delete, and says why the list could not be read", async () => {
    apiRequest.mockResolvedValue([channel(), channel({ id: "c2", title: "Second" })]);
    const { result } = renderHook(() => useChannelList("p1"));
    await waitFor(() => expect(result.current.channels).toHaveLength(2));
    act(() => result.current.replace(channel({ title: "Renamed" })));
    expect(result.current.channels[0].title).toBe("Renamed");
    act(() => result.current.forget("c2"));
    expect(result.current.channels.map((item) => item.id)).toEqual(["c1"]);
  });

  it("shows the error when the list cannot be read", async () => {
    apiRequest.mockImplementation(async () => { throw new ApiError("nope", 404); });
    const { result } = renderHook(() => useChannelList("p1"));
    await waitFor(() => expect(result.current.failure?.kind).toBe("not_found"));
    expect(result.current.loading).toBe(false);
  });
});

describe("useChannel", () => {
  /** Fake timers, with a way to let the promises of the mocked API settle. */
  const setup = async (first: ChannelTranscript = transcript([message(1), message(2)]), email: string | null = "ada@example.com") => {
    vi.useFakeTimers();
    apiRequest.mockResolvedValueOnce(first);
    const hook = renderHook(() => useChannel("c1", email));
    await settle();
    return hook;
  };
  const settle = () => act(async () => { await vi.advanceTimersByTimeAsync(0); });
  const tick = (ms = 5000) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  let visibility: DocumentVisibilityState = "visible";
  const show = (value: DocumentVisibilityState) => {
    visibility = value;
    act(() => { document.dispatchEvent(new Event("visibilitychange")); });
  };
  beforeEach(() => {
    visibility = "visible";
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibility });
  });

  it("opens with the newest messages, and says whether there are older ones", async () => {
    const { result } = await setup(transcript([message(5), message(6)], { has_more: true }));
    expect(paths()).toEqual(["/channels/c1?limit=100"]);
    expect(result.current.messages.map((item) => item.seq)).toEqual([5, 6]);
    expect(result.current).toMatchObject({ hasMore: true, loading: false, failure: null });
    expect(result.current.channel?.can).toEqual({ ask: true, manage: false });
  });

  it("says why it could not be opened, and tries again", async () => {
    vi.useFakeTimers();
    apiRequest.mockRejectedValueOnce(new ApiError("down", 503)).mockResolvedValueOnce(transcript([message(1)]));
    const { result } = renderHook(() => useChannel("c1"));
    await settle();
    expect(result.current.failure?.kind).toBe("unavailable");
    expect(result.current.channel).toBeNull();
    act(() => result.current.retry());
    await settle();
    expect(result.current.failure).toBeNull();
    expect(result.current.messages).toHaveLength(1);
  });

  it("asks every 5 seconds for what is newer than the highest seq, and merges it in", async () => {
    const { result } = await setup();
    apiRequest.mockResolvedValueOnce(transcript([message(3, "from Bob", { author_email: "bob@example.com" })]));
    await tick(4999);
    expect(polls()).toEqual([]);
    await tick(1);
    expect(polls()).toEqual(["/channels/c1?limit=100&after_seq=2"]);
    expect(result.current.messages.map((item) => item.seq)).toEqual([1, 2, 3]);
    expect(result.current.messages[2].author_email).toBe("bob@example.com");

    apiRequest.mockResolvedValueOnce(transcript([message(4)]));
    await tick();
    expect(polls()[1]).toBe("/channels/c1?limit=100&after_seq=3");
    expect(result.current.messages.map((item) => item.seq)).toEqual([1, 2, 3, 4]);
  });

  it("never shows a message twice when the same seq comes again, and takes the newer copy", async () => {
    const { result } = await setup();
    apiRequest.mockResolvedValueOnce(transcript([message(2, "edited"), message(3)]));
    await tick();
    expect(result.current.messages.map((item) => item.seq)).toEqual([1, 2, 3]);
    expect(result.current.messages[1].content).toBe("edited");
  });

  it("takes in a changed title or permission without a new message", async () => {
    const { result } = await setup();
    apiRequest.mockResolvedValueOnce(transcript([], { channel: channel({ title: "Renamed", can: { ask: false, manage: false } }) }));
    await tick();
    expect(result.current.channel).toMatchObject({ title: "Renamed", can: { ask: false } });
    expect(result.current.messages).toHaveLength(2);
  });

  it("reads again straight away while a whole page came back", async () => {
    const { result } = await setup(transcript([]));
    const many = Array.from({ length: 100 }, (_, at) => message(at + 1));
    apiRequest.mockResolvedValueOnce(transcript(many)).mockResolvedValueOnce(transcript([message(101)]));
    await tick();
    expect(polls()).toEqual(["/channels/c1?limit=100&after_seq=0", "/channels/c1?limit=100&after_seq=100"]);
    expect(result.current.messages).toHaveLength(101);
  });

  it("does not ask while the tab is hidden, and asks at once when it is shown again", async () => {
    await setup();
    show("hidden");
    await tick(20000);
    expect(polls()).toEqual([]);

    apiRequest.mockResolvedValueOnce(transcript([message(3)]));
    show("visible");
    await settle();
    expect(polls()).toEqual(["/channels/c1?limit=100&after_seq=2"]);
  });

  it("does not start a second read while one is still on its way", async () => {
    await setup();
    let release: (value: ChannelTranscript) => void = () => undefined;
    apiRequest.mockImplementationOnce(() => new Promise<ChannelTranscript>((resolve) => { release = resolve; }));
    await tick();
    await tick(15000);
    expect(polls()).toHaveLength(1);
    await act(async () => { release(transcript([])); });
  });

  it("stops asking when the channel is no longer there (404), and says not found", async () => {
    const { result } = await setup();
    apiRequest.mockRejectedValueOnce(new ApiError("Not found.", 404));
    await tick();
    expect(result.current.failure).toEqual({ kind: "not_found", message: "This channel was not found, or you are not in it." });
    await tick(30000);
    expect(polls()).toHaveLength(1);
  });

  it("marks the updates as late after another failure, and clears it when a read works again", async () => {
    const { result } = await setup();
    apiRequest.mockRejectedValueOnce(new ApiError("down", 503));
    await tick();
    expect(result.current.updatesFailed).toBe(true);
    expect(result.current.failure).toBeNull();
    expect(result.current.messages).toHaveLength(2);
    apiRequest.mockResolvedValueOnce(transcript([]));
    await tick();
    expect(result.current.updatesFailed).toBe(false);
  });

  it("stops asking when it is unmounted", async () => {
    const { unmount } = await setup();
    unmount();
    await tick(30000);
    expect(polls()).toEqual([]);
  });

  describe("asking", () => {
    it("shows the question at once, then the stored pair, and still fetches what others said before it", async () => {
      const { result } = await setup();
      let release: (value: AskResult) => void = () => undefined;
      apiRequest.mockImplementationOnce(() => new Promise<AskResult>((resolve) => { release = resolve; }));

      let outcome: Promise<boolean> = Promise.resolve(false);
      act(() => { outcome = result.current.ask("How many days?"); });
      expect(result.current.pending).toBe("How many days?");
      expect(apiRequest).toHaveBeenLastCalledWith("/channels/c1/ask", { method: "POST", body: JSON.stringify({ question: "How many days?" }) });

      // While it is answered Bob's pair was saved as 3 and 4, then ours as 5 and 6.
      apiRequest.mockResolvedValueOnce(transcript([message(3, "Bob asks", { author_email: "bob@example.com" }), message(4, "Bob's answer"), message(5, "How many days?", { author_email: "ada@example.com", created_at: "2026-11-02T10:05:00Z" }), message(6, "Ten days.")]));
      await act(async () => { release(answered({ question_seq: 5, answer_seq: 6 })); await outcome; });

      expect(await outcome).toBe(true);
      expect(result.current.pending).toBeNull();
      expect(polls()).toEqual(["/channels/c1?limit=100&after_seq=2"]);
      expect(result.current.messages.map((item) => item.seq)).toEqual([1, 2, 3, 4, 5, 6]);
      expect(result.current.messages[4]).toMatchObject({ content: "How many days?", created_at: "2026-11-02T10:05:00Z" });
      expect(result.current.unsaved).toEqual([]);
    });

    it("shows the pair even when the catch-up fails, and does not show it twice when it is read later", async () => {
      const { result } = await setup();
      apiRequest.mockResolvedValueOnce(answered({ question_seq: 3, answer_seq: 4 })).mockRejectedValueOnce(new ApiError("down", 503));
      await act(async () => { await result.current.ask("q"); });
      expect(result.current.messages.map((item) => item.seq)).toEqual([1, 2, 3, 4]);
      expect(result.current.updatesFailed).toBe(true);

      apiRequest.mockResolvedValueOnce(transcript([message(3, "q"), message(4, "Ten days.")]));
      await tick();
      expect(result.current.messages.map((item) => item.seq)).toEqual([1, 2, 3, 4]);
    });

    it("does not poll while its own question is being answered", async () => {
      const { result } = await setup();
      let release: (value: AskResult) => void = () => undefined;
      apiRequest.mockImplementationOnce(() => new Promise<AskResult>((resolve) => { release = resolve; }));
      act(() => { void result.current.ask("q"); });
      await tick(20000);
      expect(polls()).toEqual([]);
      apiRequest.mockResolvedValueOnce(transcript([message(3), message(4)]));
      await act(async () => { release(answered()); });
    });

    it("sends one question at a time", async () => {
      const { result } = await setup();
      let release: (value: AskResult) => void = () => undefined;
      apiRequest.mockImplementationOnce(() => new Promise<AskResult>((resolve) => { release = resolve; }));
      act(() => { void result.current.ask("first"); });
      let second = true;
      await act(async () => { second = await result.current.ask("second"); });
      expect(second).toBe(false);
      expect(paths().filter((path) => path.endsWith("/ask"))).toHaveLength(1);
      apiRequest.mockResolvedValueOnce(transcript([]));
      await act(async () => { release(answered()); });
    });

    it("keeps an answer that was not saved for the asker alone", async () => {
      const { result } = await setup();
      apiRequest.mockResolvedValueOnce(answered({ history_saved: false, question_seq: null, answer_seq: null, citations: [{ filename: "a.pdf", location: "p1", document_id: "d", version: 1, page_number: 1 }] }));
      await act(async () => { await result.current.ask("Why?"); });
      expect(result.current.unsaved).toEqual([expect.objectContaining({ question: "Why?", answer: "Ten days.", model: "gpt-4o", citations: [{ filename: "a.pdf", location: "p1", document_id: "d", version: 1, page_number: 1 }] })]);
      expect(result.current.messages).toHaveLength(2);
      expect(polls()).toEqual([]);
    });

    it("says why a question failed, hands the text back (false), and clears the pending question", async () => {
      const { result } = await setup();
      apiRequest.mockRejectedValueOnce(new ApiError("This channel has reached its limit of 400 messages. Start a new channel.", 409));
      let ok = true;
      await act(async () => { ok = await result.current.ask("one more"); });
      expect(ok).toBe(false);
      expect(result.current.pending).toBeNull();
      expect(result.current.askFailure).toMatchObject({ kind: "full" });
      expect(result.current.messages).toHaveLength(2);
    });

    it("clears the last failure when the next question is sent", async () => {
      const { result } = await setup();
      apiRequest.mockRejectedValueOnce(new ApiError("nope", 503));
      await act(async () => { await result.current.ask("q"); });
      expect(result.current.askFailure).not.toBeNull();
      apiRequest.mockResolvedValueOnce(answered()).mockResolvedValueOnce(transcript([]));
      await act(async () => { await result.current.ask("q"); });
      expect(result.current.askFailure).toBeNull();
    });
  });

  describe("earlier messages", () => {
    it("puts older messages in front, from before the first one shown", async () => {
      const { result } = await setup(transcript([message(5), message(6)], { has_more: true }));
      apiRequest.mockResolvedValueOnce(transcript([message(3), message(4)], { has_more: false }));
      await act(async () => { await result.current.loadEarlier(); });
      expect(paths()).toContain("/channels/c1?limit=100&before_seq=5");
      expect(result.current.messages.map((item) => item.seq)).toEqual([3, 4, 5, 6]);
      expect(result.current.hasMore).toBe(false);
    });

    it("does not disturb where the next poll starts from", async () => {
      const { result } = await setup(transcript([message(5), message(6)], { has_more: true }));
      apiRequest.mockResolvedValueOnce(transcript([message(3), message(4)]));
      await act(async () => { await result.current.loadEarlier(); });
      apiRequest.mockResolvedValue(transcript([]));
      await tick();
      expect(polls()).toEqual(["/channels/c1?limit=100&after_seq=6"]);
    });

    it("says why older messages could not be read", async () => {
      const { result } = await setup(transcript([message(5), message(6)], { has_more: true }));
      apiRequest.mockRejectedValueOnce(new ApiError("down", 503));
      await act(async () => { await result.current.loadEarlier(); });
      expect(result.current.earlierFailure?.kind).toBe("unavailable");
      expect(result.current.hasMore).toBe(true);
      expect(result.current.loadingEarlier).toBe(false);
    });

    it("does nothing when there is nothing older", async () => {
      const { result } = await setup();
      await act(async () => { expect(await result.current.loadEarlier()).toBe(false); });
      expect(paths().filter((path) => path.includes("before_seq"))).toEqual([]);
    });
  });

  describe("rename and delete", () => {
    it("renames, and keeps what the caller may do (the answer to a rename has no `can`)", async () => {
      const { result } = await setup(transcript([message(1)], { channel: channel({ can: { ask: true, manage: true } }) }));
      apiRequest.mockResolvedValueOnce(channel({ title: "Better title", can: null }));
      let renamed: Channel | null = null;
      await act(async () => { renamed = await result.current.rename("Better title"); });
      expect(renamed).toMatchObject({ title: "Better title" });
      expect(apiRequest).toHaveBeenLastCalledWith("/channels/c1", { method: "PATCH", body: JSON.stringify({ title: "Better title" }) });
      expect(result.current.channel).toMatchObject({ title: "Better title", can: { ask: true, manage: true } });
    });

    it("says why a rename was refused", async () => {
      const { result } = await setup();
      apiRequest.mockRejectedValueOnce(new ApiError("Forbidden", 403));
      await act(async () => { expect(await result.current.rename("x")).toBeNull(); });
      expect(result.current.actionFailure?.message).toMatch(/workspace owner/);
      expect(result.current.channel?.title).toBe("Leave policy");
    });

    it("deletes, and stops reading afterwards", async () => {
      const { result } = await setup();
      apiRequest.mockResolvedValueOnce(undefined);
      await act(async () => { expect(await result.current.remove()).toBe(true); });
      expect(apiRequest).toHaveBeenLastCalledWith("/channels/c1", { method: "DELETE" });
      await tick(20000);
      expect(polls()).toEqual([]);
    });

    it("says why a delete failed", async () => {
      const { result } = await setup();
      apiRequest.mockRejectedValueOnce(new ApiError("Forbidden", 403));
      await act(async () => { expect(await result.current.remove()).toBe(false); });
      expect(result.current.actionFailure?.message).toMatch(/workspace owner may delete/);
    });
  });
});
