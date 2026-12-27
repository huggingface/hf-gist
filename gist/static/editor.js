"use strict";

(() => {
  const $ = selector => document.querySelector(selector);
  const form = $("#editor");
  const title = $("#title");
  const markdown = $("#markdown");
  const preview = $("#preview");
  const upload = $("#files");
  const list = $("#attachments");
  const error = $("#error");
  const publish = $("#publish");
  const write = $('[data-panel="write"]');
  // Put new attachments at the end until the author positions the cursor.
  markdown.setSelectionRange(markdown.value.length, markdown.value.length);
  title.onkeydown = event => {
    if (event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      write.click();
      markdown.focus();
    }
  };
  const original = new Map();
  const files = new Map();
  let saved = false;
  let previewVersion = 0;

  for (const node of list.children) {
    const attachment = { ...node.dataset, size: Number(node.dataset.size) };
    files.set(attachment.name, attachment);
    original.set(attachment.name, attachment);
  }
  window.addEventListener("signed-out", () => saved = true);
  window.addEventListener("beforeunload", event => {
    if (saved) return;
    if (title.defaultValue !== title.value || markdown.defaultValue !== markdown.value ||
        files.size !== original.size || [...files.values()].some(item => item.blob)) {
      event.preventDefault();
      event.returnValue = true;
    }
  });

  function insert(text) {
    write.click();
    const position = markdown.selectionStart;
    const prefix = markdown.value.slice(0, position);
    const suffix = markdown.value.slice(markdown.selectionEnd);
    const before = prefix && !prefix.endsWith("\n") ? "\n\n" : "";
    const after = suffix.startsWith("\n") ? "" : "\n";
    markdown.focus();
    markdown.setRangeText(before + text + after, position, markdown.selectionEnd, "end");
  }
  $("#metrics").onclick = () => insert(`:::metrics
Accuracy | 92.6% | +1.2 pp
Train time | 38 min | −12 min
:::`);
  $("#chart").onclick = () => insert([
    "```chart",
    JSON.stringify({
      type: "bar",
      title: "Validation accuracy (%)",
      labels: ["Batch 32", "Batch 64"],
      series: [{ name: "Accuracy", values: [91.4, 92.6] }],
    }, null, 2),
    "```",
  ].join("\n"));

  function reference(item) {
    return `${item.mime.startsWith("image/") ? "!" : ""}[${item.name}](${item.name})`;
  }
  function renderFiles() {
    list.replaceChildren();
    for (const item of files.values()) {
      const row = $("#attachment").content.cloneNode(true);
      row.querySelector(".filename").textContent = item.name;
      row.querySelector(".size").textContent = `${Math.ceil(item.size / 1024)} KiB`;
      row.querySelector(".insert").onclick = () => insert(reference(item));
      const remove = row.querySelector(".remove");
      remove.setAttribute("aria-label", `Remove ${item.name}`);
      remove.onclick = () => {
        if (item.blob) URL.revokeObjectURL(item.url);
        files.delete(item.name);
        // Undo the auto-inserted reference only if it is still intact.
        if (item.blob) markdown.value = markdown.value.replace(reference(item), "");
        renderFiles();
        if (!preview.hidden) showPreview();
      };
      list.append(row);
    }
  }

  function addFiles(incoming) {
    if (publish.disabled) return;
    const links = [];
    const problems = [];
    let total = [...files.values()].reduce((sum, item) => sum + item.size, 0);
    for (const blob of incoming) {
      const ext = blob.name.match(/\.(png|jpe?g|webp|gif|csv|json|txt|md)$/i)?.[0];
      if (!ext) {
        problems.push("Use PNG, JPEG, WebP, GIF, CSV, JSON, TXT or MD files.");
        continue;
      }
      if (files.size >= 20 || blob.size > 8 * 1024 ** 2 || total + blob.size > 16 * 1024 ** 2) {
        problems.push("Limit: 20 files, 8 MiB per file, 16 MiB total.");
        continue;
      }
      const base = blob.name.slice(0, -ext.length).replace(/[^a-z0-9_.-]+/gi, "_")
        .replace(/^[.-]+/, "").slice(0, 119) || "file";
      let name = base + ext;
      let index = 1;
      while (files.has(name)) name = `${base}-${++index}${ext}`;
      const mime = /^\.(png|jpe?g|webp|gif)$/i.test(ext) ? "image/" + ext.slice(1) : "text/plain";
      // Do not expose arbitrary user-supplied HTML MIME types to our origin.
      const safeBlob = blob.slice(0, blob.size, mime);
      const item = { name, blob, size: blob.size, mime, url: URL.createObjectURL(safeBlob) };
      files.set(name, item);
      total += blob.size;
      links.push(reference(item));
    }
    if (links.length) {
      renderFiles();
      insert(links.join("\n\n"));
    }
    error.textContent = [...new Set(problems)].join(" ");
  }
  renderFiles();
  $("#attach").onclick = () => upload.click();
  upload.onchange = () => {
    addFiles(upload.files);
    upload.value = "";
  };
  document.addEventListener("paste", event => {
    if (event.clipboardData?.files.length) {
      event.preventDefault();
      addFiles(event.clipboardData.files);
    }
  });
  document.addEventListener("dragover", event => {
    if (event.dataTransfer.types.includes("Files")) {
      event.preventDefault();
      form.classList.add("dragging");
    }
  });
  document.addEventListener("dragleave", event => {
    if (!event.relatedTarget) form.classList.remove("dragging");
  });
  document.addEventListener("drop", event => {
    form.classList.remove("dragging");
    if (event.dataTransfer.files.length) {
      event.preventDefault();
      addFiles(event.dataTransfer.files);
    }
  });

  async function showPreview() {
    const version = ++previewVersion;
    preview.textContent = "Rendering…";
    try {
      const { html } = await gist.mutate("/api/preview", "POST", {
        markdown: markdown.value, attachments: [...files.keys()],
      });
      if (version !== previewVersion) return;
      // Keep the server-rendered HTML inert until local URLs are resolved.
      const template = document.createElement("template");
      template.innerHTML = html;
      for (const element of template.content.querySelectorAll("img[src],a[href]")) {
        const attribute = element.matches("img") ? "src" : "href";
        const item = files.get(element.getAttribute(attribute));
        if (!item) continue;
        element.setAttribute(attribute, item.url);
        if (item.blob && attribute === "href") element.download = item.name;
      }
      preview.replaceChildren(template.content);
      if (!preview.childNodes.length) preview.textContent = "Nothing to preview yet.";
      gist.prepareImages(preview);
    } catch (e) {
      if (version === previewVersion) preview.textContent = e.message;
    }
  }
  $('[data-panel="preview"]').addEventListener("click", showPreview);
  write.addEventListener("click", () => previewVersion++);

  function encode(item) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve({ name: item.name, data: reader.result.split(",")[1] });
      reader.onerror = () => reject(new Error(`Could not read ${item.name}.`));
      reader.readAsDataURL(item.blob);
    });
  }
  form.onsubmit = async event => {
    event.preventDefault();
    if (publish.disabled) return;
    error.textContent = "";
    const { id, revision } = form.dataset;
    const label = [...publish.childNodes];
    form.inert = true;
    publish.disabled = true;
    publish.textContent = "Saving…";
    try {
      const payload = {
        title: title.value,
        markdown: markdown.value,
        attachments: await Promise.all([...files.values()].filter(file => file.blob).map(encode)),
      };
      if (id) {
        payload.ifRevision = Number(revision);
        payload.remove = [...original.keys()].filter(name => !files.has(name));
      }
      const doc = await gist.mutate(id ? `/api/gists/${id}` : "/api/gists", id ? "PATCH" : "POST", payload);
      saved = true;
      location.replace(`/g/${doc.id}`);
    } catch (e) {
      error.textContent = e.message;
      if (e.status === 409 || e.status === 401) {
        const link = document.createElement("a");
        link.target = "_blank";
        link.rel = "noopener";
        link.href = e.status === 401 ? "/login" : `/g/${id}`;
        link.textContent = e.status === 401 ? "Sign in" : "Review latest";
        error.textContent = e.status === 401 ? "Session expired. " : "This gist changed. Your draft is still here. ";
        error.append(link, " in a new tab.");
      }
      form.inert = false;
      publish.disabled = false;
      publish.replaceChildren(...label);
      error.scrollIntoView({ block: "nearest" });
    }
  };
})();
