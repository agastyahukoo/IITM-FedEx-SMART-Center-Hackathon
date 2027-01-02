import * as Dialog from "@radix-ui/react-dialog";
import { ArrowLeft, Check, ExternalLink, Search, SlidersHorizontal, X } from "lucide-react";
import { useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { ModelLogo } from "../components/ModelLogo";
import { Notice } from "../components/Notice";
import { Spinner } from "../components/Spinner";
import { useReturnFocus } from "../components/useReturnFocus";
import { familyOf, formatCount, formatDate, formatWeight } from "./format";
import { askedSort, LIBRARIES, narrowFound, narrowPicks, SIZES, SORTS, USUAL_FILTERS, type Filters } from "./narrow";
import type { BrowseItem } from "./types";
import { useStoreSearch } from "./useStoreSearch";
import type { CardModel } from "./view";
import styles from "./Finder.module.css";

interface Props {
  shelf: CardModel[];
  /** Whether the public libraries may be searched, and if not, why. */
  closed: string | null;
  machine: string;
  onClose: () => void;
  pickDetails: (model: CardModel) => ReactNode;
  foundDetails: (item: BrowseItem) => ReactNode;
}

type Row = { key: string; title: string; family: string; sub: string; note?: string | null; page: string | null } & ({ pick: CardModel } | { found: BrowseItem });

function pageOf(item: BrowseItem): string {
  if (item.source === "huggingface") return `https://huggingface.co/${item.repo ?? item.title}`;
  const name = item.name ?? item.title;
  return `https://ollama.com/${name.includes("/") ? name : `library/${name}`}`;
}

const pickRow = (model: CardModel): Row => ({
  key: `picks/${model.key}`,
  title: model.display,
  family: model.family,
  sub: [model.installed ? "On this computer" : model.badge, model.weight !== null ? formatWeight(model.weight) : null, model.size].filter(Boolean).join(" · "),
  note: model.note,
  page: null,
  pick: model,
});

function foundRow(item: BrowseItem): Row {
  const sizes = item.parameters_b ?? [];
  const range = sizes.length ? [...new Set([Math.min(...sizes), Math.max(...sizes)])].map(formatWeight).join(" to ") : null;
  return {
    key: `${item.source}/${item.repo ?? item.name ?? item.title}`,
    title: item.title,
    family: familyOf(item.repo ?? item.name ?? item.title),
    sub: [item.source === "huggingface" ? "Hugging Face" : "Ollama", range, item.downloads ? `${formatCount(item.downloads)} downloads` : null, item.updated ? formatDate(item.updated) : null].filter(Boolean).join(" · "),
    page: pageOf(item),
    found: item,
  };
}

/** Looks for a model everywhere at once: the list on the left, the chosen one on the right. */
export function Finder({ shelf, closed, machine, onClose, pickDetails, foundDetails }: Props) {
  const focus = useReturnFocus();
  const [words, setWords] = useState("");
  const [filters, setFilters] = useState<Filters>(USUAL_FILTERS);
  const [chosen, choose] = useState<string | null>(null);
  const list = useRef<HTMLUListElement>(null);
  const search = useStoreSearch(words, askedSort(filters.sort), closed === null && filters.library !== "picks");
  const picks = useMemo(() => narrowPicks(shelf, words, filters).map(pickRow), [shelf, words, filters]);
  const found = useMemo(() => narrowFound(search.items, filters).map(foundRow), [search.items, filters]);
  const rows = [...picks, ...found];
  const open = rows.find((r) => r.key === chosen) ?? null;
  const shown = open ?? rows[0] ?? null;
  const set = (next: Partial<Filters>) => {
    setFilters({ ...filters, ...next });
    choose(null);
  };
  const changed = filters.library !== USUAL_FILTERS.library || filters.size !== USUAL_FILTERS.size || !filters.fits;
  const move = (event: KeyboardEvent) => {
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (!step || !rows.length) return;
    event.preventDefault();
    const at = Math.min(Math.max(rows.findIndex((r) => r === shown) + step, 0), rows.length - 1);
    choose(rows[at]!.key);
    list.current?.querySelectorAll("button")[at]?.scrollIntoView({ block: "nearest" });
  };
  const group = (title: string, members: Row[]) =>
    members.length > 0 && (
      <>
        <li className={styles.group} role="presentation">
          {title}
        </li>
        {members.map((r) => (
          <li key={r.key}>
            <button type="button" aria-current={r === shown || undefined} onClick={() => choose(r.key)}>
              <ModelLogo family={r.family} size={32} />
              <span>
                <strong>{r.title}</strong>
                <small>{r.sub}</small>
              </span>
            </button>
          </li>
        ))}
      </>
    );
  return (
    <Dialog.Root open onOpenChange={(next) => !next && onClose()}>
      <Dialog.Portal>
        <Dialog.Overlay className="veil" />
        <Dialog.Content {...focus} className={styles.finder} aria-describedby={undefined} data-open={open ? "" : undefined}>
          <Dialog.Title className="unseen">Find a model</Dialog.Title>
          <div className={styles.left}>
            <label className={styles.search}>
              <Search size={17} aria-hidden="true" />
              <input
                type="search"
                aria-label="Search models"
                placeholder="Search Ollama and Hugging Face"
                value={words}
                autoFocus
                spellCheck={false}
                onKeyDown={move}
                onChange={(event) => {
                  setWords(event.target.value);
                  choose(null);
                }}
              />
              {search.looking && <Spinner size={15} />}
            </label>
            <div className={styles.filters}>
              <div className={styles.chips} role="group" aria-label="Where to look">
                {LIBRARIES.map((l) => (
                  <button key={l.id} type="button" aria-pressed={filters.library === l.id} onClick={() => set({ library: l.id })}>
                    {l.label}
                  </button>
                ))}
              </div>
              <div className={styles.chips}>
                <button type="button" aria-pressed={filters.fits} onClick={() => set({ fits: !filters.fits })}>
                  {filters.fits && <Check size={13} aria-hidden="true" />}
                  Runs here
                </button>
                <select aria-label="Size" value={filters.size} data-set={filters.size !== "any" || undefined} onChange={(event) => set({ size: event.target.value as Filters["size"] })}>
                  {SIZES.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.label}
                    </option>
                  ))}
                </select>
                <select aria-label="Sort by" value={filters.sort} onChange={(event) => set({ sort: event.target.value as Filters["sort"] })}>
                  {SORTS.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.label}
                    </option>
                  ))}
                </select>
              </div>
            </div>
            <div className={styles.scroll}>
              <ul ref={list} aria-label="Search results" aria-busy={search.looking}>
                {group("Tracer's list", picks)}
                {group(words.trim() ? "Found online" : "Popular now", found)}
              </ul>
              {closed && filters.library !== "picks" && <p className={styles.quiet}>{closed}</p>}
              {search.problem && <Notice kind="error" title="The search did not work">{search.problem}</Notice>}
              {!rows.length && search.looking && <p className={styles.quiet}>Searching…</p>}
              {!rows.length && !search.looking && !search.problem && (
                <div className={styles.nothing}>
                  <SlidersHorizontal size={20} aria-hidden="true" />
                  <p>No model matches.</p>
                  {changed && (
                    <button type="button" className="link" onClick={() => set({ library: "all", size: "any", fits: false })}>
                      Show every size and library
                    </button>
                  )}
                </div>
              )}
            </div>
            <p className={styles.machine}>{machine}</p>
          </div>
          <section className={styles.right} aria-label="Chosen model">
            <div className={styles.bar}>
              <button type="button" className={`link ${styles.back}`} onClick={() => choose(null)}>
                <ArrowLeft size={15} aria-hidden="true" />
                Results
              </button>
              <Dialog.Close className="icon-btn" aria-label="Close">
                <X size={17} aria-hidden="true" />
              </Dialog.Close>
            </div>
            {shown && (
              <div className={styles.details} key={shown.key}>
                <header>
                  <ModelLogo family={shown.family} size={48} />
                  <div>
                    <h2>{shown.title}</h2>
                    {shown.page ? (
                      <a href={shown.page} target="_blank" rel="noreferrer">
                        {"found" in shown && shown.found.source === "huggingface" ? "Hugging Face" : "Ollama library"} <ExternalLink size={12} aria-hidden="true" />
                      </a>
                    ) : (
                      <p>{"pick" in shown && shown.pick.subtitle}</p>
                    )}
                  </div>
                </header>
                {"pick" in shown ? pickDetails(shown.pick) : foundDetails(shown.found)}
              </div>
            )}
          </section>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
