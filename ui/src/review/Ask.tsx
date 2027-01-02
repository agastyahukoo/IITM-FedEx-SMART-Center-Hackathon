import { ArrowUp, Sparkles } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { call, type Pack } from "../api";
import { Spinner } from "../components/Spinner";
import { problemText } from "../models/api";
import type { CitesFor } from "./cites";
import { Block } from "./parts";
import { asTitle, readable } from "./text";

interface Answer {
  source: "model" | "records";
  sentences: { text: string; cites: string[] }[];
  missing: string | null;
  note: string | null;
  records: { evidence_id: string; source_type: string; text: string }[];
}

interface Asked {
  question_id: string;
  question: string;
  answer: Answer;
}

export function starters(pack: Pack): string[] {
  const place = pack.observation.locations.first_failing_component;
  return [
    place ? `When did ${place} last succeed?` : "When did it last succeed?",
    "What changed before the failure?",
    "Who owns what is affected?",
  ];
}

function Reply({ asked, cites }: { asked: Asked; cites: CitesFor }) {
  const { answer } = asked;
  return (
    <li>
      <p className="asked">{asked.question}</p>
      {answer.sentences.map((s) => (
        <p key={s.text}>
          {s.text} {cites(s.cites)}
        </p>
      ))}
      {answer.missing && <p className="muted">{answer.missing}</p>}
      {answer.records.length > 0 && (
        <>
          <p className="muted">These records fit your question best.</p>
          <ul className="found">
            {answer.records.map((r) => (
              <li key={r.evidence_id}>
                <strong>{asTitle(r.source_type)}</strong> {cites([r.evidence_id])}
                <span>{readable(r.text)}</span>
              </li>
            ))}
          </ul>
        </>
      )}
      <small>{answer.source === "model" ? "Written by the model. Every sentence cites a record." : (answer.note ?? "Found by words, without a model.")}</small>
    </li>
  );
}

export function Ask({ pack, cites }: { pack: Pack; cites: CitesFor }) {
  const [all, setAll] = useState<Asked[] | null>(null);
  const [draft, setDraft] = useState("");
  const [waiting, setWaiting] = useState("");
  const [problem, setProblem] = useState("");
  const path = `/incidents/${pack.identity.incident_id}/questions`;
  useEffect(() => {
    let live = true;
    void call<Asked[]>(path)
      .then((found) => live && setAll(found))
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [path]);
  const ask = async (question: string) => {
    if (question.length < 3 || waiting) return;
    setWaiting(question);
    setDraft("");
    setProblem("");
    try {
      const done = await call<Asked>(path, { method: "POST", body: JSON.stringify({ question }) });
      setAll((old) => [...(old ?? []), done]);
    } catch (error) {
      setProblem(problemText(error, "The question could not be answered. Try again."));
      setDraft(question);
    } finally {
      setWaiting("");
    }
  };
  if (!all) return null;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    void ask(draft.trim());
  };
  return (
    <Block title="Ask about this incident" className="ask">
      {all.length > 0 && (
        <ol className="replies" aria-live="polite">
          {all.slice(-3).map((a) => (
            <Reply key={a.question_id} asked={a} cites={cites} />
          ))}
        </ol>
      )}
      {waiting && (
        <div className="replies">
          <p className="asked">{waiting}</p>
          <Spinner label="Reading the records" />
        </div>
      )}
      {!all.length && !waiting && (
        <div className="starters">
          {starters(pack).map((q) => (
            <button key={q} type="button" onClick={() => void ask(q)}>
              <Sparkles size={14} aria-hidden="true" /> {q}
            </button>
          ))}
        </div>
      )}
      {problem && (
        <p role="alert" className="callout">
          {problem}
        </p>
      )}
      <form onSubmit={submit}>
        <input value={draft} onChange={(event) => setDraft(event.target.value)} maxLength={500} placeholder="Ask a question" aria-label="Your question" disabled={!!waiting} />
        <button type="submit" aria-label="Ask" disabled={draft.trim().length < 3 || !!waiting}>
          <ArrowUp size={16} aria-hidden="true" />
        </button>
      </form>
    </Block>
  );
}
