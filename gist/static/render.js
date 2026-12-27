// Event delegation also covers HTML replaced by the live preview.
(() => {
  const cache = new Map();
  let active, showTimer, hideTimer;
  const trigger = ".prose .hub-link, .prose .hub-info";

  function element(tag, text) {
    const el = document.createElement(tag);
    if (text) el.textContent = text;
    return el;
  }

  function metadata(link) {
    const query = new URLSearchParams({kind: link.dataset.hubKind, id: link.dataset.hubId});
    const url = `/api/hub?${query}`;
    if (!cache.has(url)) {
      if (cache.size >= 32) cache.delete(cache.keys().next().value);
      const request = fetch(url, {credentials: "omit"})
        .then(response => response.ok ? response.json() : null)
        .catch(() => null)
        .then(data => {
          if (!data) cache.delete(url);
          return data;
        });
      cache.set(url, request);
    }
    return cache.get(url);
  }

  function hide() {
    clearTimeout(showTimer);
    clearTimeout(hideTimer);
    if (!active) return;
    active.button.setAttribute("aria-expanded", "false");
    active.card.remove();
    active = null;
  }

  function place() {
    if (!active) return;
    const {anchor, card} = active;
    const rect = anchor.getBoundingClientRect();
    const w = document.documentElement.clientWidth;
    const h = window.innerHeight;
    if (!anchor.isConnected || rect.bottom < 0 || rect.top > h) return hide();
    const x = rect.left + (rect.width - card.offsetWidth) / 2;
    const y = rect.bottom + 6 + card.offsetHeight > h - 12 ?
      rect.top - 6 - card.offsetHeight : rect.bottom + 6;
    card.style.left = `${Math.max(12, Math.min(x, w - card.offsetWidth - 12))}px`;
    card.style.top = `${Math.max(12, y)}px`;
  }

  function dismiss() {
    const button = active?.button;
    hide();
    button?.focus({preventScroll: true});
  }

  async function show(anchor, pinned) {
    hide();
    const link = anchor.matches("a") ? anchor : anchor.previousElementSibling;
    const button = link?.nextElementSibling;
    if (!link?.matches(".hub-link") || !button?.matches(".hub-info")) return;
    const card = element("aside");
    active = {anchor, button, card, pinned};
    card.className = "hub-card";
    card.setAttribute("role", "dialog");
    card.setAttribute("aria-label", "Hugging Face preview");
    const close = element("button", "×");
    close.type = "button";
    close.setAttribute("aria-label", "Close preview");
    close.addEventListener("click", dismiss);
    const title = element("strong", link.dataset.hubId);
    const description = element("p", "Loading details…");
    description.setAttribute("aria-live", "polite");
    const details = element("dl");
    const visit = element("a", "Open on Hugging Face ↗");
    visit.href = link.href;
    visit.target = "_blank";
    visit.rel = "ugc noopener noreferrer";
    card.append(close, element("span", `Hugging Face · ${link.dataset.hubKind}`),
                title, description, visit);
    button.setAttribute("aria-expanded", "true");
    document.body.append(card);
    place();
    if (pinned) close.focus({preventScroll: true});

    const data = await metadata(link);
    if (active?.card !== card) return;
    if (data) {
      title.textContent = data.title || link.dataset.hubId;
      description.textContent = data.description || "";
      for (const [name, value] of Object.entries(data.fields || {})) {
        const row = element("div");
        row.append(element("dt", name), element("dd", value));
        details.append(row);
      }
      if (details.childElementCount) visit.before(details);
      if (link.dataset.hubKind === "dataset") {
        const sample = element("button", "Preview rows");
        sample.className = "btn sample-rows";
        sample.type = "button";
        sample.addEventListener("click", () => previewRows(link, data.title));
        visit.before(sample);
      }
    } else {
      description.textContent = "Preview unavailable.";
    }
    place();
  }

  function previewRows(link, canonical) {
    const button = active.button;
    hide();
    const dialog = document.getElementById("rows");
    const source = dialog.querySelector(".row-source");
    const status = dialog.querySelector(".row-status");
    const grid = dialog.querySelector(".row-grid");
    const viewer = dialog.querySelector("a");
    const prev = dialog.querySelector('[data-page="prev"]');
    const next = dialog.querySelector('[data-page="next"]');
    const url = new URL(link.href);
    const dataset = canonical || link.dataset.hubId;
    const query = new URLSearchParams({dataset});
    // Dataset Viewer only samples main, never a pinned historical version.
    const path = url.pathname.split("/");
    if (path[4] === "viewer") {
      try {
        if (path[5]) query.set("config", decodeURIComponent(path[5]));
        if (path[6]) query.set("split", decodeURIComponent(path[6]));
      } catch { /* Fall back to the first available split. */ }
    }
    for (const field of ["config", "split"]) {
      if (url.searchParams.has(field)) query.set(field, url.searchParams.get(field));
    }
    source.textContent = dataset;
    viewer.href = link.href;
    const controller = new AbortController();
    dialog.onclose = () => {
      controller.abort();
      button.focus({preventScroll: true});
    };
    dialog.showModal();

    async function load(offset) {
      prev.disabled = next.disabled = true;
      grid.replaceChildren();
      status.textContent = "Loading public rows from main…";
      query.set("offset", offset);
      try {
        const response = await fetch(`/api/dataset?${query}`, {
          credentials: "omit", signal: controller.signal,
        });
        if (!response.ok) throw new Error("Viewer unavailable");
        const page = await response.json();
        if (controller.signal.aborted) return;
        source.textContent = `${dataset} · main · ${page.config} / ${page.split}`;
        viewer.href = `${page.url}?row=${offset}`;
        query.set("config", page.config);
        query.set("split", page.split);
        status.textContent = page.rows.length
          ? (page.total == null ? `${page.rows.length} rows` : `${page.total.toLocaleString()} total rows`) +
            (page.truncated ? " · Shortened preview" : "")
          : "No rows here.";
        const table = document.createElement("table");
        const head = table.createTHead().insertRow();
        head.append(element("th", "Row"));
        for (const col of page.columns) head.append(element("th", col));
        const body = table.createTBody();
        for (const [index, row] of page.rows.entries()) {
          const tr = body.insertRow();
          const number = element("th", `#${offset + index}`);
          number.scope = "row";
          tr.append(number);
          for (const col of page.columns) {
            const cell = tr.insertCell();
            cell.dataset.name = col;
            cell.textContent = row[col] ?? "—";
          }
        }
        grid.append(table);
        grid.scrollTo(0, 0);
        prev.disabled = offset === 0;
        next.disabled = page.nextOffset == null;
        prev.onclick = () => load(Math.max(0, offset - 3));
        next.onclick = () => load(page.nextOffset);
      } catch (error) {
        if (!controller.signal.aborted) status.textContent =
          "No public sample available. Try opening the dataset on Hugging Face.";
      }
    }
    const start = Number(url.searchParams.get("offset") || url.searchParams.get("row"));
    load(Number.isSafeInteger(start) && start >= 0 ? start : 0);
  }

  document.addEventListener("pointerover", event => {
    if (event.pointerType === "touch" || active?.pinned) return;
    const anchor = event.target.closest(trigger);
    if (!anchor && !active?.card.contains(event.target)) return;
    clearTimeout(hideTimer);
    if (!anchor || anchor === active?.anchor) return;
    clearTimeout(showTimer);
    showTimer = setTimeout(() => show(anchor, false), 240);
  });

  document.addEventListener("pointerout", event => {
    if (active?.pinned || event.pointerType === "touch") return;
    if (!event.target.closest(trigger) && !active?.card.contains(event.target)) return;
    clearTimeout(showTimer);
    clearTimeout(hideTimer);
    hideTimer = setTimeout(hide, 250);
  });

  document.addEventListener("pointerdown", event => {
    if (!active?.card.contains(event.target) && !event.target.closest(trigger)) hide();
  });
  document.addEventListener("focusin", event => {
    if (active?.pinned && event.target !== active.button && !active.card.contains(event.target)) hide();
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && active) active.pinned ? dismiss() : hide();
  });
  window.addEventListener("resize", place);
  document.addEventListener("scroll", place, {capture: true, passive: true});

  async function copy(button) {
    const code = button.closest(".code-block").querySelector("code");
    try {
      await navigator.clipboard.writeText(code.textContent);
      button.textContent = "Copied!";
    } catch {
      const selection = window.getSelection();
      selection.selectAllChildren(code);
      button.textContent = document.execCommand("copy") ? "Copied!" : "Selected";
    }
    setTimeout(() => { button.textContent = "Copy"; }, 1800);
  }

  document.addEventListener("click", event => {
    const copyButton = event.target.closest(".prose .copy-code");
    if (copyButton) return copy(copyButton);
    const anchor = event.target.closest(trigger);
    if (!anchor || (anchor.matches("a") && event.pointerType !== "touch")) return;
    event.preventDefault();
    if (active?.pinned && active.anchor === anchor) hide();
    else show(anchor, true);
  });
})();
