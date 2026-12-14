"use strict";

const $ = (sel) => document.querySelector(sel);
const META = ["title", "incipit", "composer", "piece_type", "season", "language", "source", "ref", "notes"];
const FILTERS = ["piece_type", "season", "language", "source"];
const PAGE_SIZE = 60;

let info = null;
let setlists = [];
let current = null;      // document affiché dans la fiche
let page = 1;
let editing = null;      // dossier de messe en cours d'édition
let dirty = false;
let offset = 0;

// ---------------------------------------------------------------- utilitaires

async function api(path, options = {}) {
  const res = await fetch(path, {
    ...options,
    headers: { "X-Requested-With": "partitions", ...(options.body ? { "Content-Type": "application/json" } : {}) },
    credentials: "same-origin",
  });
  if (!res.ok) {
    let msg = `Erreur ${res.status}`;
    try {
      const data = await res.json();
      if (typeof data.detail === "string") msg = data.detail;
      else if (Array.isArray(data.detail) && data.detail[0]?.msg) msg = data.detail[0].msg.replace(/^Value error, /, "");
    } catch { /* corps non JSON */ }
    throw new Error(msg);
  }
  return res.json();
}

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}

function setStatus(node, text, kind = "") {
  node.textContent = text;
  node.className = `status-line ${kind}`;
}

function debounce(fn, ms) {
  let t;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}

function fillOptions(select, values, keepFirst = true) {
  const first = keepFirst ? select.firstElementChild : null;
  select.replaceChildren(...(first ? [first] : []));
  for (const v of values) {
    const o = el("option", null, v);
    o.value = v;
    select.append(o);
  }
}

function union(a, b) {
  const seen = new Set(a);
  return a.concat((b || []).filter((x) => !seen.has(x)));
}

function pagesLabel(from, to) {
  if (!from) return "";
  return !to || to === from ? `p. ${from}` : `p. ${from}–${to}`;
}

// ---------------------------------------------------------------- initialisation

async function loadInfo() {
  info = await api("/api/info");
  $("#auth-warning").hidden = info.auth;
  $("#sl-export").hidden = !info.export_enabled;
  for (const key of FILTERS) {
    const values = union(info.vocab[key], info.facets[key]);
    fillOptions($(`#f-${key}`), values);
    fillOptions($(`#dl-${key}`), values, false);
  }
  fillOptions($("#dl-composer"), info.facets.composer, false);
}

async function refreshFacets() {
  const data = await api("/api/info");
  info.facets = data.facets;
  for (const key of FILTERS) fillOptions($(`#dl-${key}`), union(info.vocab[key], info.facets[key]), false);
  fillOptions($("#dl-composer"), info.facets.composer, false);
}

// ---------------------------------------------------------------- état de l'indexation

let lastCounts = "";
async function pollStatus() {
  let delay = 15000;
  try {
    const s = await api("/api/status");
    const pill = $("#index-pill");
    const c = s.counts;
    pill.className = "pill";
    if (s.phase !== "idle") {
      pill.classList.add("busy");
      pill.textContent = s.phase === "scan" ? "Analyse du dossier…" : `Indexation ${s.done}/${s.todo}`;
      pill.title = s.current;
      delay = 2000;
    } else {
      pill.textContent = `${c.ok} partitions` + (c.error ? ` · ${c.error} en erreur` : "") + (c.missing ? ` · ${c.missing} absentes` : "");
      pill.title = s.last_scan_at ? `Dernière analyse : ${new Date(s.last_scan_at).toLocaleString("fr-FR")}` + (s.ocr ? "" : " · OCR désactivé") : "";
    }
    if (s.last_error) { pill.classList.add("err"); pill.title = s.last_error; }
    const key = JSON.stringify(c);
    if (lastCounts && key !== lastCounts && s.phase === "idle" && !$("#view-library").hidden) search();
    lastCounts = key;
  } catch { delay = 30000; }
  setTimeout(pollStatus, delay);
}

$("#rescan").addEventListener("click", async () => {
  await api("/api/rescan", { method: "POST" });
  setTimeout(pollStatus, 500);
});

// ---------------------------------------------------------------- recherche

