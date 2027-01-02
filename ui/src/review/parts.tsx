import { useId, type ReactNode } from "react";

export function Block({ title, note, children, className = "" }: { title: string; note?: ReactNode; children: ReactNode; className?: string }) {
  const id = useId();
  return (
    <section className={`block ${className}`} aria-labelledby={id}>
      <header>
        <h2 id={id}>{title}</h2>
        {note && <div className="note">{note}</div>}
      </header>
      {children}
    </section>
  );
}

export function Points({ items }: { items: ReactNode[] }) {
  return (
    <ul className="points">
      {items.map((item, n) => (
        <li key={n}>{item}</li>
      ))}
    </ul>
  );
}

export function Line({ name, state, tone = "", children }: { name: ReactNode; state?: ReactNode; tone?: string; children?: ReactNode }) {
  return (
    <div className="line">
      <strong>{name}</strong>
      <span className={tone || undefined}>{state}</span>
      <div>{children}</div>
    </div>
  );
}

export function Grade({ grade, none, of }: { grade: string | null; none: string; of: string }) {
  const steps = ["Low", "Medium", "High"].indexOf(grade ?? "") + 1;
  return (
    <span className="grade">
      {steps > 0 && (
        <span className="bars" aria-hidden="true">
          {[1, 2, 3].map((n) => (
            <i key={n} className={n <= steps ? "on" : undefined} />
          ))}
        </span>
      )}
      {grade ? `${grade} confidence` : none}
      <span className="unseen"> in the {of}</span>
    </span>
  );
}
