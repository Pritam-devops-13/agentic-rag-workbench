import { describe, expect, it } from "vitest";

import { changed, diffLines } from "./text-diff";

const show = (before: string, after: string) => diffLines(before, after).map((line) => `${{ same: " ", added: "+", removed: "-" }[line.kind]}${line.text}`);

describe("diffLines", () => {
  it("shows nothing changed for the same text", () => {
    expect(show("a\nb", "a\nb")).toEqual([" a", " b"]);
    expect(changed(diffLines("a\nb", "a\nb"))).toBe(false);
  });

  it("shows a changed line as the old one removed and the new one added", () => {
    expect(show("Hello\nWorld", "Hello\nThere")).toEqual([" Hello", "-World", "+There"]);
    expect(changed(diffLines("a", "b"))).toBe(true);
  });

  it("shows lines added at the start, the middle and the end", () => {
    expect(show("b", "a\nb\nc")).toEqual(["+a", " b", "+c"]);
    expect(show("a\nc", "a\nb\nc")).toEqual([" a", "+b", " c"]);
  });

  it("shows lines removed", () => {
    expect(show("a\nb\nc", "a\nc")).toEqual([" a", "-b", " c"]);
    expect(show("a\nb", "")).toEqual(["-a", "-b", "+"]);
  });

  it("keeps the unchanged lines between two edits in place", () => {
    expect(show("one\ntwo\nthree\nfour", "uno\ntwo\nthree\nfour!")).toEqual(["-one", "+uno", " two", " three", "-four", "+four!"]);
  });

  it("treats a long text as wholly replaced instead of building a huge table", () => {
    const long = Array.from({ length: 401 }, (_, n) => `line ${n}`).join("\n");
    const lines = diffLines(long, long);
    expect(lines.every((line) => line.kind !== "same")).toBe(true);
    expect(lines).toHaveLength(802);
  });
});
