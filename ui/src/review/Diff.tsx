import type { ProposedChange } from "../api";

export function Diff({ change }: { change: ProposedChange }) {
  const place = [change.repository, change.file, change.line ? "line " + change.line : null, change.file ? null : change.resource]
    .filter(Boolean)
    .join(" · ");
  return (
    <figure className="diff" aria-label="Proposed change, not applied">
      <figcaption>
        <strong>{change.label}</strong>
        <span>{place}</span>
      </figcaption>
      <pre>
        {change.diff.split("\n").map((line, n) => (
          <span key={n} className={line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : undefined}>
            {line + "\n"}
          </span>
        ))}
      </pre>
    </figure>
  );
}
