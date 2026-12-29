import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "../../ui/src/App";
import "../../ui/src/styles.css";
import { sealLinks, sealNetwork } from "./guard";
import { library } from "./library";
import { Replay, SHOW } from "./Replay";
import "./replay.css";
import { replay, type Refusal } from "./transport";

const refused: Refusal[] = [];
Object.defineProperty(window, "replayRefusals", { value: () => refused.map((r) => ({ ...r })) });
sealNetwork(window, replay(library, refused), refused);
sealLinks(document, (path) => window.dispatchEvent(new CustomEvent(SHOW, { detail: path })), refused);

const mount = (id: string, content: React.ReactNode) => {
  const root = document.getElementById(id);
  if (root) createRoot(root).render(<StrictMode>{content}</StrictMode>);
};
mount("root", <App />);
mount("replay", <Replay cases={library} />);