function searchParams() {
  const p = new URLSearchParams();
  const q = $("#q").value.trim();
  if (q) p.set("q", q);
  for (const key of FILTERS) {
    const v = $(`#f-${key}`).value;
    if (v) p.set(key, v);
  }
  if ($("#f-untagged").checked) p.set("untagged", "true");
  if ($("#f-missing").checked) p.set("missing", "true");
  return p;
}

let searchSeq = 0;
async function search(append = false) {
  const seq = ++searchSeq;
  offset = append ? offset + PAGE_SIZE : 0;
  const p = searchParams();
  p.set("limit", PAGE_SIZE);
  p.set("offset", offset);
  let data;
  try {
    data = await api(`/api/docs?${p}`);
  } catch (e) {
    $("#result-meta").textContent = e.message;
    return;
  }
  if (seq !== searchSeq) return;
  const grid = $("#results");
  if (!append) grid.replaceChildren();
  for (const doc of data.items) grid.append(tile(doc));
  $("#result-meta").textContent = data.total === 0 ? "Aucun résultat." : `${data.total} résultat${data.total > 1 ? "s" : ""}`;
  $("#more").hidden = offset + data.items.length >= data.total;
}

function tile(doc) {
  const node = el("button", "tile");
  node.type = "button";
  const thumb = el("div", "thumb");
  if (doc.status === "ok") {
    const img = el("img");
    img.loading = "lazy";
    img.alt = "";
    img.src = `/api/docs/${doc.id}/thumb?v=${encodeURIComponent(doc.indexed_at || "")}`;
    thumb.append(img);
  } else {
    thumb.append(el("span", "ph", doc.status === "pending" ? "Indexation…" : doc.status === "missing" ? "Fichier absent" : "Illisible"));
  }
  const body = el("div", "body");
  body.append(el("div", "t", doc.display_title));
  if (doc.incipit && doc.incipit !== doc.display_title) body.append(el("div", "sub", doc.incipit));
  const badges = el("div", "badges");
  if (doc.piece_type) badges.append(el("span", "badge type", doc.piece_type));
  if (doc.season) badges.append(el("span", "badge season", doc.season));
  if (doc.ref) badges.append(el("span", "badge", doc.ref));
  if (doc.pages > 1) badges.append(el("span", "badge", `${doc.pages} p.`));
  if (doc.status === "error") badges.append(el("span", "badge err", "erreur"));
  if (badges.childElementCount) body.append(badges);
  if (doc.hit_pages?.length) {
    body.append(el("div", "hits", `Trouvé p. ${doc.hit_pages.slice(0, 8).join(", ")}${doc.hit_pages.length > 8 ? "…" : ""}`));
  }
  body.append(el("div", "sub", doc.folder ? `${doc.folder}/` : doc.filename));
  node.append(thumb, body);
  node.addEventListener("click", () => openDoc(doc.id, doc.hit_pages?.[0] || 1));
  return node;
}

const searchSoon = debounce(() => search(), 250);
$("#q").addEventListener("input", searchSoon);
$("#search-form").addEventListener("submit", (e) => { e.preventDefault(); search(); });
for (const id of [...FILTERS.map((k) => `#f-${k}`), "#f-untagged", "#f-missing"]) $(id).addEventListener("change", () => search());
$("#more").addEventListener("click", () => search(true));

// ---------------------------------------------------------------- fiche document

async function openDoc(id, startPage = 1) {
  try {
    current = await api(`/api/docs/${id}`);
  } catch (e) { alertLine(e.message); return; }
  $("#doc-title").textContent = current.display_title;
  const form = $("#meta-form");
  for (const key of META) form.elements[key].value = current[key] || "";
  form.elements.title.placeholder = current.display_title;
  setStatus($("#meta-status"), "");
  setStatus($("#add-status"), "");
  $("#add-label").value = current.piece_type || "";
  $("#add-from").value = "";
  $("#add-to").value = "";
  $("#add-from").max = $("#add-to").max = current.pages || 1;
  fillSetlistSelect();
  $("#pg-count").textContent = current.pages || 1;
  $("#pg-num").max = current.pages || 1;
  $("#dl-file").href = `/api/docs/${id}/file?download=true`;

  const infoList = $("#file-info");
  infoList.replaceChildren();
  const rows = [
    ["Fichier", current.path],
    ["Pages", `${current.pages}` + (current.ocr_pages ? ` (dont ${current.ocr_pages} par OCR)` : "")],
    ["Indexé", current.indexed_at ? new Date(current.indexed_at).toLocaleString("fr-FR") : "—"],
  ];
  if (current.status !== "ok") rows.push(["État", current.status === "missing" ? "fichier absent" : current.error || current.status]);
  for (const [k, v] of rows) infoList.append(el("dt", null, k), el("dd", null, v));

  const dlg = $("#doc-dialog");
  if (!dlg.open) dlg.showModal();
  showPage(startPage);
}

