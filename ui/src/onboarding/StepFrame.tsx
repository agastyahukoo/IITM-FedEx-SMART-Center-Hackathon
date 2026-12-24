import { ArrowLeft, ArrowRight } from "lucide-react";
import { useEffect, useRef, type ReactNode } from "react";
import { Button } from "../components/Button";
import styles from "./StepFrame.module.css";

interface Next {
  label: string;
  onClick: () => void;
  disabled?: boolean;
  busy?: boolean;
}

interface Props {
  title: string;
  subtitle?: string;
  children: ReactNode;
  onBack?: () => void;
  next?: Next;
  aside?: ReactNode;
}

export function StepFrame({ title, subtitle, children, onBack, next, aside }: Props) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus({ preventScroll: true });
  }, []);
  return (
    <section className={styles.frame} aria-labelledby="step-title">
      <header className={styles.head}>
        <h1 id="step-title" ref={heading} tabIndex={-1}>{title}</h1>
        {subtitle && <p>{subtitle}</p>}
      </header>
      <div className={styles.body}>{children}</div>
      {(onBack || next || aside) && (
      <footer className={styles.footer}>
        <div>
          {onBack && (
            <Button variant="ghost" icon={<ArrowLeft size={16} aria-hidden="true" />} onClick={onBack}>
              Back
            </Button>
          )}
        </div>
        <div className={styles.right}>
          {aside}
          {next && (
            <Button variant="primary" onClick={next.onClick} disabled={next.disabled} busy={next.busy}>
              {next.label}
              {!next.busy && <ArrowRight size={16} aria-hidden="true" />}
            </Button>
          )}
        </div>
      </footer>
      )}
    </section>
  );
}
