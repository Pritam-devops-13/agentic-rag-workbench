"use client";

import { Fragment, useMemo } from "react";

import { CopyButton } from "@/components/ui/copy-button";
import { parseBlocks, type Inline } from "@/lib/markdown";

type CodeToken = { text: string; kind?: "comment" | "string" | "number" | "keyword" | "builtin" | "function" | "operator" | "punctuation" };

const CODE_KEYWORDS = new Set([
  "and", "as", "async", "await", "break", "case", "catch", "class", "const", "continue", "def", "default", "delete", "do", "elif", "else", "except", "export", "extends", "false", "finally", "fn", "for", "from", "function", "if", "import", "in", "interface", "is", "lambda", "let", "match", "new", "none", "not", "null", "of", "or", "pass", "raise", "return", "static", "switch", "throw", "true", "try", "type", "undefined", "var", "while", "with", "yield"
]);
const CODE_BUILTINS = new Set([
  "array", "boolean", "console", "dict", "float", "int", "len", "list", "map", "math", "number", "object", "print", "range", "set", "str", "string", "super", "tuple"
]);

function inferLanguage(code: string): string {
  if (/^\s*(?:@\w+|def\s+\w+|class\s+\w+|from\s+\w+\s+import|import\s+\w+)/m.test(code) || /\b(?:None|True|False|print|pytest)\s*(?:\.|\()/m.test(code)) return "python";
  if (/\b(?:const|let|var|function|interface|console\.)\b|=>/.test(code)) return "javascript";
  if (/^\s*(?:SELECT|INSERT|UPDATE|DELETE|CREATE)\b/im.test(code)) return "sql";
  if (/^\s*(?:#!.*\b(?:bash|sh)|(?:echo|export)\s+)/m.test(code)) return "shell";
  return "text";
}

/** Small, dependency-free lexer for model output. Tokens become React text nodes, never injected HTML. */
function tokenizeCode(code: string, language: string): CodeToken[] {
  const lang = language.toLowerCase();
  const python = ["py", "python"].includes(lang);
  const slashComments = ["c", "c++", "cpp", "cs", "csharp", "go", "java", "javascript", "js", "jsx", "rust", "swift", "typescript", "ts", "tsx"].includes(lang);
  const comments = python ? "#[^\\n]*" : slashComments ? "\\/\\/[^\\n]*|\\/\\*[\\s\\S]*?\\*\\/" : "#[^\\n]*|\\/\\/[^\\n]*|\\/\\*[\\s\\S]*?\\*\\/";
  const pattern = new RegExp([
    comments,
    '"""[\\s\\S]*?"""',
    "'''[\\s\\S]*?'''",
    '"(?:\\\\.|[^"\\\\])*"',
    "'(?:\\\\.|[^'\\\\])*'",
    "`(?:\\\\.|[^`\\\\])*`",
    "\\b\\d+(?:\\.\\d+)?\\b",
    "\\b[A-Za-z_$][\\w$]*\\b",
    "[+\\-*/%=<>!&|^~]+",
    "[()\\[\\]{},.:;]"
  ].join("|"), "g");

  const raw: CodeToken[] = [];
  let cursor = 0;
  for (const match of code.matchAll(pattern)) {
    const at = match.index ?? 0;
    if (at > cursor) raw.push({ text: code.slice(cursor, at) });
    raw.push({ text: match[0] });
    cursor = at + match[0].length;
  }
  if (cursor < code.length) raw.push({ text: code.slice(cursor) });

  return raw.map((token, index) => {
    const text = token.text;
    const lower = text.toLowerCase();
    const previous = [...raw.slice(0, index)].reverse().find((part) => part.text.trim())?.text;
    const next = raw.slice(index + 1).find((part) => part.text.trim())?.text;
    const identifier = /^[A-Za-z_$][\w$]*$/.test(text);
    if (text.startsWith("#") || text.startsWith("//") || text.startsWith("/*")) return { text, kind: "comment" };
    if (/^(?:"""|'''|"|'|`)/.test(text)) return { text, kind: "string" };
    if (/^\d/.test(text)) return { text, kind: "number" };
    if (CODE_KEYWORDS.has(lower)) return { text, kind: "keyword" };
    if (CODE_BUILTINS.has(lower)) return { text, kind: "builtin" };
    if (identifier && ((previous === "def" || previous === "function" || previous === "fn") || next === "(")) return { text, kind: "function" };
    if (/^[+\-*/%=<>!&|^~]+$/.test(text)) return { text, kind: "operator" };
    if (/^[()\[\]{},.:;]$/.test(text)) return { text, kind: "punctuation" };
    return token;
  });
}

function HighlightedCode({ code, language }: { code: string; language: string }) {
  const resolvedLanguage = language || inferLanguage(code);
  const tokens = useMemo(() => resolvedLanguage === "text" ? [{ text: code }] : tokenizeCode(code, resolvedLanguage), [code, resolvedLanguage]);
  return <>{tokens.map((token, index) => token.kind
    ? <span className={`syntax-${token.kind}`} key={index}>{token.text}</span>
    : <Fragment key={index}>{token.text}</Fragment>)}</>;
}

function Inlines({ nodes }: { nodes: Inline[] }) {
  return <>{nodes.map((node, index) => {
    switch (node.kind) {
      case "code": return <code key={index}>{node.text}</code>;
      case "strong": return <strong key={index}>{node.text}</strong>;
      case "em": return <em key={index}>{node.text}</em>;
      case "link": return <a key={index} href={node.href} target="_blank" rel="noreferrer noopener">{node.text}</a>;
      default: return <Fragment key={index}>{node.text}</Fragment>;
    }
  })}</>;
}

/** A model reply as formatted text. Built from React elements only (never raw HTML), so it is safe for any model output. */
export function MessageContent({ text }: { text: string }) {
  const blocks = useMemo(() => parseBlocks(text), [text]);
  return <div className="md">{blocks.map((block, index) => {
    if (block.kind === "heading") return <h4 key={index}><Inlines nodes={block.inline} /></h4>;
    if (block.kind === "list") {
      const items = block.items.map((item, at) => <li key={at}><Inlines nodes={item} /></li>);
      return block.ordered ? <ol key={index}>{items}</ol> : <ul key={index}>{items}</ul>;
    }
    if (block.kind === "code") return <div className="md-code" key={index}>
      <div className="md-code__bar"><span>{block.lang || "code"}</span>{!block.open && <CopyButton text={block.code} />}</div>
      <pre tabIndex={0} aria-label={`${block.lang || "Code"} block`}><code><HighlightedCode code={block.code} language={block.lang} /></code></pre>
    </div>;
    return <p key={index}>{block.lines.map((line, at) => <Fragment key={at}>{at > 0 && <br />}<Inlines nodes={line} /></Fragment>)}</p>;
  })}</div>;
}
