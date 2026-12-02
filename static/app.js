"use strict";
const $ = (s) => document.querySelector(s);

function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid != null) el.append(kid);
  return el;
}

async function api(method, url, body) {
  const res = await fetch(url, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) { alert(data.error || "Request failed"); throw new Error(data.error); }
  return data;
}

const state = { projects: [], pid: null, board: null, issue: null, pending: [] };
const fmt = (t) => new Date(t * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });

// ---------- projects ----------
async function loadProjects(selectId) {
  state.projects = await api("GET", "/api/projects");
  const saved = Number(localStorage.getItem("taskhole.project"));
  const want = selectId || state.pid || saved;
  state.pid = state.projects.some((p) => p.id === want) ? want : state.projects[0]?.id;
  const sel = $("#project-select");
  sel.replaceChildren(...state.projects.map((p) => h("option", { value: p.id }, p.name)));
  sel.value = state.pid;
  await loadBoard();
}

async function loadBoard() {
  if (!state.pid) { $("#board").replaceChildren(h("div", { class: "empty" }, "No projects. Create one.")); return; }
  localStorage.setItem("taskhole.project", state.pid);
  state.board = await api("GET", `/api/projects/${state.pid}/board`);
  renderBoard();
}

$("#project-select").onchange = (e) => { state.pid = Number(e.target.value); loadBoard(); };
$("#new-project").onclick = async () => {
  const name = prompt("Project name");
  if (name?.trim()) { const p = await api("POST", "/api/projects", { name }); await loadProjects(p.id); }
};
$("#rename-project").onclick = async () => {
  const cur = state.projects.find((p) => p.id === state.pid);
  const name = prompt("Rename project", cur?.name);
  if (name?.trim()) { await api("PATCH", `/api/projects/${state.pid}`, { name }); await loadProjects(); }
};
$("#delete-project").onclick = async () => {
  const cur = state.projects.find((p) => p.id === state.pid);
  if (cur && confirm(`Delete "${cur.name}" and all its issues and files?`)) {
    await api("DELETE", `/api/projects/${state.pid}`);
    state.pid = null;
    await loadProjects();
  }
};

// ---------- board ----------
let dragId = null;
const PRIO = { low: 0, medium: 1, high: 2 };
const sortOn = (k) => localStorage.getItem("taskhole.sort." + k) === "1" || (k === "prio" && localStorage.getItem("taskhole.sort.prio") === null && localStorage.getItem("taskhole.sortPrio") !== "0");
const diffDir = () => localStorage.getItem("taskhole.sort.dir") || "desc";
for (const [id, k] of [["#sort-prio", "prio"], ["#sort-diff", "diff"]]) {
  $(id).checked = sortOn(k);
  $(id).onchange = (e) => { localStorage.setItem("taskhole.sort." + k, e.target.checked ? "1" : "0"); renderBoard(); };
}
$("#sort-diff-dir").value = diffDir();
$("#sort-diff-dir").onchange = (e) => { localStorage.setItem("taskhole.sort.dir", e.target.value); renderBoard(); };

// Priority is the primary key, difficulty the tiebreak; unset difficulty always sorts last.
function compareIssues(a, b) {
  if (sortOn("prio") && a.priority !== b.priority) return PRIO[b.priority] - PRIO[a.priority];
  if (sortOn("diff") && a.difficulty !== b.difficulty) {
    if (a.difficulty == null) return 1;
    if (b.difficulty == null) return -1;
    return diffDir() === "desc" ? b.difficulty - a.difficulty : a.difficulty - b.difficulty;
  }
  return a.pos - b.pos;
}

// ---------- tag filter ----------
const filter = new Set(JSON.parse(localStorage.getItem("taskhole.filter") || "[]"));
const saveFilter = () => localStorage.setItem("taskhole.filter", JSON.stringify([...filter]));
const passes = (i) => [...filter].every((n) => i.tags.some((t) => t.name === n));

function renderFilterBar() {
  const used = new Map();
  state.board.issues.forEach((i) => i.tags.forEach((t) => used.set(t.name, t)));
  for (const n of [...filter]) if (!used.has(n)) filter.delete(n);
  const chips = [...used.values()].sort((a, b) => a.name.localeCompare(b.name)).map((t) => {
    const el = h("span", { class: "tag btn" + (filter.has(t.name) ? " on" : ""), style: `--c:${t.color}`,
      onclick: () => { filter.has(t.name) ? filter.delete(t.name) : filter.add(t.name); saveFilter(); renderBoard(); } }, t.name);
    return el;
  });
  const clear = filter.size ? h("button", { class: "ghost", onclick: () => { filter.clear(); saveFilter(); renderBoard(); } }, "Clear filter") : null;
  $("#filterbar").replaceChildren(...(chips.length ? [h("span", { class: "hint" }, "Tags:"), ...chips, clear] : []));
}

