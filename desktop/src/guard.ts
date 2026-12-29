import { API, type Refusal } from "./transport";

const NATIVE = /^(?:ipc:\/\/localhost|http:\/\/ipc\.localhost)\/(?:live_configured|open_live)$/;

type Fetch = typeof window.fetch;

export function sealNetwork(target: Window & typeof globalThis, offline: Fetch, refused: Refusal[]): void {
  const native = target.fetch.bind(target);
  target.fetch = (input, init) => {
    const url = input instanceof Request ? input.url : String(input);
    return NATIVE.test(url) ? native(input, init) : offline(input, init);
  };
  const deny = (kind: string) =>
    function denied(...args: unknown[]): never {
      refused.push({ method: kind, path: String(args[0] ?? "") });
      throw new TypeError("the offline replay makes no network request");
    };
  const closed = { configurable: false, writable: false };
  Object.defineProperty(target, "XMLHttpRequest", { ...closed, value: deny("XMLHttpRequest") });
  Object.defineProperty(target, "WebSocket", { ...closed, value: deny("WebSocket") });
  Object.defineProperty(target, "EventSource", { ...closed, value: deny("EventSource") });
  target.navigator.sendBeacon = (url) => {
    refused.push({ method: "sendBeacon", path: String(url) });
    return false;
  };
  target.open = (url) => {
    refused.push({ method: "open", path: String(url ?? "") });
    return null;
  };
}

export function sealLinks(target: Document, show: (path: string) => void, refused: Refusal[]): void {
  const follow = (event: MouseEvent) => {
    const link = event.target instanceof Element ? event.target.closest("a") : null;
    const href = link?.getAttribute("href");
    if (!href || href.startsWith("#")) return;
    event.preventDefault();
    event.stopPropagation();
    if (href.startsWith(`${API}/`)) show(href);
    else refused.push({ method: "link", path: href });
  };
  target.addEventListener("click", follow, true);
  target.addEventListener("auxclick", follow, true);
  target.addEventListener("submit", (event) => event.preventDefault(), true);
}
