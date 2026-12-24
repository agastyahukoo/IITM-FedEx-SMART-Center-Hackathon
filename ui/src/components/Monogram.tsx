import { familyColour, monogramLetter } from "../models/format";
import styles from "./Monogram.module.css";

export function Monogram({ family, size = 44, label }: { family: string; size?: number; label?: string }) {
  return (
    <span
      className={styles.tile}
      style={{ background: familyColour(family), width: size, height: size, fontSize: size * 0.46 }}
      {...(label ? { role: "img", "aria-label": label } : { "aria-hidden": true })}
    >
      {monogramLetter(family)}
    </span>
  );
}
