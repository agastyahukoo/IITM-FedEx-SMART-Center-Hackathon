import { ModelLogo } from "../components/ModelLogo";
import { FIT_LABEL } from "./format";
import { GetButton, type Getting } from "./GetButton";
import type { CardModel } from "./view";
import styles from "./Store.module.css";

export function about(model: CardModel): string {
  if (model.installed) return [model.size, model.speed ? `${model.speed} tok/s` : null, model.tested && !model.verified ? "Did not pass the test" : null].filter(Boolean).join(" · ");
  return [model.size, model.fit && model.fit.verdict !== "wont_fit" ? FIT_LABEL[model.fit.verdict] : null].filter(Boolean).join(" · ");
}

export function StoreCard({ model, onOpen, ...getting }: Getting & { model: CardModel; onOpen: () => void }) {
  return (
    <article className={styles.card} aria-label={model.display}>
      <ModelLogo family={model.family} size={44} />
      <div>
        <button type="button" onClick={onOpen}>
          <h3>{model.display}</h3>
        </button>
        {model.badge && <span className={styles.badge}>{model.badge}</span>}
        <p>{model.note?.split(/(?<=\.)\s/)[0]}</p>
      </div>
      <div className={styles.get}>
        <GetButton model={model} {...getting} />
      </div>
      <small>{about(model)}</small>
    </article>
  );
}
