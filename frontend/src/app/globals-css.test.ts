import { readFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

const css = readFileSync(join(__dirname, "globals.css"), "utf8");
const code = css.replace(/\/\*[\s\S]*?\*\//g, "").replace(/"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'/g, '""');

describe("globals.css", () => {
  it("has every block closed: one that is left open silently drops every rule after it", () => {
    let depth = 0;
    let line = 1;
    let openedAt = 0;
    for (const char of code) {
      if (char === "\n") line += 1;
      if (char === "{") { if (depth === 0) openedAt = line; depth += 1; }
      if (char === "}") { depth -= 1; expect(depth, `an extra } near line ${line}`).toBeGreaterThanOrEqual(0); }
    }
    expect(depth, `a block opened near line ${openedAt} is never closed`).toBe(0);
  });

  it("keeps the rules of the chat's settings panel, which sit near the end of the file", () => {
    for (const selector of [".chat-body--settings", ".chat-side {", ".chat-side__head", ".style-card.is-on", ".modal-backdrop"]) expect(code, selector).toContain(selector);
  });

  it("has no older rule that gives the chat workspace a column for a conversation list", () => {
    expect(code).not.toMatch(/\.chat-workspace:not\(/);
    expect(code).not.toMatch(/\.chat-workspace,\s*\.agent-workspace/);
  });

  it("keeps the 'is-on' model option as a highlight, not as a layout reset", () => {
    expect(code).toMatch(/\.chat-tray__option\.is-on \{ border-color: var\(--brand\); background: var\(--brand-soft\); \}/);
    expect(code).not.toMatch(/\.chat-tray__option\.is-on, \.chat-tray__single/);
  });

  it("keeps the analytics rules, and none of them fades the figures", () => {
    for (const selector of [".segmented__pill", ".segmented--slide.is-ready .segmented__pill", ".uchart__bar {", ".uchart__axis span", ".ubreak {", ".ushare__bar > span", ".kpi {", ".usage-card {"]) expect(code, selector).toContain(selector);
    // the report used to dim while new figures loaded; it now stays at full strength (a moving line says that it is loading)
    expect(code).not.toMatch(/\.analytics-report[^{]*\{[^}]*opacity:\s*0?\.\d/);
    expect(code).toContain(".analytics-updating::before");
  });

  it("moves with a curve and for a visible time, and every animation can be switched off for reduced motion", () => {
    expect(code).toMatch(/--u-ease: cubic-bezier\(/);
    expect(code).toMatch(/\.segmented--slide\.is-ready \.segmented__pill \{ transition: transform \.4\d?s var\(--u-ease\)/);
    expect(code).toMatch(/@media \(prefers-reduced-motion: reduce\) \{ \*, \*::before, \*::after \{[^}]*animation: none !important/);
  });

  it("gives the analytics text a dark colour: no grey lighter than the soft ink is used for words", () => {
    const block = code.slice(code.indexOf("/* ── Analytics: strong text"));
    for (const match of block.matchAll(/(?:^|[;{\s])color:\s*(#[0-9a-fA-F]{3,6})/g)) {
      const hex = match[1].length === 4 ? `#${[...match[1].slice(1)].map((c) => c + c).join("")}` : match[1];
      const [r, g, b] = [1, 3, 5].map((at) => parseInt(hex.slice(at, at + 2), 16));
      expect((0.2126 * r + 0.7152 * g + 0.0722 * b) / 255, `${hex} is too pale for text`).toBeLessThan(0.5);
    }
  });

  it("tells the breakdown table how much room its card has, and slides the tab underline", () => {
    expect(code).toMatch(/@container card \(max-width: 600px\) \{\s*\.ubreak \.u-calls \{ display: none; \}/);
    expect(code).toMatch(/@container card \(max-width: 440px\) \{\s*\.ubreak \.u-split \{ display: none; \}/);
    expect(code).toMatch(/\.usage-card \{ container-type: inline-size/);
    expect(code).toMatch(/\.utabs\.is-ready \.utabs__bar \{ transition: transform \.4\d?s var\(--u-ease\)/);
    expect(code).not.toMatch(/\.usage-breakdowns/); // the three side-by-side cards are gone
    expect(code).not.toMatch(/\.ubreak \.u-detail/);
  });

  it("highlights the day under the pointer in a neutral colour, never the green of the data", () => {
    expect(code).toMatch(/\.uchart__bars li:hover \{ background: rgb\(20 32 27 \/ 6%\); \}/);
    expect(code).not.toMatch(/\.uchart__bars li:hover \{ background: var\(--accent/);
    expect(code).toContain(".uchart__bars li:hover .uchart__tip { opacity: 1;");
  });

  describe("analytics colours, sizes and alignment", () => {
    const hex = (name: string): string => { const found = code.match(new RegExp(`${name}:\\s*(#[0-9a-fA-F]{6})`)); expect(found, name).not.toBeNull(); return (found as RegExpMatchArray)[1]; };
    const luminance = (colour: string): number => {
      const [r, g, b] = [1, 3, 5].map((at) => parseInt(colour.slice(at, at + 2), 16) / 255).map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    };
    const contrast = (a: string, b: string): number => { const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x); return (hi + 0.05) / (lo + 0.05); };

    it("has text that passes WCAG AA by a wide margin on white", () => {
      expect(contrast(hex("--u-ink"), "#ffffff")).toBeGreaterThan(12);
      expect(contrast(hex("--u-ink-2"), "#ffffff")).toBeGreaterThan(7);
    });

    it("draws the two series in colours that are 3 to 1 or better against white", () => {
      expect(contrast(hex("--u-sent"), "#ffffff")).toBeGreaterThanOrEqual(3);
      expect(contrast(hex("--u-written"), "#ffffff")).toBeGreaterThanOrEqual(3);
      expect(contrast(hex("--u-share"), "#ffffff")).toBeGreaterThanOrEqual(3);
    });

    it("keeps every word on the page at 13px or more", () => {
      const block = code.slice(code.indexOf("/* ── Analytics: strong text"));
      expect(block).not.toMatch(/font-size:\s*var\(--fs-xs\)/);
    });

    it("right-aligns the figures of a table, in tabular numerals, so that they line up whatever their length", () => {
      expect(code).toMatch(/\.ubreak \.num \{ text-align: right; font-variant-numeric: tabular-nums; \}/);
    });

    it("does not stretch the rows of a figure card, which would push a card without a caption lower than the rest", () => {
      expect(code).toMatch(/\.kpi \{ display: grid; align-content: start;/);
      expect(code).toMatch(/\.stat-card \{ display: grid; align-content: start;/);
    });

    it("draws the breakdown table with row dividers and no box of its own inside the card", () => {
      expect(code).toContain(".ubreak { width: 100%; table-layout: fixed; border-collapse: separate; border-spacing: 0; }");
    });

    it("shows keyboard focus on the page as a solid ring, not the quarter-strength one used elsewhere", () => {
      expect(code).toMatch(/\.analytics-page :is\(button, a, input, select, \[role=[^\]]*\]\):focus-visible \{ outline: 3px solid var\(--brand-strong\)/);
    });

    it("gives the supervisor's figure cards the same strong text, and its chart axis a dark 12px-or-more label", () => {
      expect(code).toMatch(/\.analytics-page \.stat-card span \{ color: var\(--u-ink\);/);
      expect(code).toMatch(/\.analytics-page \.stat-card small, \.analytics-page \.usage-sub \{ color: var\(--u-ink-2\); font-size: var\(--fs-sm\); \}/);
      expect(code).toMatch(/\.analytics-page \.cost-chart__axis \{ fill: var\(--u-ink-2\); font-size: 12\.5px; \}/);
    });

    it("drops the share, then the month-end, from the organizations table as its card narrows", () => {
      expect(code).toMatch(/@container card \(max-width: 760px\) \{\s*\.ubreak--money \.u-wide \{ display: none; \}/);
      expect(code).toMatch(/@container card \(max-width: 520px\) \{\s*\.ubreak--money \.u-wider \{ display: none; \}/);
    });

    it("gives a breakdown with money a seventh column, and below 700px keeps the total, the cost and the share", () => {
      expect(code).toMatch(/\.ubreak--cost col:nth-child\(7\) \{ width: 16%; \}/);
      expect(code).toMatch(/@container card \(max-width: 700px\) \{\s*\.ubreak--cost \.u-split, \.ubreak--cost \.u-calls \{ display: none; \}/);
      expect(code).not.toContain(".usage-days"); // the old bars are gone
    });

    it("keeps the bars narrow, with nothing written inside them", () => {
      expect(code).toContain(".uchart__bar { position: absolute; inset: auto 0 0; width: 72%; max-width: 48px;");
      expect(code).not.toContain(".uchart--few");
    });
  });

  it("keeps the top bar above the page, so its menus (Zoom, display size) are never covered by the conversation", () => {
    // The top bar's backdrop-filter makes it a layer of its own at the base level; a positioned panel later in the page paints
    // above a layer like that unless the bar is given a place above it.
    const bar = [...code.matchAll(/(?:^|\n)\.topbar \{([^}]*)\}/g)].map((match) => match[1]).join(";");
    expect(bar).toMatch(/position:\s*(relative|sticky)/);
    const level = Number(/z-index:\s*(\d+)/.exec(bar)?.[1] ?? 0);
    expect(level).toBeGreaterThanOrEqual(10);
    // and what the chat screens put inside themselves must not reach out to compete with it
    const panels = /(?:^|\n)\.chat-panel, \.agent-chat \{([^}]*)\}/.exec(code)?.[1] ?? "";
    expect(panels).toMatch(/position:\s*relative/);
    expect(panels).toMatch(/isolation:\s*isolate/);
  });

  it("shows a sample of each zoom size in the menu, growing from Compact to Large", () => {
    const withStrings = css.replace(/\/\*[\s\S]*?\*\//g, ""); // `code` blanks out quoted text, and the selectors here have some
    const sizeOf = (id: string) => Number(new RegExp(`\\.display-size__menu button\\[data-size="${id}"\\]::before \\{ font-size: (\\d+)px; \\}`).exec(withStrings)?.[1]);
    const [compact, standard, large] = [sizeOf("80"), sizeOf("90"), sizeOf("100")];
    expect(compact, "Compact").toBeGreaterThan(0);
    expect(standard).toBeGreaterThan(compact);
    expect(large).toBeGreaterThan(standard);
    expect(large - compact, "far enough apart to tell at a glance").toBeGreaterThanOrEqual(8);
    expect(withStrings).toMatch(/\.display-size__menu button::before \{ content: "Aa"/);
  });

  it("gives the zoom as a number too, the same as the zoom itself, for every display size", () => {
    // --ui-zoom is what the window-filling heights divide by; a size whose two numbers differ would fill too little or too much.
    expect(code).toMatch(/\.main-content \{ zoom: \.9; --ui-zoom: \.9; \}/);
    expect(code).toMatch(/\.main-content \{ zoom: \.8; --ui-zoom: \.8; \}/);
    expect(code).toMatch(/\.main-content \{ zoom: 1; --ui-zoom: 1; \}/);
  });

  it("sizes every chat box from the window with the zoom divided out, never from a bare vh (inside the zoomed content 100dvh is only 90% of the window)", () => {
    for (const selector of [".chat-layout", ".agent-chat", ".channel-panel"]) {
      const rules = [...code.matchAll(new RegExp(`(?:^|[\\n}\\s])${selector.replace(".", "\\.")} \\{([^}]*)\\}`, "g"))].map((match) => match[1]);
      const heights = rules.flatMap((body) => [...body.matchAll(/(?<![-\w])height:\s*([^;]*);/g)].map((match) => match[1]));
      const byViewport = heights.filter((value) => /\d(?:d|s|l)?vh/.test(value));
      expect(byViewport.length, `${selector} should be sized from the window`).toBeGreaterThan(0);
      for (const value of byViewport) expect(value, `${selector}: ${value}`).toContain("var(--ui-zoom");
    }
  });

  it("gives every screen whose chat box reaches the bottom of the window the same 24px margin under it", () => {
    expect(code).toMatch(/\.main-content:has\(> \.chat-workspace > \.chat-layout\), \.main-content:has\(\.agent-chat\), \.main-content:has\(\.channel-panel\) \{ padding-bottom: 24px; \}/);
  });
});
