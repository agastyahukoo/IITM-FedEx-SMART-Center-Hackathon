const ask = (action) => window.open(`/window/${action}`);
const at = (id) => document.getElementById(id);

if (/mac/i.test(navigator.platform)) document.documentElement.classList.add("mac");
at("bar").addEventListener("mousedown", (event) => {
  if (event.button !== 0 || event.target.closest("button")) return;
  event.preventDefault();
  ask(event.detail === 2 ? "maximise" : "drag");
});
for (const button of document.querySelectorAll("[data-ask]")) {
  button.addEventListener("click", () => {
    if (button.dataset.ask === "retry") {
      at("text").textContent = "Starting";
      at("failed").hidden = true;
      document.body.classList.remove("wrong");
    }
    ask(button.dataset.ask);
  });
}
window.addEventListener("tracer-window", ({ detail: told }) => {
  const text = told.status ?? told.text;
  if (text) at("text").textContent = text;
  if (told.kind !== "error") return;
  at("detail").textContent = told.detail ?? "";
  at("detail").hidden = !told.detail;
  at("failed").hidden = false;
  document.body.classList.add("wrong");
});
