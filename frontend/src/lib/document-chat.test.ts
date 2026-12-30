import { describe, expect, it } from "vitest";

import { type DocumentTurn, citationsFrom, conversationUsage, FOCUS_DOCUMENTS, FOCUS_TURNS, focusDocuments, focusSummary, styleFrom, titleFrom, turnFromAnswer, turnsFromMessages, usageFrom, usageLine } from "@/lib/document-chat";
import type { RagAnswer, StoredMessage } from "@/lib/types";

const message = (seq: number, role: "user" | "assistant", content: string, metadata: Record<string, unknown> = {}): StoredMessage => ({
  seq, role, content, source: "documents", agent: null, metadata, created_at: "2026-12-07T09:00:00Z"
});

describe("turnsFromMessages", () => {
  it("pairs each question with the answer after it, oldest first", () => {
    const turns = turnsFromMessages([
      message(1, "user", "First?"), message(2, "assistant", "One.", { model: "m1" }),
      message(3, "user", "Second?"), message(4, "assistant", "Two.")
    ]);
    expect(turns.map((turn) => [turn.question, turn.answer, turn.model])).toEqual([["First?", "One.", "m1"], ["Second?", "Two.", null]]);
    expect(new Set(turns.map((turn) => turn.key)).size).toBe(2);
  });

  it("drops a question that has no answer after it, and an answer with no question before it", () => {
    expect(turnsFromMessages([message(1, "assistant", "Orphan."), message(2, "user", "Unanswered?")])).toEqual([]);
  });

  it("reads the sources kept with an answer, in order", () => {
    const [turn] = turnsFromMessages([
      message(1, "user", "Q"),
      message(2, "assistant", "A [2].", { citations: [
        { filename: "a.pdf", location: "document", page_number: 1, version: 2, document_id: "d1", cited: false },
        { filename: "b.pdf", location: "sheet=Revenue", page_number: null, version: null, document_id: null, cited: true }
      ] })
    ]);
    expect(turn.citations).toEqual([
      { filename: "a.pdf", location: "document", page_number: 1, version: 2, document_id: "d1", cited: false },
      { filename: "b.pdf", location: "sheet=Revenue", page_number: null, version: null, cited: true }
    ]);
  });
});

describe("citationsFrom", () => {
  it("returns nothing for anything that is not a list of sources", () => {
    for (const value of [undefined, null, "x", 3, {}, [null, 4, "s", [], { location: "no filename" }, { filename: "" }]]) expect(citationsFrom(value)).toEqual([]);
  });

  it("ignores fields of the wrong type instead of trusting them, and keeps none it was not given", () => {
    expect(citationsFrom([{ filename: "a.pdf", page_number: "2", version: Number.NaN, document_id: 7, cited: "yes" }])).toEqual([
      { filename: "a.pdf", location: "document", page_number: null, version: null }
    ]);
  });
});

describe("turnFromAnswer", () => {
  it("keeps the passage text of a live answer", () => {
    const answer: RagAnswer = {
      answer: "Yes.", model: "m1", corpus_seq: 1,
      citations: [{ chunk_id: "c1", filename: "a.pdf", location: "document", excerpt: "Text.", score: 0.9, page_number: 1, version: 1, cited: true }]
    };
    const turn = turnFromAnswer("live-1", "Q", answer);
    expect(turn).toMatchObject({ key: "live-1", question: "Q", answer: "Yes.", model: "m1" });
    expect(turn.citations[0].excerpt).toBe("Text.");
  });

  it("has no model when the server named none", () => {
    expect(turnFromAnswer("k", "Q", { answer: "A", model: "", citations: [], corpus_seq: null }).model).toBeNull();
  });
});

describe("titleFrom", () => {
  it("is the question on one line, cut with an ellipsis when long, as the server titles it", () => {
    expect(titleFrom("  What is\n the   return window? ")).toBe("What is the return window?");
    const long = titleFrom("word ".repeat(40));
    expect(long.length).toBe(80);
    expect(long.endsWith("…")).toBe(true);
  });
});

