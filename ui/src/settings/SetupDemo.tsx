import { Play } from "lucide-react";

export const DEMO = "/setup-demo";

export function SetupDemo() {
  return (
    <section aria-labelledby="demo-title">
      <h2 id="demo-title">Show the first setup again</h2>
      <p className="muted">For showing Tracer to other people, from the welcome screen to the sample incident.</p>
      <p>
        The download and the test are played in a few seconds, and nothing is saved. Your accounts, keys, models and incidents stay as they are. Any field may stay empty.
      </p>
      <div className="actions">
        <a className="btn primary" href={`#${DEMO}`}>
          <Play size={15} aria-hidden="true" />
          Start the demo
        </a>
      </div>
    </section>
  );
}
