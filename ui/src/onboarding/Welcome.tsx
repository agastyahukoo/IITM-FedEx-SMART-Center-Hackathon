import { ArrowRight } from "lucide-react";
import { useEffect, useState } from "react";
import { DrawnLogo } from "../components/TeamLogo";
import { Button } from "../components/Button";
import styles from "./Welcome.module.css";

const SEEN = "tracer-welcomed";

export const welcomed = () => sessionStorage.getItem(SEEN) === "1";

/** The very first screen: the team's logo draws itself, and one button goes on. */
export function Welcome({ onDone }: { onDone: () => void }) {
  const [leaving, setLeaving] = useState(false);
  const leave = () => {
    sessionStorage.setItem(SEEN, "1");
    setLeaving(true);
  };
  useEffect(() => {
    const press = (event: KeyboardEvent) => event.key === "Enter" && !(event.target instanceof HTMLButtonElement) && leave();
    window.addEventListener("keydown", press);
    return () => window.removeEventListener("keydown", press);
  }, []);
  return (
    <main className={leaving ? `${styles.welcome} ${styles.leaving}` : styles.welcome} onAnimationEnd={(event) => leaving && event.target === event.currentTarget && onDone()}>
      <DrawnLogo height={168} className={styles.logo} />
      <h1>Welcome to Tracer</h1>
      <p>Find out why a data pipeline failed, with the evidence.</p>
      <Button variant="primary" onClick={leave}>
        Get started
        <ArrowRight size={16} aria-hidden="true" />
      </Button>
      <small>Built by DesignBuildFly at MPSTME</small>
    </main>
  );
}
