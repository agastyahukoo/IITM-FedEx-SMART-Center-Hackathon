import { X } from "lucide-react";
import { useLayoutEffect, useState } from "react";
import { rehearse, type Session } from "../api";
import { Button } from "../components/Button";
import { FirstAccount } from "./FirstAccount";
import { play } from "./play";
import { Welcome } from "./Welcome";
import { Wizard } from "./Wizard";
import styles from "./Rehearsal.module.css";

/** The first setup once more, for showing it to people. Nothing in it is saved. */
export function Rehearsal({ session, onDone }: { session: Session; onDone: (incidentId: string | null) => void }) {
  const [at, setAt] = useState<"welcome" | "account" | "wizard" | null>(null);
  useLayoutEffect(() => {
    rehearse(play(session));
    setAt("welcome");
    return () => rehearse(null);
  }, [session]);
  return (
    <>
      {at === "welcome" && <Welcome onDone={() => setAt("account")} />}
      {at === "account" && <FirstAccount token="demo" onDone={() => setAt("wizard")} />}
      {at === "wizard" && <Wizard session={session} offline={false} onSession={() => undefined} onFinished={onDone} />}
      <div className={styles.demo} role="note">
        <span>
          <strong>Demo</strong> Nothing is saved
        </span>
        <Button size="sm" icon={<X size={14} aria-hidden="true" />} onClick={() => onDone(null)}>
          Leave
        </Button>
      </div>
    </>
  );
}