function renderBoard() {
  const { columns, project } = state.board;
  renderFilterBar();
  const issues = state.board.issues.filter(passes);
  const els = columns.map((col, ci) => {
    const list = issues.filter((i) => i.column_id === col.id);
    list.sort(compareIssues);
    const cards = h("div", { class: "cards" }, list.map((i) => card(i, project)));
    const box = h("div", { class: "col" },
      h("div", { class: "col-head" },
        h("h3", {}, col.name), h("span", { class: "count" }, list.length), colMenu(col, ci, columns.length)),
      cards,
      addBox(col));
    box.addEventListener("dragover", (e) => { if (dragId) { e.preventDefault(); box.classList.add("over"); } });
    box.addEventListener("dragleave", (e) => { if (!box.contains(e.relatedTarget)) box.classList.remove("over"); });
    box.addEventListener("drop", async (e) => {
      e.preventDefault(); box.classList.remove("over");
      if (!dragId) return;
      const others = [...cards.querySelectorAll(".card:not(.dragging)")];
      let index = others.findIndex((c) => e.clientY < c.getBoundingClientRect().top + c.offsetHeight / 2);
      if (index < 0) index = others.length;
      const id = dragId; dragId = null;
      await api("PATCH", `/api/issues/${id}`, { column_id: col.id, index });
      loadBoard();
    });
    return box;
  });
  const newCol = h("div", { class: "newcol" }, h("button", {
    onclick: async () => {
      const name = prompt("Column name");
      if (name?.trim()) { await api("POST", `/api/projects/${state.pid}/columns`, { name }); loadBoard(); }
    },
  }, "+ Add column"));
  $("#board").replaceChildren(...els, newCol);
}

function card(i, project) {
  const el = h("div", { class: "card", draggable: "true", onclick: () => openIssue(i.id) },
    h("div", { class: "title" }, i.title),
    i.tags.length ? h("div", { class: "tags" }, i.tags.map((t) => h("span", { class: "tag", style: `--c:${t.color}` }, t.name))) : null,
    h("div", { class: "meta" },
      h("span", { class: `dot ${i.priority}`, title: i.priority }),
      h("span", {}, `${project.key}-${i.num}`),
      i.difficulty != null ? h("span", { class: "diff", title: "Difficulty" }, `D${i.difficulty}`) : null,
      i.comment_count ? h("span", {}, `💬 ${i.comment_count}`) : null,
      i.attachment_count ? h("span", {}, `📎 ${i.attachment_count}`) : null));
  el.addEventListener("dragstart", (e) => { dragId = i.id; el.classList.add("dragging"); e.dataTransfer.setData("text/plain", String(i.id)); });
  el.addEventListener("dragend", () => { dragId = null; el.classList.remove("dragging"); });
  return el;
}

function addBox(col) {
  const wrap = h("div", { class: "add" });
  const btn = h("button", { class: "ghost", onclick: show }, "+ Add issue");
  function show() {
    const input = h("input", { placeholder: "Issue title, Enter to add" });
    input.addEventListener("keydown", async (e) => {
      if (e.key === "Escape") wrap.replaceChildren(btn);
      if (e.key === "Enter" && input.value.trim()) {
        await api("POST", `/api/projects/${state.pid}/issues`, { title: input.value, column_id: col.id });
        await loadBoard();
        const again = [...document.querySelectorAll(".col")][state.board.columns.findIndex((c) => c.id === col.id)];
        again?.querySelector(".add button")?.click();
      }
    });
    input.addEventListener("blur", () => { if (!input.value.trim()) wrap.replaceChildren(btn); });
    wrap.replaceChildren(input);
    input.focus();
  }
  wrap.append(btn);
  return wrap;
}

function colMenu(col, idx, total) {
  const pop = h("div", { class: "menu-pop" },
    h("button", { onclick: async () => {
      const name = prompt("Rename column", col.name);
      if (name?.trim()) { await api("PATCH", `/api/columns/${col.id}`, { name }); loadBoard(); }
    } }, "Rename"),
    idx > 0 ? h("button", { onclick: async () => { await api("PATCH", `/api/columns/${col.id}`, { index: idx - 1 }); loadBoard(); } }, "Move left") : null,
    idx < total - 1 ? h("button", { onclick: async () => { await api("PATCH", `/api/columns/${col.id}`, { index: idx + 1 }); loadBoard(); } }, "Move right") : null,
    h("button", { class: "danger", onclick: async () => {
      if (confirm(`Delete column "${col.name}"? Its issues move to the first other column.`)) {
        await api("DELETE", `/api/columns/${col.id}`); loadBoard();
      }
    } }, "Delete"));
  pop.hidden = true;
  const btn = h("button", { class: "ghost", onclick: (e) => { e.stopPropagation(); closeMenus(pop); pop.hidden = !pop.hidden; } }, "⋯");
  return h("div", { class: "menu" }, btn, pop);
}
function closeMenus(except) { document.querySelectorAll(".menu-pop").forEach((m) => { if (m !== except) m.hidden = true; }); }
document.addEventListener("click", () => closeMenus());

