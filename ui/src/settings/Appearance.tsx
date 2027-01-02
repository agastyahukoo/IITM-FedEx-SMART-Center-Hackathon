import { Check, Minus, Pipette, Plus } from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "../components/Button";
import { shortcut } from "../shell/keys";
import { ACCENTS, accentColours, choices, SCALES, scaleStep, setLook, USUAL, useLook, type Choice } from "../shell/look";
import { inOwnWindow } from "../window/host";
import styles from "./Settings.module.css";

function Option({ label, text, children }: { label: string; text?: string; children: ReactNode }) {
  return (
    <li>
      <div>
        <h3>{label}</h3>
        {text && <p>{text}</p>}
      </div>
      {children}
    </li>
  );
}

function Pick({ name, label }: { name: Choice; label: string }) {
  const look = useLook();
  return (
    <div className="segment" role="group" aria-label={label}>
      {choices(name).map((c) => (
        <button key={c.id} type="button" aria-pressed={look[name] === c.id} onClick={() => setLook({ [name]: c.id })}>
          {c.label}
        </button>
      ))}
    </div>
  );
}

export function Appearance() {
  const look = useLook();
  const own = !ACCENTS.some((a) => a.colour === look.accent);
  const same = (Object.keys(USUAL) as (keyof typeof USUAL)[]).every((k) => look[k] === USUAL[k]);
  return (
    <section aria-labelledby="display-title">
      <h2 id="display-title">Appearance</h2>
      <p className="muted">Kept on this computer only.</p>
      <ul className={styles.options}>
        <Option label="Accent colour" text="Buttons, switches and the chosen item">
          <div className={styles.accents} role="group" aria-label="Accent colour">
            {ACCENTS.map(({ label, colour }) => (
              <button key={colour} type="button" aria-label={label} title={label} aria-pressed={look.accent === colour} style={{ background: colour, color: accentColours(colour)["--on-select"] }} onClick={() => setLook({ accent: colour })}>
                {look.accent === colour && <Check size={14} strokeWidth={3} aria-hidden="true" />}
              </button>
            ))}
            <label title="Your own colour" data-chosen={own || undefined} style={own ? { background: look.accent, color: accentColours(look.accent)["--on-select"] } : undefined}>
              <Pipette size={13} aria-hidden="true" />
              <input type="color" aria-label="Your own colour" value={look.accent} onChange={(event) => setLook({ accent: event.target.value })} />
            </label>
          </div>
        </Option>
        <Option label="Background">
          <Pick name="shade" label="Background" />
        </Option>
        <Option label="Interface size" text={inOwnWindow() ? `Everything at once. Also ${shortcut("+")}, ${shortcut("−")} and ${shortcut("0")}` : `In a browser, use ${shortcut("+")} and ${shortcut("−")}`}>
          {inOwnWindow() && (
            <div className={styles.stepper} role="group" aria-label="Interface size">
              <button type="button" className="icon-btn" aria-label="Smaller" disabled={look.scale === SCALES[0]} onClick={() => setLook({ scale: scaleStep(look.scale, -1) })}>
                <Minus size={15} aria-hidden="true" />
              </button>
              <output>{look.scale}%</output>
              <button type="button" className="icon-btn" aria-label="Larger" disabled={look.scale === SCALES.at(-1)} onClick={() => setLook({ scale: scaleStep(look.scale, 1) })}>
                <Plus size={15} aria-hidden="true" />
              </button>
            </div>
          )}
        </Option>
        <Option label="Text size">
          <Pick name="text" label="Text size" />
        </Option>
        <Option label="Corners">
          <Pick name="corners" label="Corners" />
        </Option>
        <Option label="Animations">
          <Pick name="motion" label="Animations" />
        </Option>
      </ul>
      {!same && (
        <div className="actions">
          <Button size="sm" variant="ghost" onClick={() => setLook(USUAL)}>
            Back to the usual look
          </Button>
        </div>
      )}
    </section>
  );
}
