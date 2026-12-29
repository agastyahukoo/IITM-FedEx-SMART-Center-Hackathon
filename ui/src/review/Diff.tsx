import type { ProposedChange } from "../api";

const AROUND = 2;

export function nearChange(diff: string): string[] {
  const body = diff.split("\n").filter((line) => !/^(?:\+\+\+|---) /.test(line));
  const touched = body.flatMap((line, n) => (/^[+-]/.test(line) ? [n] : []));
  if (!touched.length) return diff.split("\n");
  return body.filter((line, n) => !line.startsWith("@@") && touched.some((t) => Math.abs(t - n) <= AROUND));
}

export function Diff({ change, brief = false }: { change: ProposedChange; brief?: boolean }) {
  const place = [change.repository, change.file, change.line ? "line " + change.line : null, change.file ? null : change.resource]
    .filter(Boolean)
    .join(" · ");
  return (
    <figure className="diff" aria-label="Proposed change, not applied">
      <figcaption>{place || change.label}</figcaption>
      <pre>
        {(brief ? nearChange(change.diff) : change.diff.split("\n")).map((line, n) => (
          <span key={n} className={/^(?:\+\+\+|---) /.test(line) ? "at" : line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : line.startsWith("@@") ? "at" : undefined}>
            {line + "\n"}
          </span>
        ))}
      </pre>
    </figure>
  );
}