function showPage(n) {
  if (!current) return;
  const count = current.pages || 1;
  page = Math.min(Math.max(1, n | 0), count);
  $("#pg-num").value = page;
  $("#pg-prev").disabled = page <= 1;
  $("#pg-next").disabled = page >= count;
  const w = $("#pg-zoom").value;
  $(".page-frame").classList.toggle("wide", w !== "900");
  const img = $("#pg-img");
  if (current.status === "ok" || current.status === "pending") {
    img.hidden = false;
    img.src = `/api/docs/${current.id}/pages/${page}.png?w=${w}&v=${encodeURIComponent(current.indexed_at || "")}`;
  } else {
    img.hidden = true;
  }
  $("#open-pdf").href = `/api/docs/${current.id}/file#page=${page}`;
  $("#dl-page").href = `/api/docs/${current.id}/extract.pdf?from=${page}&to=${page}`;
  $("#dl-page").hidden = count <= 1;
  $("#pg-text").textContent = "";
  $("#pg-ocr").textContent = "";
  if ($(".page-text").open) loadPageText();
}

async function loadPageText() {
  try {
    const t = await api(`/api/docs/${current.id}/pages/${page}/text`);
    $("#pg-text").textContent = t.text || "(aucun texte)";
    $("#pg-ocr").textContent = t.ocr ? "· OCR" : "";
  } catch { $("#pg-text").textContent = "(indisponible)"; }
}

$(".page-text").addEventListener("toggle", (e) => { if (e.target.open) loadPageText(); });
$("#pg-prev").addEventListener("click", () => showPage(page - 1));
$("#pg-next").addEventListener("click", () => showPage(page + 1));
$("#pg-num").addEventListener("change", (e) => showPage(e.target.valueAsNumber));
$("#pg-zoom").addEventListener("change", () => showPage(page));
$("#doc-close").addEventListener("click", () => $("#doc-dialog").close());
$("#doc-dialog").addEventListener("keydown", (e) => {
  if (e.target.matches("input, textarea, select")) return;
  if (e.key === "ArrowLeft") showPage(page - 1);
  if (e.key === "ArrowRight") showPage(page + 1);
});
$("#doc-dialog").addEventListener("close", () => { current = null; });

$("#meta-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = {};
  for (const key of META) body[key] = e.target.elements[key].value;
  try {
    current = { ...current, ...(await api(`/api/docs/${current.id}`, { method: "PATCH", body: JSON.stringify(body) })) };
    $("#doc-title").textContent = current.display_title;
    setStatus($("#meta-status"), "Enregistré", "ok");
    if (!$("#add-label").value) $("#add-label").value = current.piece_type || "";
    refreshFacets();
    search();
  } catch (err) { setStatus($("#meta-status"), err.message, "err"); }
});

function fillSetlistSelect() {
  const select = $("#add-setlist");
  select.replaceChildren();
  for (const s of setlists) {
    const o = el("option", null, s.date ? `${s.date} · ${s.title}` : s.title);
    o.value = s.id;
    select.append(o);
  }
  const o = el("option", null, "＋ Nouveau dossier…");
  o.value = "new";
  select.append(o);
  if (editing) select.value = editing.id;
}

$("#add-current").addEventListener("click", () => {
  $("#add-from").value = page;
  $("#add-to").value = page;
});

$("#add-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  let target = $("#add-setlist").value;
  try {
    if (target === "new") {
      const title = prompt("Titre du nouveau dossier de messe :");
      if (!title) return;
      const created = await api("/api/setlists", { method: "POST", body: JSON.stringify({ title }) });
      target = created.id;
      await loadSetlists();
    }
    const from = $("#add-from").valueAsNumber || null;
    const to = $("#add-to").valueAsNumber || from;
    if (from && to && to < from) throw new Error("Page de fin avant la page de début");
    const body = { doc_id: current.id, page_from: from, page_to: from ? to : null, label: $("#add-label").value.trim() };
    const sl = await api(`/api/setlists/${target}/items`, { method: "POST", body: JSON.stringify(body) });
    if (editing && editing.id === sl.id && !dirty) renderEditor(sl);
    await loadSetlists();
    $("#add-setlist").value = sl.id;
    setStatus($("#add-status"), `Ajouté (n° ${sl.items.length})`, "ok");
  } catch (err) { setStatus($("#add-status"), err.message, "err"); }
});

