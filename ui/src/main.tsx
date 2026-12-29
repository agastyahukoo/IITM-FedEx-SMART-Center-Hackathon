import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { setTextSize, textSize } from "./shell/textSize";
import { inOwnWindow } from "./window/host";
import { WindowBar } from "./window/WindowBar";
import "./styles.css";

setTextSize(textSize());

const root = document.getElementById("root");
if (root && inOwnWindow()) {
  document.documentElement.classList.add("windowed");
  const bar = document.createElement("div");
  bar.id = "window";
  root.before(bar);
  createRoot(bar).render(<StrictMode><WindowBar /></StrictMode>);
}
if (root) createRoot(root).render(<StrictMode><App /></StrictMode>);
