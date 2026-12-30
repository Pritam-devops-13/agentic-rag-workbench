import { describe, expect, it } from "vitest";

import { incompleteNotice, incompleteReason } from "./answer-notice";

describe("incompleteNotice", () => {
  it("says an empty answer is empty and what to do, naming the limit when it is known", () => {
    expect(incompleteNotice("empty")).toContain("returned no text");
    expect(incompleteNotice("empty", 1024)).toContain("of 1024 tokens");
    expect(incompleteNotice("empty")).not.toContain("tokens");
  });

  it("says a cut-off answer was cut off", () => {
    expect(incompleteNotice("length", 2048)).toBe(
      "This answer was cut off at its length limit of 2048 tokens. Ask it to continue, or choose a reply style with more room."
    );
  });

  it("says an answer that broke off after part of it was shown was cut off, and that asking again may read differently", () => {
    const note = incompleteNotice("interrupted", 2048) ?? "";
    expect(note).toContain("cut off before it finished");
    expect(note).toContain("kept above");
    expect(note).toContain("may read differently");
    expect(note).not.toContain("tokens"); // no length limit is involved, so none is named
  });

  it("says nothing about a whole answer, or about a value it does not know", () => {
    for (const value of [null, undefined, "", "stop", 0, {}]) expect(incompleteNotice(value, 1024)).toBeNull();
  });

  it("ignores a cap that is not a positive number", () => {
    for (const cap of [null, undefined, 0, -5, Number.NaN, "1024"]) expect(incompleteNotice("length", cap)).not.toContain("tokens");
  });
});

describe("incompleteReason", () => {
  it("keeps only the two reasons the API sends", () => {
    expect(incompleteReason("empty")).toBe("empty");
    expect(incompleteReason("length")).toBe("length");
    expect(incompleteReason("stop")).toBeNull();
    expect(incompleteReason(undefined)).toBeNull();
  });

  it("does not take an \"interrupted\" in a done event on trust: the page sets that itself", () => {
    expect(incompleteReason("interrupted")).toBeNull();
  });
});
