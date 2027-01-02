import { TeamLogo } from "../components/TeamLogo";
import styles from "./Settings.module.css";

const HOME = "https://github.com/agastyahukoo/IITM-FedEx-SMART-Center-Hackathon";

export function About() {
  return (
    <section className={styles.about} aria-labelledby="about-title">
      <TeamLogo height={120} />
      <h2 id="about-title">Tracer</h2>
      <p>Built by DesignBuildFly at MPSTME. Free to use and change under the Apache 2.0 licence.</p>
      <p>
        <a href={HOME} target="_blank" rel="noreferrer noopener">
          Source code
        </a>
        <a href={`${HOME}/blob/main/docs/GUIDE.md`} target="_blank" rel="noreferrer noopener">
          Guide
        </a>
        <a href={`${HOME}/security`} target="_blank" rel="noreferrer noopener">
          Security
        </a>
      </p>
    </section>
  );
}
