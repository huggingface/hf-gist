"use strict";

const gist = (() => {
  const $ = selector => document.querySelector(selector);
  const all = selector => document.querySelectorAll(selector);
  const notice = $("#notice");
  let timer;
  function notify(text) {
    // Modal dialogs make the rest of the document inert.
    ($("dialog[open]") || document.body).append(notice);
    notice.textContent = text;
    clearTimeout(timer);
    timer = setTimeout(() => notice.textContent = "", 2800);
  }

  async function mutate(url, method, body) {
    const response = await fetch(url, {
      method,
      headers: { "X-HF-Gist": "1", "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await response.json().catch(() => null);
    if (!response.ok || !data) {
      const error = new Error(data?.detail || `Request failed (${response.status}). Please try again.`);
      error.status = response.status;
      throw error;
    }
    return data;
  }

  if (window.self !== window.top) {
    for (const login of all('a[href="/login"]')) {
      login.target = "_blank";
      login.rel = "noopener";
    }
  }
  for (const time of all("time[datetime]")) {
    const date = new Date(time.dateTime);
    time.textContent = date.toLocaleDateString("en", { dateStyle: "medium" });
    time.title = date.toLocaleString();
  }
  for (const button of all("[data-modal]")) {
    button.onclick = () => document.getElementById(button.dataset.modal).showModal();
  }
  for (const button of all("[data-close]")) {
    button.onclick = () => button.closest("dialog").close();
  }
  for (const dialog of all(".sheet")) {
    dialog.onclick = event => {
      if (event.target !== dialog) return;
      const { left, top, right, bottom } = dialog.getBoundingClientRect();
      if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) dialog.close();
    };
  }
  for (const button of all("[data-copy]")) {
    button.onclick = async () => {
      const text = button.dataset.copy;
      try {
        await navigator.clipboard.writeText(text);
        notify("Copied to clipboard");
      } catch {
        const dialog = $("#copy-manually");
        const input = dialog.querySelector("input");
        input.value = text;
        dialog.showModal();
        input.focus();
        input.select();
      }
    };
  }

  const account = $(".account");
  if (account) {
    document.addEventListener("click", event => {
      if (!account.contains(event.target)) account.open = false;
    });
    document.addEventListener("keydown", event => {
      if (event.key === "Escape") account.open = false;
    });
    $("#logout").onclick = async () => {
      if ($("#editor") && !confirm("Sign out and discard any unsaved changes?")) return;
      try {
        await mutate("/logout", "POST");
        window.dispatchEvent(new Event("signed-out"));
        location.assign("/");
      } catch (error) {
        notify(error.message);
      }
    };
  }

  const filter = $("#filter");
  if (filter) {
    filter.oninput = () => {
      const query = filter.value.trim().toLowerCase();
      for (const title of all(".gist-title")) {
        title.closest("li").hidden = !title.textContent.toLowerCase().includes(query);
      }
      $("#no-results").hidden = Boolean($(".gist-list li:not([hidden])"));
    };
  }

  const deletion = $("#delete");
  for (const button of all("[data-delete]")) {
    button.onclick = () => {
      $("#delete-name").textContent = button.closest("li").querySelector(".gist-title").textContent;
      const error = deletion.querySelector(".error");
      error.textContent = "";
      deletion.showModal();
      const submit = $("#confirm-delete");
      submit.onclick = async () => {
        submit.disabled = true;
        try {
          await mutate(`/api/gists/${button.dataset.delete}`, "DELETE", {
            ifRevision: Number(button.dataset.revision),
          });
          location.reload();
        } catch (e) {
          error.textContent = e.status === 409 ? "This gist changed. Reload to review the latest revision." : e.message;
        } finally {
          submit.disabled = false;
        }
      };
    };
  }

  for (const button of all("[data-panel]")) {
    button.onclick = () => {
      for (const tab of button.parentElement.querySelectorAll("[data-panel]")) {
        tab.setAttribute("aria-pressed", tab === button);
        document.getElementById(tab.dataset.panel).hidden = tab !== button;
      }
    };
  }

  // The image stays inside a native scrolling surface, including while zoomed.
  const viewer = $("#viewer");
  const scroll = $("#viewer-scroll");
  const image = scroll.querySelector("img");
  let step = 0;
  function zoom(next) {
    const x = (scroll.scrollLeft + scroll.clientWidth / 2) / scroll.scrollWidth;
    const y = (scroll.scrollTop + scroll.clientHeight / 2) / scroll.scrollHeight;
    step = Math.max(0, Math.min(5, next));
    const fit = Math.min(scroll.clientWidth / image.naturalWidth, scroll.clientHeight / image.naturalHeight);
    image.width = Math.floor(image.naturalWidth * fit * 1.55 ** step);
    scroll.scrollLeft = scroll.scrollWidth * x - scroll.clientWidth / 2;
    scroll.scrollTop = scroll.scrollHeight * y - scroll.clientHeight / 2;
    viewer.querySelector('[data-scale="-1"]').disabled = step === 0;
    viewer.querySelector('[data-scale="1"]').disabled = step === 5;
  }
  for (const button of all("[data-scale]")) {
    const delta = Number(button.dataset.scale);
    button.onclick = () => zoom(delta ? step + delta : 0);
  }
  image.onload = () => zoom(0);
  image.onclick = () => zoom(step ? 0 : 2);
  scroll.onclick = event => { if (event.target === scroll) viewer.close(); };
  viewer.onclose = () => image.removeAttribute("src");
  window.addEventListener("resize", () => { if (viewer.open && image.naturalWidth) zoom(0); });

  function prepareImages(root) {
    for (const source of root.querySelectorAll(".prose img")) {
      if (source.closest("a,button")) continue;
      source.tabIndex = 0;
      source.setAttribute("role", "button");
      source.setAttribute("aria-label", `Enlarge image: ${source.alt || "attachment"}`);
      source.onclick = () => {
        image.alt = source.alt;
        $("#viewer-caption").textContent = source.alt;
        viewer.showModal();
        image.src = source.currentSrc || source.src;
      };
      source.onkeydown = event => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          source.click();
        }
      };
    }
  }
  prepareImages(document);
  return { mutate, prepareImages };
})();
