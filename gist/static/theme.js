// Apply before the first paint. Storage may be blocked in an embedded Space.
(() => {
  const key = "hf-gist-theme";
  const root = document.documentElement;
  function apply(value) {
    const mode = value === "light" || value === "dark" ? value : "system";
    root.dataset.theme = mode;
    const select = document.getElementById("theme");
    if (select) {
      select.value = mode;
      select.parentElement.title = `Appearance: ${mode}`;
    }
  }
  try { apply(localStorage.getItem(key)); } catch { apply("system"); }
  window.addEventListener("storage", e => {
    if (e.key === key || e.key === null) apply(e.newValue);
  });
  document.addEventListener("DOMContentLoaded", () => {
    apply(root.dataset.theme);
    document.getElementById("theme").onchange = e => {
      apply(e.target.value);
      try { localStorage.setItem(key, e.target.value); } catch { /* session only */ }
    };
  });
})();
