// Все ссылки остаются в HTML и доступны при отключённых сценариях.
const choices = document.getElementById("choices");
const guide = document.getElementById("guide");
const fields = ["platform", "stack", "library"];

function showRoute() {
  const values = Object.fromEntries(new FormData(choices));
  values.runtime = values.platform === "podman" ? "podman" : "compose";
  const media = values.stack !== "ha";
  document.getElementById("library").hidden = !media;
  if (!media) delete values.library;

  for (const item of guide.querySelectorAll("[data-platform], [data-stack], [data-library], [data-runtime]")) {
    item.hidden = Object.entries(item.dataset).some(([key, list]) => !list.split(" ").includes(values[key]));
  }
  const names = fields.filter(key => values[key]).map(key =>
    choices.querySelector('input[name="' + key + '"]:checked').parentElement.textContent.trim()
  );
  document.getElementById("selection").textContent = names.join(" · ");
}

function restoreRoute() {
  const route = new URLSearchParams(location.hash.slice(1));
  if (route.has("platform")) {
    for (const key of fields) {
      const inputs = Array.from(choices.querySelectorAll('input[name="' + key + '"]'));
      const selected = inputs.find(input => input.value === route.get(key));
      (selected || inputs.find(input => input.defaultChecked)).checked = true;
    }
  }
  showRoute();
}

choices.addEventListener("change", () => {
  showRoute();
  const route = new URLSearchParams(new FormData(choices));
  if (route.get("stack") === "ha") route.delete("library");
  history.replaceState(null, "", "#" + route);
});
choices.querySelector("button").addEventListener("click", () => {
  guide.focus({ preventScroll: true });
  guide.scrollIntoView({ block: "start" });
});
window.addEventListener("pageshow", restoreRoute);
window.addEventListener("hashchange", restoreRoute);
restoreRoute();
choices.hidden = false;