function alertLine(text) { $("#result-meta").textContent = text; }

// ---------------------------------------------------------------- dossiers de messe

async function loadSetlists() {
  setlists = await api("/api/setlists");
  const list = $("#setlist-list");
  list.replaceChildren();
  for (const s of setlists) {
    const li = el("li");
    const b = el("button");
    b.type = "button";
    if (editing && editing.id === s.id) b.classList.add("active");
    b.append(el("span", null, s.title), el("span", "d", `${s.date || "sans date"} · ${s.count} pièce${s.count > 1 ? "s" : ""}`));
    b.addEventListener("click", () => { location.hash = `#/messes/${s.id}`; });
    li.append(b);
    list.append(li);
  }
  if (!setlists.length) list.append(el("li", "hint", "Aucun dossier pour l'instant."));
}

async function openSetlist(id) {
  if (dirty && editing && editing.id !== id && !confirm("Modifications non enregistrées. Continuer ?")) return;
  try {
    renderEditor(await api(`/api/setlists/${id}`));
  } catch (e) {
    $("#setlist-editor").hidden = true;
    editing = null;
  }
  loadSetlists();
}

function renderEditor(sl) {
  editing = structuredClone(sl);
  dirty = false;
  $("#setlist-editor").hidden = false;
  $("#sl-title").value = sl.title;
  $("#sl-date").value = sl.date || "";
  $("#sl-notes").value = sl.notes || "";
  $("#sl-pdf").href = `/api/setlists/${sl.id}/pdf`;
  setStatus($("#sl-status"), "");
  renderItems();
}

function markDirty() {
  dirty = true;
  setStatus($("#sl-status"), "Modifications non enregistrées");
}

function renderItems() {
  const list = $("#sl-items");
  list.replaceChildren();
  const items = editing.items;
  $("#sl-empty").hidden = items.length > 0;
  items.forEach((item, idx) => {
    const li = el("li", `item${item.status === "missing" ? " missing" : ""}`);
    li.append(el("span", "n", String(idx + 1).padStart(2, "0")));

    const img = el("img");
    img.alt = "";
    img.loading = "lazy";
    img.src = `/api/docs/${item.doc_id}/thumb`;
    li.append(img);

    const label = el("input", "lbl");
    label.value = item.label;
    label.placeholder = item.piece_type || "Libellé";
    label.maxLength = 200;
    label.setAttribute("list", "dl-piece_type");
    label.setAttribute("aria-label", "Libellé");
    label.addEventListener("input", () => { item.label = label.value; markDirty(); });
    li.append(label);

    const ti = el("div", "ti");
    const open = el("button", null, item.display_title);
    open.type = "button";
    open.addEventListener("click", () => openDoc(item.doc_id, item.page_from || 1));
    ti.append(open, el("div", "sub", item.status === "missing" ? "Fichier absent : ignoré à l'export" : item.path));
    li.append(ti);

    const pr = el("span", "pr");
    const from = el("input");
    const to = el("input");
    for (const [inp, key] of [[from, "page_from"], [to, "page_to"]]) {
      inp.type = "number";
      inp.min = 1;
      inp.max = item.pages || 1;
      inp.placeholder = key === "page_from" ? "1" : String(item.pages || 1);
      inp.value = item[key] || "";
      inp.setAttribute("aria-label", key === "page_from" ? "Première page" : "Dernière page");
      inp.addEventListener("input", () => { item[key] = inp.valueAsNumber || null; markDirty(); });
    }
    pr.append("p.", from, "–", to);
    li.append(pr);

    const mv = el("span", "mv");
    const up = el("button", "btn small ghost", "↑");
    const down = el("button", "btn small ghost", "↓");
    const del = el("button", "btn small ghost danger", "✕");
    up.title = "Monter"; down.title = "Descendre"; del.title = "Retirer";
    for (const b of [up, down, del]) b.type = "button";
    up.disabled = idx === 0;
    down.disabled = idx === items.length - 1;
    up.addEventListener("click", () => move(idx, -1));
    down.addEventListener("click", () => move(idx, 1));
    del.addEventListener("click", () => { items.splice(idx, 1); markDirty(); renderItems(); });
    mv.append(up, down, del);
    li.append(mv);
    list.append(li);
  });
}