describe("usageFrom", () => {
  it("reads what the server reported, and keeps what it did not as null", () => {
    expect(usageFrom({ input_tokens: 80, output_tokens: 43, total_tokens: 123, latency_s: 2.1 })).toEqual({ input_tokens: 80, output_tokens: 43, total_tokens: 123, latency_s: 2.1 });
    expect(usageFrom({ total_tokens: 5 })).toEqual({ input_tokens: null, output_tokens: null, total_tokens: 5, latency_s: null });
  });

  it("is nothing when no token count was reported, whatever else is there", () => {
    for (const value of [undefined, null, "x", 3, [], {}, { latency_s: 2 }, { total_tokens: null, input_tokens: null, output_tokens: null }]) expect(usageFrom(value)).toBeNull();
  });

  it("does not trust a value of the wrong type", () => {
    expect(usageFrom({ total_tokens: "750", input_tokens: Number.NaN, output_tokens: 4 })).toEqual({ input_tokens: null, output_tokens: 4, total_tokens: null, latency_s: null });
  });
});

describe("usageLine", () => {
  const usage = (over: Partial<NonNullable<DocumentTurn["usage"]>>) => ({ input_tokens: null, output_tokens: null, total_tokens: null, latency_s: null, ...over });

  it("says tokens, the split and the time, as the chat does", () => {
    expect(usageLine(usage({ input_tokens: 700, output_tokens: 50, total_tokens: 750, latency_s: 2.1 }))).toBe("750 tokens (700 sent, 50 written) · 2.1s");
    expect(usageLine(usage({ input_tokens: 1200, output_tokens: 80, total_tokens: 1280 }))).toBe("1,280 tokens (1,200 sent, 80 written)");
  });

  it("leaves out what was not reported instead of writing zero", () => {
    expect(usageLine(usage({ total_tokens: 750, latency_s: 2 }))).toBe("750 tokens · 2s");
    expect(usageLine(usage({ input_tokens: 700, output_tokens: 50 }))).toBe("750 tokens (700 sent, 50 written)");
    expect(usageLine(usage({ latency_s: 2 }))).toBe("2s");
    expect(usageLine(usage({}))).toBeNull();
    expect(usageLine(null)).toBeNull();
  });
});

describe("conversationUsage", () => {
  const turn = (usage: DocumentTurn["usage"]): DocumentTurn => ({ key: String(Math.random()), question: "Q", answer: "A", citations: [], model: null, usage, style: null, notes: [], understoodAs: null });
  const used = (total: number) => ({ input_tokens: null, output_tokens: null, total_tokens: total, latency_s: null });

  it("adds up the answers that reported tokens, and counts only those", () => {
    expect(conversationUsage([turn(used(750)), turn(null), turn(used(320))])).toEqual({ answers: 2, tokens: 1070 });
    expect(conversationUsage([turn({ input_tokens: 10, output_tokens: 5, total_tokens: null, latency_s: null })])).toEqual({ answers: 1, tokens: 15 });
  });

  it("is zero answers for a conversation with no usage at all", () => {
    expect(conversationUsage([])).toEqual({ answers: 0, tokens: 0 });
    expect(conversationUsage([turn(null)])).toEqual({ answers: 0, tokens: 0 });
  });
});

describe("what a turn remembers of its usage", () => {
  it("takes it from a live answer", () => {
    const turn = turnFromAnswer("k", "Q", { answer: "A", model: "m", citations: [], corpus_seq: 1, input_tokens: 7, output_tokens: 3, total_tokens: 10, latency_s: 1.5, cost_usd: null });
    expect(turn.usage).toEqual({ input_tokens: 7, output_tokens: 3, total_tokens: 10, latency_s: 1.5 });
  });

  it("takes it from a saved answer, and has none for one saved before it was kept", () => {
    const [kept, old] = turnsFromMessages([
      message(1, "user", "Q1"), message(2, "assistant", "A1", { total_tokens: 99, input_tokens: 90, output_tokens: 9, latency_s: 4 }),
      message(3, "user", "Q2"), message(4, "assistant", "A2", { model: "m" })
    ]);
    expect(kept.usage).toEqual({ input_tokens: 90, output_tokens: 9, total_tokens: 99, latency_s: 4 });
    expect(old.usage).toBeNull();
  });

  it("has none for a live answer from a server that does not report it", () => {
    expect(turnFromAnswer("k", "Q", { answer: "A", model: "m", citations: [], corpus_seq: 1 }).usage).toBeNull();
  });
});

