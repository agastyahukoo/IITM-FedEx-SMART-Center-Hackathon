import { Copy, Database, Download, FileCode2, FileSearch, FlaskConical, RotateCcw } from "lucide-react";
import { lazy, Suspense, useMemo, useState } from "react";
import { call, type Pack, type Rehearsal as Tried } from "../../api";
import { Button } from "../../components/Button";
import { Spinner } from "../../components/Spinner";
import { problemText } from "../../models/api";
import type { CitesFor } from "../cites";
import { Diff } from "../Diff";
import { Block } from "../parts";
import { Rehearsal } from "../Rehearsal";
import { asSentence } from "../text";
import { forget, keep, kept } from "./drafts";
import { applied, filesOf, patchOf, type OpenFile } from "./files";

const Editor = lazy(() => import("./Editor"));

interface Props {
  pack: Pack;
  canEdit: boolean;
  cites: CitesFor;
  show: (id: string) => void;
}

function Files({ files, chosen, choose }: { files: OpenFile[]; chosen: string; choose: (id: string) => void }) {
  return (
    <nav className="files" aria-label="Files and records">
      {(["code", "records"] as const).map((group) => {
        const listed = files.filter((f) => f.group === group);
        return (
          listed.length > 0 && (
            <div key={group}>
              <h3>{group === "code" ? "Code" : "Records behind it"}</h3>
              {listed.map((f) => (
                <button key={f.id} aria-current={f.id === chosen ? "true" : undefined} onClick={() => choose(f.id)} title={f.path}>
                  {group === "code" ? <FileCode2 size={16} aria-hidden="true" /> : <Database size={16} aria-hidden="true" />}
                  <span>
                    <strong>{f.name}</strong>
                    <small>{group === "code" ? `${f.note}${f.revision ? ` · ${f.revision}` : ""}` : f.path}</small>
                  </span>
                </button>
              ))}
            </div>
          )
        );
      })}
    </nav>
  );
}