function move(idx, delta) {
  const items = editing.items;
  const [x] = items.splice(idx, 1);
  items.splice(idx + delta, 0, x);
  markDirty();
  renderItems();
}

async function saveSetlist() {
  const body = {
    title: $("#sl-title").value.trim(),
    date: $("#sl-date").value,
    notes: $("#sl-notes").value,
    items: editing.items.map((i) => ({
      doc_id: i.doc_id, label: i.label || "",
      page_from: i.page_from || null, page_to: i.page_from ? (i.page_to || i.page_from) : null,
    })),
  };
  const sl = await api(`/api/setlists/${editing.id}`, { method: "PUT", body: JSON.stringify(body) });
  renderEditor(sl);
  await loadSetlists();
  return sl;
}

for (const id of ["#sl-title", "#sl-date", "#sl-notes"]) $(id).addEventListener("input", markDirty);

$("#sl-save").addEventListener("click", async () => {
  try { await saveSetlist(); setStatus($("#sl-status"), "Enregistré", "ok"); }
  catch (e) { setStatus($("#sl-status"), e.message, "err"); }
});

$("#sl-sort").addEventListener("click", async () => {
  try {
    if (dirty) await saveSetlist();
    renderEditor(await api(`/api/setlists/${editing.id}/sort`, { method: "POST" }));
    setStatus($("#sl-status"), "Classé dans l'ordre liturgique", "ok");
  } catch (e) { setStatus($("#sl-status"), e.message, "err"); }
});

$("#sl-pdf").addEventListener("click", async (e) => {
  if (!dirty) return;
  e.preventDefault();
  try { await saveSetlist(); location.href = `/api/setlists/${editing.id}/pdf`; }
  catch (err) { setStatus($("#sl-status"), err.message, "err"); }
});

$("#sl-export").addEventListener("click", async () => {
  try {
    if (dirty) await saveSetlist();
    setStatus($("#sl-status"), "Copie en cours…");
    const r = await api(`/api/setlists/${editing.id}/export`, { method: "POST" });
    setStatus($("#sl-status"), `${r.files.length} fichier(s) copiés dans « ${r.folder} »`, "ok");
  } catch (e) { setStatus($("#sl-status"), e.message, "err"); }
});

$("#sl-delete").addEventListener("click", async () => {
  if (!confirm(`Supprimer le dossier « ${editing.title} » ? (Les partitions ne sont pas touchées.)`)) return;
  try {
    await api(`/api/setlists/${editing.id}`, { method: "DELETE" });
    editing = null;
    dirty = false;
    location.hash = "#/messes";
  } catch (e) { setStatus($("#sl-status"), e.message, "err"); }
});

$("#new-setlist").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const sl = await api("/api/setlists", {
      method: "POST",
      body: JSON.stringify({ title: $("#new-title").value.trim(), date: $("#new-date").value }),
    });
    $("#new-title").value = "";
    $("#new-date").value = "";
    location.hash = `#/messes/${sl.id}`;
  } catch (err) { alert(err.message); }
});

window.addEventListener("beforeunload", (e) => { if (dirty) e.preventDefault(); });

// ---------------------------------------------------------------- navigation

async function route() {
  const m = location.hash.match(/^#\/messes(?:\/(\d+))?/);
  const tab = m ? "setlists" : "library";
  $("#view-library").hidden = tab !== "library";
  $("#view-setlists").hidden = tab !== "setlists";
  for (const a of document.querySelectorAll(".tabs a")) a.classList.toggle("active", a.dataset.tab === tab);
  if (tab === "setlists") {
    if (m[1]) await openSetlist(Number(m[1]));
    else { $("#setlist-editor").hidden = true; editing = null; await loadSetlists(); }
  }
}

window.addEventListener("hashchange", route);

(async function init() {
  try {
    await loadInfo();
  } catch (e) {
    alertLine(e.message);
    return;
  }
  await loadSetlists();
  await route();
  search();
  pollStatus();
})();
