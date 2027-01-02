import { useEffect, useState } from "react";
import { modelsApi, problemText } from "./api";
import type { BrowseItem, BrowseSort } from "./types";

const PAUSE_MS = 350;
// Models for other work than writing. They cannot reply to Tracer.
const OTHER_WORK = /embed|rerank|ocr|whisper|guard|diffusion|vision-only/i;
const SOURCES = ["ollama", "huggingface"] as const;

export interface StoreSearch {
  items: BrowseItem[];
  looking: boolean;
  problem: string | null;
}

const NOTHING: StoreSearch = { items: [], looking: false, problem: null };

/** Looks through the Ollama library and Hugging Face together, once the person stops typing. */
export function useStoreSearch(words: string, sort: BrowseSort, allowed: boolean): StoreSearch {
  const [found, setFound] = useState<StoreSearch>(NOTHING);
  const wanted = words.trim();
  useEffect(() => {
    if (!allowed) {
      setFound(NOTHING);
      return;
    }
    let live = true;
    setFound((old) => ({ ...old, looking: true, problem: null }));
    const timer = window.setTimeout(
      () => {
        void Promise.allSettled(SOURCES.map((source) => modelsApi.browse(source, wanted, sort))).then((answers) => {
          if (!live) return;
          const items = answers.flatMap((a) => (a.status === "fulfilled" ? a.value.items : [])).filter((i) => !OTHER_WORK.test(i.title));
          const failed = answers.find((a) => a.status === "rejected");
          setFound({ items, looking: false, problem: failed && !items.length ? problemText(failed.reason, "The libraries could not be searched.") : null });
        });
      },
      wanted ? PAUSE_MS : 0,
    );
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [wanted, sort, allowed]);
  return found;
}