function marksOf(pack: Pack, file: OpenFile) {
  const change = pack.recommendation.proposed_change;
  const told = pack.recommendation.rehearsal?.recorded_error;
  if (!file.failing || file.group !== "code") return [];
  const quoted = told ?? /“([^”]+)”/.exec(pack.diagnosis.root_cause_statement)?.[1];
  const line = change?.line ?? Number(/(?:\[|line )(\d+)/.exec(quoted ?? "")?.[1] ?? 0);
  return quoted && line ? [{ line: line - file.firstLine + 1, text: `Failed here: ${quoted}` }] : [];
}

function CodeFile({ pack, file, canEdit, cites }: Props & { file: OpenFile }) {
  const { incident_id: incident, revision } = pack.identity;
  const change = pack.recommendation.proposed_change;
  const proposed = useMemo(
    () => (change && file.failing && change.file && file.path.endsWith(change.file) ? applied(file.text, change.diff) : null),
    [change, file],
  );
  const start = proposed ?? file.text;
  const key = `${incident}.${revision}.${file.id}`;
  const editable = canEdit && file.failing && file.whole;
  const [draft, setDraft] = useState(() => (editable ? kept(key) : null) ?? start);
  const [view, setView] = useState<"changes" | "failed">("changes");
  const [tried, setTried] = useState<{ of: string; result: Tried } | null>(null);
  const [busy, setBusy] = useState(false);
  const [said, say] = useState("");
  const edited = draft !== start;
  const changed = draft !== file.text;
  const path = file.path.split(" / ").pop() ?? file.name;
  const marks = useMemo(() => marksOf(pack, file), [pack, file]);
  const place = change?.line && file.failing ? change.line - file.firstLine + 1 : marks[0]?.line;
  const edit = (text: string) => {
    setDraft(text);
    say("");
    if (text === start) forget(key);
    else keep(key, text);
  };
  const copy = () => {
    const done = navigator.clipboard?.writeText(view === "failed" ? file.text : draft) ?? Promise.reject(new Error("no clipboard"));
    done.then(
      () => say("Copied"),
      () => say("Copying is not allowed here"),
    );
  };
  const download = () => {
    const url = URL.createObjectURL(new Blob([patchOf(path, file.text, draft)], { type: "text/x-patch" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = `${incident}-${file.name}.patch`;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  const test = async () => {
    setBusy(true);
    say("");
    try {
      const result = await call<Tried>(`/incidents/${incident}/packages/${revision}/trial`, {
        method: "POST",
        body: JSON.stringify({ evidence_id: file.id, text: draft }),
      });
      setTried({ of: draft, result });
    } catch (failure) {
      say(problemText(failure));
    } finally {
      setBusy(false);
    }
  };
  const status = edited ? "Your draft" : proposed ? "Tracer's proposal, not applied" : "As it failed, no change proposed";
  return (
    <>
      <div className="pane">
        <header>
          <div>
            <strong>{file.path}</strong>
            <small>
              {cites([file.id])} {file.revision && <>Revision {file.revision}. </>}
              {file.whole ? `${file.text.split("\n").length} lines, the whole file` : `Only a part of the file was read${file.total ? `, ${file.text.split("\n").length} of ${file.total} lines` : ""}`}
            </small>
          </div>
          {file.failing && (
            <div className="segment" role="group" aria-label="Version of the file">
              <button aria-pressed={view === "changes"} onClick={() => setView("changes")}>
                {edited ? "My draft" : proposed ? "With the change" : editable ? "Draft" : "File"}
              </button>
              <button aria-pressed={view === "failed"} onClick={() => setView("failed")}>
                As it failed
              </button>
            </div>
          )}
        </header>
        <Suspense fallback={<div className="editor"><Spinner label="Opening the editor" /></div>}>
          {view === "changes" && file.failing ? (
            <Editor
              key={file.id + "changes"}
              text={draft}
              against={changed || editable ? file.text : undefined}
              language={file.language}
              firstLine={file.firstLine}
              readOnly={!editable}
              label={`${file.name}, ${editable ? "editable draft" : "read only"}`}
              marks={proposed || edited ? [] : marks}
              reveal={place}
              onChange={edit}
            />
          ) : (
            <Editor key={file.id + "failed"} text={file.text} language={file.language} firstLine={file.firstLine} readOnly label={`${file.name}, as it failed, read only`} marks={marks} reveal={place} />
          )}
        </Suspense>
        <footer>
          <span className={edited ? "amber" : undefined}>
            {view === "failed" ? "As it failed" : status}
          </span>
          <span aria-live="polite">{said}</span>
          <div className="actions">
            {edited && (
              <Button size="sm" variant="ghost" icon={<RotateCcw size={15} aria-hidden="true" />} onClick={() => edit(start)}>
                Reset
              </Button>
            )}
            <Button size="sm" icon={<Copy size={15} aria-hidden="true" />} onClick={copy}>
              Copy file
            </Button>
            <Button size="sm" icon={<Download size={15} aria-hidden="true" />} onClick={download} disabled={!changed}>
              Save patch
            </Button>
            {editable && file.language === "sql" && (
              <Button size="sm" variant="primary" icon={<FlaskConical size={15} aria-hidden="true" />} busy={busy} onClick={() => void test()}>
                Test on made-up rows
              </Button>
            )}
          </div>
        </footer>
      </div>
      {editable && (
        <p className="muted aside">
          Type in the editor to make your own draft. It stays in this browser tab. Tracer never writes to your repository, and approving records a decision on Tracer's own proposal, not on your draft.
        </p>
      )}
      {tried && (
        <div role="status">
          {tried.of !== draft && <p className="callout">You have edited the draft since this test. Test it again.</p>}
          <Rehearsal tried={tried.result} cites={cites} title="Test of your version" own />
        </div>
      )}
    </>
  );
}

export function Workspace(props: Props) {
  const { pack, cites, show } = props;
  const files = useMemo(() => filesOf(pack), [pack]);
  const [chosen, choose] = useState(files[0]?.id ?? "");
  const file = files.find((f) => f.id === chosen);
  const change = pack.recommendation.proposed_change;
  const inFile = change && files.some((f) => f.failing && change.file && f.path.endsWith(change.file));
  return (
    <>
      {change && !inFile && (
        <Block title="Proposed change" note={<span className="tag accent">Not applied</span>}>
          <Diff change={change} />
          <p className="muted">
            Basis: {asSentence(change.basis)} {cites(change.evidence_ids)}
          </p>
        </Block>
      )}
      {!files.length && !change && (
        <Block title="No code involved">
          <p>Tracer read no code or configuration file in this investigation, and it proposes no change to one.</p>
        </Block>
      )}
      {file && (
        <section className="workspace" aria-label="Code and records">
          <Files files={files} chosen={chosen} choose={choose} />
          <div className="stage">
            {file.group === "code" ? (
              <CodeFile key={file.id} {...props} file={file} />
            ) : (
              <div className="pane">
                <header>
                  <div>
                    <strong>{file.name}</strong>
                    <small>{file.path}</small>
                  </div>
                  <Button size="sm" icon={<FileSearch size={15} aria-hidden="true" />} onClick={() => show(file.id)}>
                    Source record {file.id}
                  </Button>
                </header>
                <Suspense fallback={<div className="editor"><Spinner label="Opening the record" /></div>}>
                  <Editor key={file.id} text={file.text} language={file.language} firstLine={1} readOnly label={`${file.name}, read only`} marks={[]} />
                </Suspense>
              </div>
            )}
          </div>
        </section>
      )}
    </>
  );
}
