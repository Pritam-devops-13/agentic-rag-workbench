import { changed, diffLines } from "@/lib/text-diff";

/** What one version of a template changes against another, line by line. */
export function VersionDiff({ from, to, fromLabel, toLabel }: { from: string; to: string; fromLabel: string; toLabel: string }) {
  const lines = diffLines(from, to);
  if (!changed(lines)) return <p className="muted">{toLabel} has the same text as {fromLabel}.</p>;
  return (
    <pre className="text-diff" aria-label={`Changes from ${fromLabel} to ${toLabel}`}>
      {lines.map((line, index) => (
        <span key={index} className={`text-diff__line text-diff__line--${line.kind}`}>
          <span aria-hidden="true">{line.kind === "added" ? "+ " : line.kind === "removed" ? "- " : "  "}</span>
          {line.kind !== "same" && <span className="sr-only">{line.kind === "added" ? "Added: " : "Removed: "}</span>}
          {line.text || " "}
          {"\n"}
        </span>
      ))}
    </pre>
  );
}
