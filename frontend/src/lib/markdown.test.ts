import { describe, expect, it } from "vitest";

import { parseBlocks, parseInline } from "./markdown";

describe("parseBlocks", () => {
  it("reads paragraphs, headings and lists", () => {
    const blocks = parseBlocks("## Plan\nFirst line\nsecond line\n\n- one\n- two\n\n1. a\n2) b");
    expect(blocks.map((b) => b.kind)).toEqual(["heading", "paragraph", "list", "list"]);
    expect(blocks[1]).toMatchObject({ kind: "paragraph", lines: [[{ kind: "text", text: "First line" }], [{ kind: "text", text: "second line" }]] });
    expect(blocks[2]).toMatchObject({ kind: "list", ordered: false });
    expect(blocks[3]).toMatchObject({ kind: "list", ordered: true });
  });

  it("keeps a fenced block's text exactly, with its language", () => {
    const [block] = parseBlocks("```python\ndef add(a, b):\n    return a + b\n```");
    expect(block).toEqual({ kind: "code", lang: "python", code: "def add(a, b):\n    return a + b", open: false });
  });

  it("shows a fence that is still streaming as code, marked open", () => {
    const blocks = parseBlocks("Here:\n```js\nconst x = 1;");
    expect(blocks[1]).toEqual({ kind: "code", lang: "js", code: "const x = 1;", open: true });
  });

  it("does not interpret markdown inside a code block", () => {
    const [block] = parseBlocks("```\n# not a heading\n- not a list\n**not bold**\n```");
    expect(block).toMatchObject({ kind: "code", code: "# not a heading\n- not a list\n**not bold**" });
  });

  it("copes with windows line endings and empty input", () => {
    expect(parseBlocks("a\r\n\r\nb")).toHaveLength(2);
    expect(parseBlocks("")).toEqual([]);
  });
});

describe("parseInline", () => {
  it("reads code, bold, italic and links", () => {
    expect(parseInline("use `x` and **bold** and *it* and [docs](https://example.org/a)")).toEqual([
      { kind: "text", text: "use " }, { kind: "code", text: "x" }, { kind: "text", text: " and " }, { kind: "strong", text: "bold" },
      { kind: "text", text: " and " }, { kind: "em", text: "it" }, { kind: "text", text: " and " }, { kind: "link", text: "docs", href: "https://example.org/a" }
    ]);
  });

  it("never makes a link from a script or data address, keeping only its label", () => {
    expect(parseInline("[click](javascript:alert(1))")).toEqual([{ kind: "text", text: "click" }]);
    expect(parseInline("[x](data:text/html;base64,AAA)")).toEqual([{ kind: "text", text: "x" }]);
    expect(parseInline("[x](//evil.example)")).toEqual([{ kind: "text", text: "x" }]);
  });

  it("leaves unmatched markers and raw HTML as the text it was", () => {
    expect(parseInline("2 * 3 = 6 and <script>alert(1)</script>")).toEqual([{ kind: "text", text: "2 * 3 = 6 and <script>alert(1)</script>" }]);
  });
});
