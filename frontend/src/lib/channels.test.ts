import { describe, expect, it } from "vitest";

import { ApiError } from "@/lib/api";

import {
  askedPair,
  authorLabel,
  avatarLetter,
  channelsQuery,
  citationLine,
  describeChannelError,
  highestSeq,
  isNearBottom,
  mergeMessages,
  parseChannelsState,
  sourcesOf,
  transcriptPath,
  validQuestion,
  validTitle,
  type AskResult,
  type ChannelMessage
} from "./channels";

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

describe("mergeMessages and highestSeq", () => {
  it("puts messages in order of seq, whatever order they arrive in", () => {
    expect(mergeMessages([message(3), message(1)], [message(2)]).map((m) => m.seq)).toEqual([1, 2, 3]);
  });

  it("keeps one row per seq, and lets the incoming message win (the stored copy replaces the one shown meanwhile)", () => {
    const merged = mergeMessages([message(1), message(2, "shown at once")], [message(2, "stored"), message(3)]);
    expect(merged.map((m) => m.seq)).toEqual([1, 2, 3]);
    expect(merged[1].content).toBe("stored");
  });

  it("does not change its inputs, and handles empty lists", () => {
    const current = [message(2)];
    mergeMessages(current, [message(1)]);
    expect(current).toHaveLength(1);
    expect(mergeMessages([], [])).toEqual([]);
  });

  it("finds the highest seq, 0 for none (what after_seq asks from)", () => {
    expect(highestSeq([])).toBe(0);
    expect(highestSeq([message(4), message(9), message(2)])).toBe(9);
  });
});

describe("askedPair", () => {
  const result: AskResult = {
    answer: "Ten days.",
    model: "gpt-4o",
    citations: [{ chunk_id: "c1", filename: "leave.pdf", location: "Section 2", excerpt: "never stored", score: 0.9, document_id: "d1", version: 3, page_number: 4 }],
    history_saved: true,
    question_seq: 7,
    answer_seq: 8
  };

  it("makes the question and the answer, under the seqs the server gave, with only what a channel stores of a citation", () => {
    const pair = askedPair("How many days?", result, "ada@example.com", new Date("2026-11-02T12:00:00Z"));
    expect(pair).toEqual([
      { seq: 7, role: "user", content: "How many days?", created_at: "2026-11-02T12:00:00.000Z", author_email: "ada@example.com", model: null, citations: [] },
      { seq: 8, role: "assistant", content: "Ten days.", created_at: "2026-11-02T12:00:00.000Z", author_email: null, model: "gpt-4o", citations: [{ filename: "leave.pdf", location: "Section 2", document_id: "d1", version: 3, page_number: 4 }] }
    ]);
  });

  it("is null when the server kept nothing", () => {
    expect(askedPair("q", { ...result, history_saved: false, question_seq: null, answer_seq: null }, null)).toBeNull();
    expect(askedPair("q", { ...result, answer_seq: null }, null)).toBeNull();
  });

  it("fills in what a citation lacks", () => {
    const [source] = sourcesOf({ citations: [{ filename: "a.md", location: undefined as unknown as string, document_id: undefined as unknown as null, version: undefined as unknown as null, page_number: undefined as unknown as null }] });
    expect(source).toEqual({ filename: "a.md", location: "", document_id: null, version: null, page_number: null });
  });

  it("keeps every passage, in order, and whether the answer cites it, but adds nothing when the server did not say", () => {
    const base = { location: "Intro", document_id: "d1", version: 1, page_number: null, chunk_id: "c", excerpt: "x", score: 1 };
    const sources = sourcesOf({ citations: [{ ...base, filename: "a.md", cited: false }, { ...base, filename: "b.md", cited: true }, { ...base, filename: "c.md" }] });
    expect(sources.map((s) => s.filename)).toEqual(["a.md", "b.md", "c.md"]);
    expect(sources.map((s) => s.cited)).toEqual([false, true, undefined]);
    expect("cited" in sources[2]).toBe(false);
  });
});

describe("citationLine", () => {
  const base = { filename: "handbook.pdf", location: "Section 2", document_id: "d1", version: 2, page_number: 3 };

  it("names the file, the page and the version", () => {
    expect(citationLine(base, 0)).toBe("[1] handbook.pdf · Page 3 · v2");
  });

  it("uses the location when there is no page, and leaves out what is missing", () => {
    expect(citationLine({ ...base, page_number: null }, 1)).toBe("[2] handbook.pdf · Section 2 · v2");
    expect(citationLine({ ...base, page_number: null, location: " ", version: null }, 2)).toBe("[3] handbook.pdf");
  });
});

describe("labels", () => {
  it("names the author, or says the address is gone", () => {
    expect(authorLabel("ada@example.com")).toBe("ada@example.com");
    expect(authorLabel(null)).toBe("A former member");
    expect(authorLabel("  ")).toBe("A former member");
  });

  it("makes a letter for the avatar", () => {
    expect(avatarLetter("ada@example.com")).toBe("A");
    expect(avatarLetter(null)).toBe("?");
  });
});

describe("validation", () => {
  it("accepts a title of 1 to 80 characters, trimmed", () => {
    expect(validTitle("  Leave policy ")).toBe("Leave policy");
    expect(validTitle("   ")).toBeNull();
    expect(validTitle("x".repeat(80))).toBe("x".repeat(80));
    expect(validTitle("x".repeat(81))).toBeNull();
  });

  it("accepts a question of 1 to 4000 characters, trimmed", () => {
    expect(validQuestion(" why? ")).toBe("why?");
    expect(validQuestion("")).toBeNull();
    expect(validQuestion("x".repeat(4000))).not.toBeNull();
    expect(validQuestion("x".repeat(4001))).toBeNull();
  });
});

