import { describe, expect, it } from "vitest";

import { NONE_CITED_NOTE, viewSources } from "./document-sources";

const passage = (name: string, cited?: boolean | null) => ({ name, ...(cited === undefined ? {} : { cited }) });

describe("viewSources", () => {
  it("lists the passages the answer cites as its sources and keeps the others apart", () => {
    const view = viewSources([passage("a", true), passage("b", true), passage("c", true), passage("d", false), passage("e", false)]);
    expect(view.heading).toBe("Sources");
    expect(view.note).toBeNull();
    expect(view.listed.map(({ source }) => source.name)).toEqual(["a", "b", "c"]);
    expect(view.alsoSearched.map(({ source }) => source.name)).toEqual(["d", "e"]);
  });

  it("keeps the number a passage had, because the answer's own [n] refers to it", () => {
    const view = viewSources([passage("a", false), passage("b", true), passage("c", false), passage("d", true)]);
    expect(view.listed.map(({ number }) => number)).toEqual([2, 4]);
    expect(view.alsoSearched.map(({ number }) => number)).toEqual([1, 3]);
  });

  it("calls the list 'Searched', with a note, when the answer cites none of it", () => {
    const view = viewSources([passage("a", false), passage("b", false)]);
    expect(view.heading).toBe("Searched");
    expect(view.note).toBe(NONE_CITED_NOTE);
    expect(view.listed.map(({ number }) => number)).toEqual([1, 2]);
    expect(view.alsoSearched).toEqual([]);
  });

  it("shows everything as sources, as before, when nothing says which passages are cited", () => {
    for (const legacy of [[passage("a"), passage("b")], [passage("a", null), passage("b", null)]]) {
      const view = viewSources(legacy);
      expect(view.heading).toBe("Sources");
      expect(view.note).toBeNull();
      expect(view.listed).toHaveLength(2);
      expect(view.alsoSearched).toEqual([]);
    }
  });

  it("has nothing to show for no passages", () => {
    const view = viewSources([]);
    expect(view.listed).toEqual([]);
    expect(view.alsoSearched).toEqual([]);
  });
});