// ---------- issue editor ----------
const dlg = $("#issue-dlg");

$("#i-tag-input").addEventListener("keydown", async (e) => {
  if (e.key !== "Enter" || !e.target.value.trim() || !state.issue) return;
  await api("POST", `/api/issues/${state.issue.id}/tags`, { name: e.target.value });
  e.target.value = "";
  refreshIssue(); loadBoard();
});

async function openIssue(id) {
  api("GET", "/api/tags").then((tags) => $("#tag-list").replaceChildren(...tags.map((t) => h("option", { value: t.name }))));
  state.issue = await api("GET", `/api/issues/${id}`);
  state.pending = [];
  $("#c-body").value = "";
  renderIssue();
  if (!dlg.open) dlg.showModal();
}

function renderIssue() {
  const i = state.issue, p = state.board.project;
  $("#i-key").textContent = `${p.key}-${i.num}`;
  $("#i-title").value = i.title;
  $("#i-desc").value = i.description;
  $("#i-column").replaceChildren(...state.board.columns.map((c) => h("option", { value: c.id }, c.name)));
  $("#i-column").value = i.column_id;
  $("#i-priority").value = i.priority;
  $("#i-diff").value = i.difficulty ?? "";
  $("#i-tags").replaceChildren(...i.tags.map((t) => h("span", { class: "tag", style: `--c:${t.color}` }, t.name,
    h("span", { class: "x", title: "Remove", onclick: async () => { await api("DELETE", `/api/issues/${i.id}/tags/${t.id}`); refreshIssue(); loadBoard(); } }, "×"))));
  $("#i-created").textContent = fmt(i.created);
  $("#i-updated").textContent = fmt(i.updated);
  $("#i-files").replaceChildren(...(i.attachments.length ? i.attachments.map((a) => fileEl(a, () => delAttachment(a))) : [h("span", { class: "hint" }, "None yet")]));
  $("#i-comments").replaceChildren(...(i.comments.length ? i.comments.map(commentEl) : [h("div", { class: "empty" }, "No comments yet")]));
  renderPending();
}

function fileEl(a, onDelete) {
  let inner;
  if (a.mime.startsWith("image/")) inner = h("img", { src: a.url, alt: a.filename, loading: "lazy", onclick: () => { $("#lightbox img").src = a.url; $("#lightbox").showModal(); } });
  else if (a.mime.startsWith("video/")) inner = h("video", { src: a.url, controls: "", preload: "metadata" });
  else if (a.mime.startsWith("audio/")) inner = h("audio", { src: a.url, controls: "" });
  else inner = h("a", { class: "doc", href: a.url, download: a.filename }, `📄 ${a.filename}`);
  return h("div", { class: "file" }, inner, onDelete ? h("button", { class: "x", title: "Remove", onclick: onDelete }, "×") : null);
}

function linkify(text) {
  const frag = document.createDocumentFragment();
  const re = /https?:\/\/[^\s<]+/g;
  let last = 0, m;
  while ((m = re.exec(text))) {
    frag.append(text.slice(last, m.index));
    frag.append(h("a", { href: m[0], target: "_blank", rel: "noopener noreferrer" }, m[0]));
    last = m.index + m[0].length;
  }
  frag.append(text.slice(last));
  return frag;
}

function commentEl(c) {
  const text = h("div", { class: "text" }, linkify(c.body));
  const box = h("div", { class: "comment" },
    h("div", { class: "when" }, fmt(c.created), h("span", { class: "spacer" }),
      h("button", { class: "ghost", onclick: () => editComment(c, box, text) }, "Edit"),
      h("button", { class: "ghost", onclick: async () => {
        if (confirm("Delete this comment?")) { await api("DELETE", `/api/comments/${c.id}`); refreshIssue(); }
      } }, "Delete")),
    c.body ? text : null,
    c.attachments.length ? h("div", { class: "files" }, c.attachments.map((a) => fileEl(a, null))) : null);
  return box;
}

function editComment(c, box, text) {
  const ta = h("textarea", { rows: "3" });
  ta.value = c.body;
  const save = h("button", { class: "primary", onclick: async () => { await api("PATCH", `/api/comments/${c.id}`, { body: ta.value }); refreshIssue(); } }, "Save");
  const cancel = h("button", { onclick: () => refreshIssue() }, "Cancel");
  text.replaceWith(h("div", {}, ta, h("div", { style: "margin-top:6px;display:flex;gap:6px" }, save, cancel)));
  ta.focus();
}

