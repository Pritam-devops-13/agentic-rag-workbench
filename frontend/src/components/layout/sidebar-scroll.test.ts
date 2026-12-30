import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

// The sidebar is one screen tall and hides what overflows. A long menu (an administrator's) pushed Sign out out of sight once; jsdom
// has no layout, so the rule that prevents it is pinned in the stylesheet itself.
const css = readFileSync(resolve(__dirname, "../../app/globals.css"), "utf8");

function rulesFor(selector: string): string {
  const found: string[] = [];
  const pattern = new RegExp(`(^|\\n)${selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\s*\\{([^}]*)\\}`, "g");
  for (const match of css.matchAll(pattern)) found.push(match[2]);
  return found.join(";");
}

describe("the sidebar keeps its footer in view", () => {
  it("clips what overflows the sidebar, so the menu must scroll inside it", () => {
    expect(rulesFor(".sidebar")).toMatch(/height:\s*100vh/);
    expect(rulesFor(".sidebar")).toMatch(/overflow:\s*hidden/);
  });

  it("lets the menu shrink and scroll, and keeps the collapse button, the person and Sign out from being squeezed out", () => {
    const menu = rulesFor(".sidebar .nav-list");
    expect(menu).toMatch(/flex:\s*1 1 auto/);
    expect(menu).toMatch(/min-height:\s*0/);
    expect(menu).toMatch(/overflow-y:\s*auto/);
    expect(menu).toMatch(/align-content:\s*start/); // a grid that grows would otherwise stretch its rows and spread the entries apart
    expect(rulesFor(".sidebar .nav-search, .sidebar .sidebar-collapse, .sidebar .sidebar-footer")).toMatch(/flex:\s*0 0 auto/);
  });
});
