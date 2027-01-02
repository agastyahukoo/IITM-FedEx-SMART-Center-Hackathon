import { Check, Copy } from "lucide-react";
import { useState } from "react";
import styles from "./Sources.module.css";

/** A command to type elsewhere, with a button that copies it. */
export function Command({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  const copy = () =>
    void (navigator.clipboard?.writeText(text) ?? Promise.reject(new Error("no clipboard"))).then(
      () => {
        setCopied(true);
        window.setTimeout(() => setCopied(false), 2000);
      },
      () => undefined,
    );
  return (
    <div className={styles.command}>
      <code>{text}</code>
      <button type="button" className="icon-btn" aria-label={copied ? "Copied" : "Copy the command"} onClick={copy}>
        {copied ? <Check size={15} aria-hidden="true" /> : <Copy size={15} aria-hidden="true" />}
      </button>
    </div>
  );
}
