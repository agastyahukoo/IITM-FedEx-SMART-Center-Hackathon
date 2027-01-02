import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { onMac } from "./shell/keys";
import { startLook } from "./shell/look";
import { inOwnWindow, keepOneWindow } from "./window/host";
import { WindowBar } from "./window/WindowBar";
import "./styles.css";

startLook();
if (onMac) document.documentElement.classList.add("mac");

const root = document.getElementById("root");
if (root && inOwnWindow()) {
  document.documentElement.classList.add("windowed");
  keepOneWindow();
  const bar = document.createElement("div");
  bar.id = "window";
  root.before(bar);
  createRoot(bar).render(<StrictMode><WindowBar /></StrictMode>);
}
if (root) createRoot(root).render(<StrictMode><App /></StrictMode>);
