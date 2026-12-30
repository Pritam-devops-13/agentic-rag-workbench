/**
 * A small, safe markdown reader for chat replies: paragraphs, headings, bullet and numbered lists, fenced code blocks,
 * and inline code, bold, italic and links. It produces plain data, never HTML, so nothing a model writes can become
 * markup. Anything it does not know (tables, images, raw HTML) stays visible as the text it was written as.
 */
import { safeLinkUrl } from "@/lib/links";

export type Inline =
  | { kind: "text"; text: string }
  | { kind: "code"; text: string }
  | { kind: "strong"; text: string }
  | { kind: "em"; text: string }
  | { kind: "link"; text: string; href: string };

export type Block =
  | { kind: "paragraph"; lines: Inline[][] }
  | { kind: "heading"; inline: Inline[] }
  | { kind: "list"; ordered: boolean; items: Inline[][] }
  | { kind: "code"; lang: string; code: string; open: boolean };

const INLINE = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|(\*[^*\s][^*\n]*\*)|(\[[^\]\n]+\]\((?:[^()\s]|\([^()\s]*\))+\))/;

export function parseInline(text: string): Inline[] {
  const out: Inline[] = [];
  let rest = text;
  while (rest) {
    const match = INLINE.exec(rest);
    if (!match) { out.push({ kind: "text", text: rest }); break; }
    if (match.index > 0) out.push({ kind: "text", text: rest.slice(0, match.index) });
    const token = match[0];
    if (match[1]) out.push({ kind: "code", text: token.slice(1, -1) });
    else if (match[2]) out.push({ kind: "strong", text: token.slice(2, -2) });
    else if (match[3]) out.push({ kind: "em", text: token.slice(1, -1) });
    else {
      const split = token.indexOf("](");
      const label = token.slice(1, split);
      const href = safeLinkUrl(token.slice(split + 2, -1));
      out.push(href ? { kind: "link", text: label, href } : { kind: "text", text: label });
    }
    rest = rest.slice(match.index + token.length);
  }
  return out;
}

const FENCE = /^\s*```\s*([\w+#.-]*)\s*$/;
const HEADING = /^\s{0,3}#{1,6}\s+(.*)$/;
const BULLET = /^\s*[-*+]\s+(.*)$/;
const NUMBERED = /^\s*\d+[.)]\s+(.*)$/;

export function parseBlocks(source: string): Block[] {
  const lines = source.replace(/\r\n?/g, "\n").split("\n");
  const blocks: Block[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const fence = FENCE.exec(line);
    if (fence) {
      const body: string[] = [];
      i++;
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) body.push(lines[i++]);
      const closed = i < lines.length;
      if (closed) i++;
      // A fence still being streamed has no closing line yet: it is shown as code so far, not as stray backticks.
      blocks.push({ kind: "code", lang: fence[1], code: body.join("\n"), open: !closed });
    } else if (!line.trim()) {
      i++;
    } else if (HEADING.test(line)) {
      blocks.push({ kind: "heading", inline: parseInline(HEADING.exec(line)![1]) });
      i++;
    } else if (BULLET.test(line) || NUMBERED.test(line)) {
      const ordered = NUMBERED.test(line);
      const pattern = ordered ? NUMBERED : BULLET;
      const items: Inline[][] = [];
      while (i < lines.length && pattern.test(lines[i])) items.push(parseInline(pattern.exec(lines[i++])![1]));
      blocks.push({ kind: "list", ordered, items });
    } else {
      const para: Inline[][] = [];
      while (i < lines.length && lines[i].trim() && !FENCE.test(lines[i]) && !HEADING.test(lines[i]) && !BULLET.test(lines[i]) && !NUMBERED.test(lines[i])) para.push(parseInline(lines[i++]));
      blocks.push({ kind: "paragraph", lines: para });
    }
  }
  return blocks;
}