describe("styleFrom", () => {
  it("believes only the four styles the server knows", () => {
    for (const name of ["precise", "balanced", "creative", "custom"]) expect(styleFrom(name)).toBe(name);
    for (const value of [undefined, null, "", "own", "loud", 3, {}]) expect(styleFrom(value)).toBeNull();
  });
});

describe("the style and the notes of a turn", () => {
  const answer = (over: Partial<RagAnswer> = {}): RagAnswer => ({ answer: "A", model: "m", citations: [], corpus_seq: 1, ...over });

  it("has no style and no notes for the standard answer", () => {
    const turn = turnFromAnswer("k", "Q", answer({ style: null, style_ignored: null, incomplete: null }));
    expect(turn.style).toBeNull();
    expect(turn.notes).toEqual([]);
  });

  it("names the style the server says it was written in", () => {
    expect(turnFromAnswer("k", "Q", answer({ style: "precise" })).style).toBe("precise");
    expect(turnFromAnswer("k", "Q", answer({ style: "made-up" })).style).toBeNull();
  });

  it("says when an answer was cut off at its limit, with the limit, and when it came back empty", () => {
    const cut = turnFromAnswer("k", "Q", answer({ incomplete: "length", output_cap: 1024 }));
    expect(cut.notes).toHaveLength(1);
    expect(cut.notes[0]).toMatch(/cut off at its length limit of 1024 tokens/);
    expect(turnFromAnswer("k", "Q", answer({ incomplete: "empty" })).notes[0]).toMatch(/returned no text/);
  });

  it("says which setting the model did not take, in plain words, and ignores any it does not know", () => {
    const [note] = turnFromAnswer("k", "Q", answer({ style_ignored: ["top_p"] })).notes;
    expect(note).toBe("Variety of wording was not applied: this model accepts only one of creativity and variety.");
    expect(turnFromAnswer("k", "Q", answer({ style_ignored: ["max_tokens", "temperature"] })).notes).toHaveLength(2);
    expect(turnFromAnswer("k", "Q", answer({ style_ignored: ["seed"] })).notes).toEqual([]);
  });

  it("reads the style and the cut-off back from a saved answer", () => {
    const [turn] = turnsFromMessages([message(1, "user", "Q"), message(2, "assistant", "A", { style: "creative", incomplete: "length" })]);
    expect(turn.style).toBe("creative");
    expect(turn.notes[0]).toMatch(/cut off at its length limit\./);
  });

  it("has none for a saved answer from before styles, or with a value it does not believe", () => {
    const [old, odd] = turnsFromMessages([
      message(1, "user", "Q1"), message(2, "assistant", "A1", {}),
      message(3, "user", "Q2"), message(4, "assistant", "A2", { style: 4, incomplete: "weird" })
    ]);
    expect([old.style, old.notes]).toEqual([null, []]);
    expect([odd.style, odd.notes]).toEqual([null, []]);
  });
});

