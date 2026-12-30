import { describe, expect, it } from "vitest";

import { hostOf, searchFrom, sourcesFrom } from "./sources";

describe("hostOf", () => {
  it("names the site without www", () => {
    expect(hostOf("https://www.example.com/news/today")).toBe("example.com");
    expect(hostOf("https://docs.example.org/a?b=1")).toBe("docs.example.org");
  });

  it("gives back what it was given when it is not an address", () => {
    expect(hostOf("not a url")).toBe("not a url");
  });
});

describe("sourcesFrom", () => {
  it("keeps pages with a title and an address, in order", () => {
    expect(sourcesFrom([{ title: "One", url: "https://a.example/1" }, { title: "Two", url: "http://b.example/2" }])).toEqual([
      { title: "One", url: "https://a.example/1" },
      { title: "Two", url: "http://b.example/2" }
    ]);
  });

  it("never draws a link that is not a plain web page", () => {
    const found = sourcesFrom([
      { title: "bad", url: "javascript:alert(1)" },
      { title: "data", url: "data:text/html,<script>1</script>" },
      { title: "file", url: "file:///etc/passwd" },
      { title: "relative", url: "/just/a/path" },
      { title: "good", url: "https://ok.example/" }
    ]);
    expect(found).toEqual([{ title: "good", url: "https://ok.example/" }]);
  });

  it("lists a page once, and names a page with no title by its site", () => {
    expect(sourcesFrom([{ title: "A", url: "https://a.example/x" }, { title: "again", url: "https://a.example/x" }, { url: "https://www.b.example/y" }])).toEqual([
      { title: "A", url: "https://a.example/x" },
      { title: "b.example", url: "https://www.b.example/y" }
    ]);
  });

  it("is empty for anything that is not a list of pages", () => {
    expect(sourcesFrom(undefined)).toEqual([]);
    expect(sourcesFrom(null)).toEqual([]);
    expect(sourcesFrom("https://a.example")).toEqual([]);
    expect(sourcesFrom([null, 3, "x", { title: 5, url: 7 }])).toEqual([]);
  });

  it("stops at twenty", () => {
    const many = Array.from({ length: 30 }, (_, index) => ({ title: `p${index}`, url: `https://a.example/${index}` }));
    expect(sourcesFrom(many)).toHaveLength(20);
  });
});

describe("searchFrom", () => {
  it("reads what the search did", () => {
    expect(searchFrom({ searches: 2, failed: false })).toEqual({ searches: 2, failed: false });
    expect(searchFrom({ searches: 0, failed: true })).toEqual({ searches: 0, failed: true });
  });

  it("is null for an answer that was not searched", () => {
    expect(searchFrom(undefined)).toBeNull();
    expect(searchFrom("yes")).toBeNull();
  });
});
