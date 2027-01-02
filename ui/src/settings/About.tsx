import "@fontsource/caveat/latin-500.css";
import { version } from "../../package.json";
import { TeamLogo } from "../components/TeamLogo";
import styles from "./Settings.module.css";

const HOME = "https://github.com/agastyahukoo/IITM-FedEx-SMART-Center-Hackathon";
const LINKS = [
  ["Source code", HOME],
  ["Guide", `${HOME}/blob/main/docs/GUIDE.md`],
  ["Security", `${HOME}/security`],
  ["Licence", `${HOME}/blob/main/LICENSE`],
] as const;

export function About() {
  return (
    <section className={styles.about} aria-labelledby="about-title">
      <header>
        <TeamLogo height={104} />
        <div>
          <h2 id="about-title">Tracer</h2>
          <p>Version {version}</p>
          <p>Built by DesignBuildFly at MPSTME</p>
        </div>
      </header>
      <figure>
        <blockquote>“Data! data! data!” he cried impatiently. “I can’t make bricks without clay.”</blockquote>
        <figcaption>Sherlock Holmes, in The Adventure of the Copper Beeches by Arthur Conan Doyle</figcaption>
      </figure>
      <div className={styles.note}>
        <p>Hi! Somebody always gets the call when a pipeline breaks at 3 a.m. We made Tracer for that person.</p>
        <p>Thank you for trying it. Now go get some sleep.</p>
        <p>The DesignBuildFly team</p>
      </div>
      <nav aria-label="About Tracer">
        {LINKS.map(([label, page]) => (
          <a key={label} href={page} target="_blank" rel="noreferrer noopener">
            {label}
          </a>
        ))}
      </nav>
    </section>
  );
}
