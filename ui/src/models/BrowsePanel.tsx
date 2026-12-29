import { ArrowLeft, Search, ShieldAlert } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Button } from "../components/Button";
import { Notice } from "../components/Notice";
import { Spinner } from "../components/Spinner";
import { Toggle } from "../components/Toggle";
import { modelsApi, problemText } from "./api";
import type { BrowseItem, InstalledModel } from "./types";
import { ModelRow, type RowActions } from "./ModelRow";
import { fromBrowse } from "./view";
import list from "./ModelRow.module.css";
import styles from "./BrowsePanel.module.css";

interface Props {
  offline: boolean;
  installed: InstalledModel[];
  actions: RowActions;
}

type Source = "ollama" | "huggingface";

export function BrowsePanel({ offline, installed, actions }: Props) {
  const [advanced, setAdvanced] = useState(false);
  const [source, setSource] = useState<Source>("ollama");
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<BrowseItem[] | null>(null);
  const [chosen, setChosen] = useState<BrowseItem | null>(null);
  const [variants, setVariants] = useState<BrowseItem[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const search = async (event: FormEvent) => {
    event.preventDefault();
    setLoading(true);
    setProblem(null);
    setChosen(null);
    setVariants(null);
    try {
      setResults((await modelsApi.browse(source, query.trim())).items);
    } catch (error) {
      setProblem(problemText(error, "The catalogue could not be searched."));
      setResults(null);
    } finally {
      setLoading(false);
    }
  };

  const open = async (item: BrowseItem) => {
    setChosen(item);
    setVariants(null);
    setLoading(true);
    setProblem(null);
    try {
      const ref = item.source === "huggingface" ? (item.repo ?? item.title) : (item.name ?? item.title);
      setVariants((await modelsApi.variants(item.source, ref)).items);
    } catch (error) {
      setProblem(problemText(error, "The versions could not be loaded."));
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className={styles.panel}>
      <div className={styles.toggle}>
        <Toggle id="advanced" checked={advanced} onChange={setAdvanced} />
        <label htmlFor="advanced">
          <strong>Advanced</strong>
          <span>Search the public Ollama library and Hugging Face for any model.</span>
        </label>
      </div>
      {!advanced && (
        <p className="muted">Turn on Advanced to search beyond Tracer's curated list. Curated models are on the Recommended tab.</p>
      )}
      {advanced && offline && (
        <Notice kind="offline" title="Browsing is off">
          This system is in offline mode, so Tracer cannot reach any model catalogue. Installed models still work.
        </Notice>
      )}
      {advanced && !offline && (
        <>
          <Notice kind="warning" title="Not verified by Tracer">
            Models found here have not been reviewed. Check the licence on the model page, and test every model before using it.
          </Notice>
          <form className={styles.search} onSubmit={(event) => void search(event)} role="search">
            <div className="segment" role="radiogroup" aria-label="Where to search">
              {(["ollama", "huggingface"] as const).map((value) => (
                <button
                  key={value}
                  type="button"
                  role="radio"
                  aria-checked={source === value}
                  onClick={() => setSource(value)}
                >
                  {value === "ollama" ? "Ollama library" : "Hugging Face"}
                </button>
              ))}
            </div>
            <input
              aria-label="Search models"
              placeholder={source === "ollama" ? "Search, for example llama" : "Search GGUF repositories"}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              minLength={2}
              required
            />
            <Button type="submit" variant="primary" icon={<Search size={16} aria-hidden="true" />} busy={loading && !chosen}>
              Search
            </Button>
          </form>
          {problem && <Notice kind="error" title="Something went wrong">{problem}</Notice>}
          {loading && <Spinner label="Looking…" />}
          {!chosen && results && results.length === 0 && !loading && (
            <p className="muted">Nothing matched that search.</p>
          )}
          {!chosen && results && results.length > 0 && (
            <ul className={styles.results} aria-label="Search results">
              {results.map((item) => (
                <li key={item.name ?? item.repo ?? item.title}>
                  <button type="button" onClick={() => void open(item)}>
                    <span>{item.title}</span>
                    {item.downloads !== undefined && <small>{item.downloads.toLocaleString()} downloads</small>}
                    <ShieldAlert size={15} aria-label="Not verified by Tracer" />
                  </button>
                </li>
              ))}
            </ul>
          )}
          {chosen && (
            <div className={styles.variants}>
              <Button variant="ghost" size="sm" icon={<ArrowLeft size={15} aria-hidden="true" />} onClick={() => { setChosen(null); setVariants(null); }}>
                Back to results
              </Button>
              <h3>{chosen.title}</h3>
              {variants && variants.length === 0 && <p className="muted">No downloadable versions with a known size were found.</p>}
              {variants && variants.length > 0 && (
                <div className={list.list}>
                  {variants.map((variant) => {
                    const row = fromBrowse(variant, installed);
                    return <ModelRow key={row.key} model={row} {...actions} />;
                  })}
                </div>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}
