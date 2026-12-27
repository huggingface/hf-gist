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
        .catch(() => null);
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
    } else {
      description.textContent = "Preview unavailable.";
    }
    place();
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
  document.addEventListener("scroll", place, true);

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