describe("isNearBottom", () => {
  it("is true at the end and within the slack, false once the reader has scrolled up", () => {
    expect(isNearBottom({ scrollTop: 600, clientHeight: 400, scrollHeight: 1000 })).toBe(true);
    expect(isNearBottom({ scrollTop: 530, clientHeight: 400, scrollHeight: 1000 })).toBe(true);
    expect(isNearBottom({ scrollTop: 300, clientHeight: 400, scrollHeight: 1000 })).toBe(false);
  });

  it("counts a box that does not scroll as at the bottom", () => {
    expect(isNearBottom({ scrollTop: 0, clientHeight: 400, scrollHeight: 300 })).toBe(true);
  });
});

describe("transcriptPath", () => {
  it("asks for the newest page by default", () => {
    expect(transcriptPath("c1")).toBe("/channels/c1?limit=100");
  });

  it("asks only for what is newer with after_seq, and for older with before_seq", () => {
    expect(transcriptPath("c1", { afterSeq: 0 })).toBe("/channels/c1?limit=100&after_seq=0");
    expect(transcriptPath("c1", { afterSeq: 12 })).toBe("/channels/c1?limit=100&after_seq=12");
    expect(transcriptPath("c1", { beforeSeq: 5, limit: 50 })).toBe("/channels/c1?limit=50&before_seq=5");
  });

  it("encodes the id", () => {
    expect(transcriptPath("a/b c")).toBe("/channels/a%2Fb%20c?limit=100");
  });
});

describe("the address", () => {
  it("reads the workspace and the channel", () => {
    expect(parseChannelsState(new URLSearchParams("workspace=p1&channel=c1"))).toEqual({ workspace: "p1", channel: "c1" });
    expect(parseChannelsState(new URLSearchParams(""))).toEqual({ workspace: null, channel: null });
    expect(parseChannelsState(new URLSearchParams("workspace=%20&channel="))).toEqual({ workspace: null, channel: null });
  });

  it("writes them back, and drops a channel that has no workspace", () => {
    expect(channelsQuery({ workspace: "p1", channel: "c1" })).toBe("?workspace=p1&channel=c1");
    expect(channelsQuery({ workspace: "p1", channel: null })).toBe("?workspace=p1");
    expect(channelsQuery({ workspace: null, channel: "c1" })).toBe("");
    expect(channelsQuery({ workspace: null, channel: null })).toBe("");
  });
});

describe("describeChannelError", () => {
  const api = (status: number, detail = "detail") => new ApiError(detail, status);

  it("says workspaces are not enabled when the list of workspaces answers 503", () => {
    expect(describeChannelError(api(503), "workspaces")).toEqual({ kind: "disabled", message: "Workspaces are not enabled on this deployment." });
  });

  it("says to try later on 503 anywhere else", () => {
    expect(describeChannelError(api(503), "ask")).toMatchObject({ kind: "unavailable", message: expect.stringMatching(/try again later/i) });
    expect(describeChannelError(api(503), "open")).toMatchObject({ kind: "unavailable", message: expect.stringMatching(/temporarily unavailable/i) });
  });

  it("says not found for a channel the caller is not in, and reveals nothing more", () => {
    const failure = describeChannelError(api(404, "Not found."), "open");
    expect(failure).toEqual({ kind: "not_found", message: "This channel was not found, or you are not in it." });
    expect(describeChannelError(api(404, "Secret detail"), "delete").message).not.toMatch(/secret/i);
    expect(describeChannelError(api(404), "create").message).toMatch(/workspace was not found/);
  });

  it("says no relevant passage was found when the question found no context", () => {
    const failure = describeChannelError(api(404, "No indexed tenant documents contain relevant context."), "ask");
    expect(failure.kind).toBe("no_context");
    expect(failure.message).toMatch(/no relevant passage/i);
  });

  it("tells a full channel from a workspace with nothing to ask about", () => {
    expect(describeChannelError(api(409, "This channel has reached its limit of 400 messages. Start a new channel."), "ask")).toMatchObject({ kind: "full", message: expect.stringMatching(/channel is full/i) });
    expect(describeChannelError(api(409, "This workspace has no documents you may read, so there is nothing to ask yet."), "ask")).toMatchObject({ kind: "no_documents", message: expect.stringMatching(/no documents/i) });
  });

  it("passes on the server's own words for a question the guardrails blocked", () => {
    expect(describeChannelError(api(422, "The question looks like a prompt injection."), "ask")).toEqual({ kind: "blocked", message: "The question looks like a prompt injection." });
    expect(describeChannelError(api(422, ""), "ask").message).toMatch(/blocked/i);
  });

  it("explains a refused title, and a missing permission, in our own words", () => {
    expect(describeChannelError(api(422, "String should have at most 80 characters"), "create")).toMatchObject({ kind: "invalid", message: "A title is 1 to 80 characters." });
    expect(describeChannelError(api(403), "create").message).toMatch(/may not start channels/);
    expect(describeChannelError(api(403), "delete").message).toMatch(/workspace owner/);
  });

  it("never shows an upstream message for a server error, and has words for a lost connection", () => {
    expect(describeChannelError(api(500, "psycopg.OperationalError: connection refused"), "open").message).not.toMatch(/psycopg/);
    expect(describeChannelError(new TypeError("Failed to fetch"), "ask")).toMatchObject({ kind: "other", message: expect.stringMatching(/could not reach the server/i) });
  });

  it("asks to slow down on 429", () => {
    expect(describeChannelError(api(429), "ask").message).toMatch(/too many requests/i);
  });
});