async function refreshIssue() {
  state.issue = await api("GET", `/api/issues/${state.issue.id}`);
  renderIssue();
}

async function delAttachment(a) {
  await api("DELETE", `/api/attachments/${a.id}`);
  refreshIssue(); loadBoard();
}

async function saveField(field, value) {
  if (!state.issue) return;
  await api("PATCH", `/api/issues/${state.issue.id}`, { [field]: value });
  state.issue[field] = value;
  loadBoard();
}
$("#i-title").onchange = (e) => { if (e.target.value.trim()) saveField("title", e.target.value); else e.target.value = state.issue.title; };
$("#i-desc").onchange = (e) => saveField("description", e.target.value);
$("#i-column").onchange = (e) => saveField("column_id", Number(e.target.value));
$("#i-diff").onchange = (e) => {
  const raw = e.target.value.trim();
  const v = raw === "" ? null : Math.max(0, Math.min(100, Math.round(Number(raw))));
  e.target.value = v ?? "";
  saveField("difficulty", v);
};
$("#i-priority").onchange = (e) => saveField("priority", e.target.value);
$("#i-close").onclick = () => dlg.close();
$("#i-delete").onclick = async () => {
  if (confirm("Delete this issue and its files?")) {
    await api("DELETE", `/api/issues/${state.issue.id}`);
    dlg.close(); loadBoard();
  }
};
dlg.addEventListener("close", () => {
  // Drop uploads that were never attached to a posted comment.
  state.pending.forEach((a) => fetch(`/api/attachments/${a.id}`, { method: "DELETE" }));
  state.pending = [];
  state.issue = null;
  loadBoard();
});
dlg.addEventListener("mousedown", (e) => { if (e.target === dlg) dlg.close(); });
$("#lightbox").addEventListener("click", () => $("#lightbox").close());

// ---------- uploads ----------
let uploadTarget = "issue";
const fileInput = $("#file-input");
$("#i-attach").onclick = () => { uploadTarget = "issue"; fileInput.click(); };
$("#c-attach").onclick = () => { uploadTarget = "comment"; fileInput.click(); };
fileInput.onchange = () => { upload([...fileInput.files], uploadTarget); fileInput.value = ""; };

async function upload(files, target) {
  if (!state.issue || !files.length) return;
  const status = target === "comment" ? $("#c-status") : null;
  for (const [n, f] of files.entries()) {
    if (status) status.textContent = `Uploading ${n + 1}/${files.length}…`;
    const name = f.name || "pasted-" + Date.now() + "." + (f.type.split("/")[1] || "bin");
    const res = await fetch(`/api/upload?issue=${state.issue.id}&name=${encodeURIComponent(name)}`, {
      method: "POST", headers: { "Content-Type": f.type || "application/octet-stream" }, body: f });
    if (!res.ok) { alert("Upload failed: " + name); continue; }
    const a = await res.json();
    if (target === "comment") state.pending.push(a);
  }
  if (status) status.textContent = "";
  if (target === "comment") renderPending(); else { refreshIssue(); loadBoard(); }
}

function renderPending() {
  $("#c-pending").replaceChildren(...state.pending.map((a) => fileEl(a, () => {
    fetch(`/api/attachments/${a.id}`, { method: "DELETE" });
    state.pending = state.pending.filter((x) => x.id !== a.id);
    renderPending();
  })));
}

const composer = $("#composer");
composer.addEventListener("dragover", (e) => { e.preventDefault(); composer.classList.add("drag"); });
composer.addEventListener("dragleave", () => composer.classList.remove("drag"));
composer.addEventListener("drop", (e) => {
  e.preventDefault(); composer.classList.remove("drag");
  upload([...e.dataTransfer.files], "comment");
});
$("#c-body").addEventListener("paste", (e) => {
  const files = [...e.clipboardData.files];
  if (files.length) { e.preventDefault(); upload(files, "comment"); }
});
$("#c-body").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) $("#c-post").click(); });
$("#i-files").addEventListener("dragover", (e) => e.preventDefault());
$("#i-files").addEventListener("drop", (e) => { e.preventDefault(); upload([...e.dataTransfer.files], "issue"); });

$("#c-post").onclick = async () => {
  const body = $("#c-body").value;
  if (!body.trim() && !state.pending.length) return;
  await api("POST", `/api/issues/${state.issue.id}/comments`, { body, attachments: state.pending.map((a) => a.id) });
  state.pending = [];
  $("#c-body").value = "";
  await refreshIssue();
  loadBoard();
};

loadProjects();