describe("following a conversation", () => {
  const cited = (id: string, filename: string, flag?: boolean) => ({ filename, location: "document", page_number: null, version: 1, document_id: id, ...(flag === undefined ? {} : { cited: flag }) });
  const turnOf = (citations: DocumentTurn["citations"]): DocumentTurn => ({ key: Math.random().toString(), question: "Q", answer: "A", citations, model: null, usage: null, style: null, notes: [], understoodAs: null });

  describe("what a follow-up was understood to mean", () => {
    const answer = (extra: Partial<RagAnswer>): RagAnswer => ({ answer: "A", model: "m", citations: [], corpus_seq: 1, ...extra });

    it("is kept from a live answer, and absent for a question that needed none", () => {
      expect(turnFromAnswer("k", "Q", answer({ understood_as: "Key facts about Apple Inc." })).understoodAs).toBe("Key facts about Apple Inc.");
      expect(turnFromAnswer("k", "Q", answer({})).understoodAs).toBeNull();
      expect(turnFromAnswer("k", "Q", answer({ understood_as: "   " })).understoodAs).toBeNull();
      expect(turnFromAnswer("k", "Q", answer({ understood_as: 5 as unknown as string })).understoodAs).toBeNull();
    });

    it("is read back from a saved answer", () => {
      const [turn] = turnsFromMessages([message(1, "user", "Q"), message(2, "assistant", "A", { understood_as: "Key facts about Apple Inc." })]);
      expect(turn.understoodAs).toBe("Key facts about Apple Inc.");
    });
  });

  describe("where it searched, in words", () => {
    const answer = (extra: Partial<RagAnswer>): RagAnswer => ({ answer: "A", model: "m", citations: [], corpus_seq: 1, ...extra });

    it("names the files it was limited to", () => {
      expect(turnFromAnswer("k", "Q", answer({ searched_in: ["apple.pdf", "10-K.pdf"] })).notes).toEqual(["Searched only in this chat's documents: apple.pdf, 10-K.pdf."]);
    });

    it("says when other documents were added because they matched too", () => {
      expect(turnFromAnswer("k", "Q", answer({ searched_in: ["apple.pdf"], widened: true })).notes).toEqual(["Searched this chat's documents first (apple.pdf) and added other documents that also matched."]);
    });

    it("does not say 'only' once other documents joined, and says nothing of widening without the chat's files", () => {
      expect(turnFromAnswer("k", "Q", answer({ searched_in: ["a.pdf"], widened: true })).notes.join(" ")).not.toMatch(/only/);
      expect(turnFromAnswer("k", "Q", answer({ searched_in: null, widened: true })).notes).toEqual([]);
    });

    it("says when the chat's files held nothing relevant and everything was searched", () => {
      expect(turnFromAnswer("k", "Q", answer({ focus_missed: true })).notes).toEqual(["Nothing relevant in this chat's documents, so all your documents were searched."]);
    });

    it("says nothing for a question that was searched across everything from the start", () => {
      expect(turnFromAnswer("k", "Q", answer({ searched_in: null, focus_missed: null })).notes).toEqual([]);
      expect(turnFromAnswer("k", "Q", answer({ searched_in: [], focus_missed: false })).notes).toEqual([]);
    });

    it("believes only file names, and keeps this after any note about the answer itself", () => {
      expect(turnFromAnswer("k", "Q", answer({ searched_in: [7, "", "a.pdf"] as unknown as string[], incomplete: "empty" })).notes[1]).toBe("Searched only in this chat's documents: a.pdf.");
    });

    it("is read back from a saved answer", () => {
      const [turn] = turnsFromMessages([
        message(1, "user", "Q1"), message(2, "assistant", "A1", { searched_in: ["a.pdf"] }),
        message(3, "user", "Q2"), message(4, "assistant", "A2", { focus_missed: true }),
        message(5, "user", "Q3"), message(6, "assistant", "A3", { searched_in: ["b.pdf"], widened: true })
      ]);
      expect(turn.notes).toEqual(["Searched only in this chat's documents: a.pdf."]);
      const turns = turnsFromMessages([message(5, "user", "Q3"), message(6, "assistant", "A3", { searched_in: ["b.pdf"], widened: true })]);
      expect(turns[0].notes).toEqual(["Searched this chat's documents first (b.pdf) and added other documents that also matched."]);
    });
  });

  describe("passages a minimum match left out", () => {
    const answer = (extra: Partial<RagAnswer>): RagAnswer => ({ answer: "A", model: "m", citations: [], corpus_seq: 1, ...extra });

    it("are counted in a note after any note about the answer itself or where it searched", () => {
      expect(turnFromAnswer("k", "Q", answer({ set_aside: 2 })).notes).toEqual(["2 passages below your minimum match were left out."]);
      expect(turnFromAnswer("k", "Q", answer({ set_aside: 1, searched_in: ["a.pdf"], incomplete: "empty" })).notes.at(-1)).toBe("1 passage below your minimum match was left out.");
    });

    it("say nothing when none were left out", () => {
      expect(turnFromAnswer("k", "Q", answer({ set_aside: null })).notes).toEqual([]);
      expect(turnFromAnswer("k", "Q", answer({})).notes).toEqual([]);
      expect(turnFromAnswer("k", "Q", answer({ set_aside: 0 })).notes).toEqual([]);
    });

    it("are read back from a saved answer", () => {
      const [turn] = turnsFromMessages([message(1, "user", "Q"), message(2, "assistant", "A", { set_aside: 3 })]);
      expect(turn.notes).toEqual(["3 passages below your minimum match were left out."]);
    });
  });

  describe("the files the next follow-up is searched in first", () => {
    it("are the ones the latest answers stood on, most recent first", () => {
      const docs = focusDocuments([turnOf([cited("d1", "old.pdf", true)]), turnOf([cited("d2", "new.pdf", true)])]);
      expect(docs).toEqual([{ id: "d2", filename: "new.pdf" }, { id: "d1", filename: "old.pdf" }]);
    });

    it("leave out a passage the answer did not cite, and count every passage of an answer from before citations were marked", () => {
      const docs = focusDocuments([turnOf([cited("d1", "used.pdf", true), cited("d2", "only-searched.pdf", false), cited("d3", "unmarked.pdf")])]);
      expect(docs.map((item) => item.filename)).toEqual(["used.pdf", "unmarked.pdf"]);
    });

    it("name a file once, and ignore a passage with no document to name", () => {
      const docs = focusDocuments([turnOf([cited("d1", "a.pdf", true)]), turnOf([cited("d1", "a.pdf", true), { filename: "old.pdf", location: "document", page_number: null, version: null }, { ...cited("", "blank.pdf", true) }])]);
      expect(docs.map((item) => item.id)).toEqual(["d1"]);
    });

    it("look only at the latest answers, and at no more than a few files", () => {
      const many = Array.from({ length: FOCUS_TURNS + 4 }, (_, index) => turnOf([cited(`d${index}`, `${index}.pdf`, true)]));
      expect(focusDocuments(many).map((item) => item.id)).toEqual(["d6", "d5", "d4"]);
      expect(focusDocuments([turnOf(Array.from({ length: 12 }, (_, index) => cited(`x${index}`, `${index}.pdf`, true)))])).toHaveLength(FOCUS_DOCUMENTS);
    });

    it("are none for a conversation that has not cited anything", () => {
      expect(focusDocuments([])).toEqual([]);
      expect(focusDocuments([turnOf([])])).toEqual([]);
    });

    it("use the same limits as the server", () => {
      // src/ai_engineer_lab/rag/thread_focus.py: FOCUS_TURNS = 3, FOCUS_DOCUMENTS = 5.
      expect([FOCUS_TURNS, FOCUS_DOCUMENTS]).toEqual([3, 5]);
    });
  });

  describe("a short list of them", () => {
    const named = (...names: string[]) => names.map((filename, index) => ({ id: String(index), filename }));
    it("names a few and counts the rest", () => {
      expect(focusSummary(named("a.pdf"))).toBe("a.pdf");
      expect(focusSummary(named("a.pdf", "b.pdf", "c.pdf"))).toBe("a.pdf, b.pdf, c.pdf");
      expect(focusSummary(named("a.pdf", "b.pdf", "c.pdf", "d.pdf", "e.pdf"))).toBe("a.pdf, b.pdf, c.pdf and 2 more");
    });
  });
});
