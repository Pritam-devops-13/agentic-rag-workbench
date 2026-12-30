import { describe, expect, it } from "vitest";

import { bookmarksEmptyText, EXCERPT_CHARS, excerptOf, questionSeqFromDone, withBookmark, withoutBookmark } from "./bookmarks";

const mark = (seq: number) => ({ seq, excerpt: `question ${seq}`, created_at: "2026-11-13T00:00:00Z" });

describe("questionSeqFromDone", () => {
  it("is the message before the answer the server says it saved", () => {
    expect(questionSeqFromDone({ message_seq: 2, history_saved: true })).toBe(1);
    expect(questionSeqFromDone({ message_seq: 10 })).toBe(9);
  });

  it("is nothing for a turn that was not saved or a number that cannot be an answer's place", () => {
    for (const data of [{ message_seq: 4, history_saved: false }, {}, { message_seq: "4" }, { message_seq: 1 }, { message_seq: 0 }, { message_seq: 2.5 }, { message_seq: null }]) {
      expect(questionSeqFromDone(data)).toBeUndefined();
    }
  });
});

describe("withBookmark / withoutBookmark", () => {
  it("keeps the questions in the order they were asked, whatever order they were bookmarked in", () => {
    const list = [5, 1, 3].reduce((all, seq) => withBookmark(all, mark(seq)), [] as ReturnType<typeof mark>[]);
    expect(list.map((item) => item.seq)).toEqual([1, 3, 5]);
  });

  it("holds one bookmark per question: adding it again replaces it", () => {
    const list = withBookmark([mark(1), mark(3)], { ...mark(3), excerpt: "changed" });
    expect(list).toHaveLength(2);
    expect(list[1].excerpt).toBe("changed");
  });

  it("removes only the one asked for and leaves the list alone when it is not there", () => {
    expect(withoutBookmark([mark(1), mark(3)], 1).map((item) => item.seq)).toEqual([3]);
    expect(withoutBookmark([mark(1)], 9)).toEqual([mark(1)]);
  });

  it("does not change the list it was given", () => {
    const original = [mark(3)];
    withBookmark(original, mark(1));
    withoutBookmark(original, 3);
    expect(original).toEqual([mark(3)]);
  });
});

describe("bookmarksEmptyText", () => {
  it("says how to bookmark when the chat is, or will be, saved", () => {
    expect(bookmarksEmptyText(true, false)).toMatch(/Bookmark a question/);
    expect(bookmarksEmptyText(false, true)).toMatch(/Bookmark a question/);
  });

  it("says a chat that is not saved cannot keep them", () => {
    expect(bookmarksEmptyText(false, false)).toMatch(/saved chat/);
  });
});

describe("excerptOf", () => {
  it("is the question on one line", () => {
    expect(excerptOf("  What is\n  APISIX?  ")).toBe("What is APISIX?");
  });

  it("cuts a long question with an ellipsis, as the server does", () => {
    const cut = excerptOf("word ".repeat(200));
    expect(cut.length).toBeLessThanOrEqual(EXCERPT_CHARS);
    expect(cut.endsWith("…")).toBe(true);
    expect(excerptOf("short")).toBe("short");
  });
});
