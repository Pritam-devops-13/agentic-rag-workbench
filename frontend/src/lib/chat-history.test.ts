import { describe, expect, it } from "vitest";

import { historyFor } from "@/lib/chat-history";
import type { ChatMessage } from "@/lib/types";

const m = (role: "user" | "assistant", content: string, pending = false): ChatMessage => ({ id: `${role}-${content}`, role, content, pending });

describe("historyFor", () => {
  it("sends each question with the answer it got, oldest first", () => {
    expect(historyFor([m("user", "one"), m("assistant", "A1"), m("user", "two"), m("assistant", "A2")])).toEqual([
      { role: "user", content: "one" }, { role: "assistant", content: "A1" }, { role: "user", content: "two" }, { role: "assistant", content: "A2" }
    ]);
  });

  it("leaves out a failed exchange, so an empty answer never reaches the server (which refuses it)", () => {
    const sent = historyFor([m("user", "one"), m("assistant", ""), m("user", "two"), m("assistant", "A2")]);
    expect(sent).toEqual([{ role: "user", content: "two" }, { role: "assistant", content: "A2" }]);
    expect(sent.every((turn) => turn.content.trim() !== "")).toBe(true);
  });

  it("leaves out a question that has no answer at all, and one still being answered", () => {
    expect(historyFor([m("user", "one"), m("user", "two"), m("assistant", "A2")])).toEqual([{ role: "user", content: "two" }, { role: "assistant", content: "A2" }]);
    expect(historyFor([m("user", "one"), m("assistant", "partial", true)])).toEqual([]);
  });

  it("treats an answer of only spaces as empty", () => {
    expect(historyFor([m("user", "one"), m("assistant", "   ")])).toEqual([]);
  });

  it("keeps the latest turns when there are more than the limit, always in whole pairs", () => {
    const many = Array.from({ length: 10 }, (_, n) => [m("user", `q${n}`), m("assistant", `a${n}`)]).flat();
    const sent = historyFor(many, 12);
    expect(sent).toHaveLength(12);
    expect(sent[0]).toEqual({ role: "user", content: "q4" });
    expect(sent.at(-1)).toEqual({ role: "assistant", content: "a9" });
  });

  it("is empty for an empty chat", () => expect(historyFor([])).toEqual([]));
});
