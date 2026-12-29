import { useState } from "react";
import { SIZES, setTextSize, textSize } from "../shell/textSize";

export function Appearance() {
  const [size, choose] = useState(textSize);
  return (
    <section aria-labelledby="display-title">
      <h2 id="display-title">Text size</h2>
      <p className="muted">Applies to this computer only.</p>
      <div className="segment" role="group" aria-label="Text size">
        {SIZES.map((s) => (
          <button
            key={s.id}
            type="button"
            aria-pressed={size === s.id}
            onClick={() => {
              setTextSize(s.id);
              choose(s.id);
            }}
          >
            {s.label}
          </button>
        ))}
      </div>
    </section>
  );
}
