import { HardDrive, ShieldCheck, UserCheck } from "lucide-react";
import { Mark, TeamLogo } from "../components/TeamLogo";
import styles from "./Login.module.css";

const POINTS = [
  { icon: ShieldCheck, title: "Read-only", text: "It reads logs, runs and history. It cannot change, restart or delete anything." },
  { icon: UserCheck, title: "A person decides", text: "Every diagnosis waits for a reviewer to approve or reject it." },
  { icon: HardDrive, title: "Private by default", text: "Models run on this computer. Nothing goes to an online service unless an administrator allows it." },
];

export function About() {
  return (
    <aside className={styles.about} data-side="welcome" aria-label="About Tracer">
      <div className={styles.brand} data-drag>
        <Mark size={25} />
        Tracer
      </div>
      <div>
        <h2>Find why a data pipeline failed, with the evidence</h2>
        <ul>
          {POINTS.map(({ icon: Icon, title, text }) => (
            <li key={title}>
              <Icon size={18} aria-hidden="true" />
              <span>
                <strong>{title}</strong>
                {text}
              </span>
            </li>
          ))}
        </ul>
      </div>
      <footer>
        <TeamLogo height={92} />
        <span>Built by DesignBuildFly at MPSTME</span>
      </footer>
    </aside>
  );
}
