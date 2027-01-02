import { Check, X } from "lucide-react";
import { useState } from "react";
import { reach, reached } from "./start";

interface Item {
  title: string;
  text: string;
  done: boolean;
}

export function GettingStarted({ role, incidents }: { role: string; incidents: number }) {
  const [seen, setSeen] = useState(reached);
  const reader = role === "none";
  const items: Item[] = reader
    ? [
        { title: "Open an incident", text: "Each row below is one finished investigation.", done: seen.has("evidence") },
        { title: "Open a citation", text: "Codes such as E12 open the source record behind a statement.", done: seen.has("evidence") },
        { title: "Challenge the fix", text: "Leave out one source and see whether the advice still stands.", done: false },
      ]
    : [
        { title: "Start an investigation", text: "Run a recorded case, or describe a problem in your own words.", done: incidents > 0 },
        { title: "Check the evidence", text: "Open an incident. Codes such as E12 open the source record behind a statement.", done: seen.has("evidence") },
        role === "reviewer"
          ? { title: "Record your decision", text: "Approve, reject or ask for more evidence. Tracer never applies a change.", done: seen.has("decision") }
          : { title: "Let a reviewer decide", text: "Reviewers approve or reject. An administrator account cannot.", done: seen.has("decision") },
      ];
  if (seen.has("hidden") || items.every((item) => item.done)) return null;
  const next = items.findIndex((item) => !item.done);
  return (
    <section className="start" aria-labelledby="start-title">
      <header>
        <h2 id="start-title">Get started</h2>
        <button
          type="button"
          className="icon-btn"
          aria-label="Hide getting started"
          onClick={() => {
            reach("hidden");
            setSeen(reached());
          }}
        >
          <X size={16} aria-hidden="true" />
        </button>
      </header>
      <ol>
        {items.map((item, n) => (
          <li key={item.title} className={item.done ? "done" : n === next ? "next" : undefined}>
            <span className="mark" aria-hidden="true">{item.done ? <Check size={13} /> : n + 1}</span>
            <div>
              <h3>
                {item.title}
                {item.done && <span className="unseen"> (done)</span>}
              </h3>
              {n === next && <p>{item.text}</p>}
            </div>
          </li>
        ))}
      </ol>
    </section>
  );
}
