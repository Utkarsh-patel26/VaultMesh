// Photos, tags, saved searches and playlists.

import { $, act, ask, button, check, chip, count, h, set, size, toast } from "./kit.js";

let lib = null, turn = 0, alike = false, shown = 200;
export async function loadLibrary(draw) {
  const mine = ++turn, r = await fetch("/api/library").catch(() => null);
  if (!r?.ok || mine !== turn) return;
  lib = await r.json();
  draw();
}

const month = (t) => new Date(`${t.slice(0, 7)}-15`).toLocaleDateString([], { month: "long", year: "numeric" });

export function photosTile(L, region) {
  const list = !lib ? null : alike ? lib.alike : lib.photos;
  return region("photos", [list, alike, shown, L.S.settings.privacy, L.S.settings.read_files], () => {
    const pic = (r, rows) => h("button.pic", { title: L.S.settings.privacy ? "" : r.name, "aria-label": r.name, onclick: () => L.stage(r, rows) },
      h("img", { src: `/api/thumb?id=${encodeURIComponent(r.id)}`, alt: "", loading: "lazy", onerror: (e) => e.target.replaceWith(chip(r)) }));
    const body = [];
    if (!list) body.push(h("p.dim", "Looking."));
    else if (alike) {
      if (!list.length) body.push(h("p.dim", L.S.settings.read_files ? "No photos look alike." : "Switch on reading files below, then photos can be compared."));
      for (const g of list) body.push(h("div.row.spread", h("span", g.map((r) => size(r.size)).join(", ")), button("Keep the largest", async () => {
        const rest = g.slice(1);
        if (await ask({ title: `Move ${count(rest.length, "photo")} to the trash?`, text: rest.map((r) => r.path).join("\n"), ok: "Move to trash", danger: true })) await act("delete", { paths: rest.map((r) => r.path) }, "In the trash");
      })), h("div.pics", g.map((r) => pic(r, g))));
    } else {
      const some = list.slice(0, shown), groups = Map.groupBy ? Map.groupBy(some, (r) => month(r.taken)) : some.reduce((m, r) => m.set(month(r.taken), [...(m.get(month(r.taken)) || []), r]), new Map());
      if (!list.length) body.push(h("p.dim", "No photos yet."));
      for (const [name, rows] of groups) body.push(h("h2", name), h("div.pics", rows.map((r) => pic(r, list))));
      if (list.length > shown) body.push(button(`Show more of ${list.length.toLocaleString()}`, () => { shown += 400; L.redraw(); }));
    }
    return h("section.tile.wide", { "aria-label": "Photos" }, h("div.pad", h("div.row.spread", h("h1", "Photos"), check("Show those that look alike", null, alike, (on) => { alike = on; L.redraw(); })), body));
  });
}

export function savedTile(L, region) {
  const S = L.S;
  return region("saved", [S.searches, lib?.tags], () => h("section.tile", h("div.pad", h("h1", "Searches and tags"),
    !S.searches.length && !lib?.tags.length && h("p.dim", "Search in Files and choose Keep this search. It then works like a folder that fills itself. Select files and choose Tag to group them."),
    S.searches.length > 0 && h("div.chats", S.searches.map((x) => h("div.chat", h("span.name", x.name, x.name !== x.query && h("small", x.query)), button("Open", () => L.search(x.query), "plain"), button("Remove", () => act("keep-search", { id: x.id }), "plain")))),
    lib?.tags.length > 0 && h("div.row", lib.tags.map(([t, n]) => button(`#${t} (${n})`, () => L.search(`tag:"${t}"`), "plain"))))));
}

export function listsTile(L, region) {
  const S = L.S;
  const rowsOf = async (id) => (await (await fetch(`/api/playlist?id=${encodeURIComponent(id)}`)).json()).rows;
  const edit = async (p) => {
    let rows = await rowsOf(p.id);
    const d = $("#ask"), list = h("div.chats");
    const fill = () => list.replaceChildren(...rows.map((r, i) => h("div.chat", h("span.name", r.name), button("Up", () => { if (i) { [rows[i - 1], rows[i]] = [rows[i], rows[i - 1]]; fill(); } }, "plain"), button("Remove", () => { rows = rows.filter((x) => x !== r); fill(); }, "plain"))));
    fill();
    d.onclose = null;
    d.replaceChildren(h("div.pad", h("h2", p.name), list, h("div.row", button("Save", async () => { if (await act("playlist", { id: p.id, paths: rows.map((r) => r.path) }, "Saved")) d.close(); }, "main"), button("Cancel", () => d.close(), "plain"))));
    d.showModal();
  };
  return region("playlists", [S.playlists], () => h("section.tile", h("div.pad", h("h1", "Playlists"),
    h("p.dim", "Select music or films in Files, then add them here."),
    S.playlists.length > 0 && h("div.chats", S.playlists.map((p) => h("div.chat", h("span.name", p.name, h("small", count(p.count, "file"))),
      button("Play", async () => { const rows = await rowsOf(p.id); if (rows.length) L.stage(rows[0], rows); else toast("Nothing in it any more.", true); }, "plain"),
      button("Add selected", async () => { const paths = L.chosen().filter((r) => !r.dir).map((r) => r.path); if (!paths.length) return toast("Select files in Files first.", true); await act("playlist", { id: p.id, add: paths }, "Added"); }, "plain"),
      button("Edit", () => edit(p), "plain"), button("Remove", () => act("playlist", { id: p.id, name: "" }), "plain")))),
    h("div.row", button("New playlist", async () => {
      const paths = L.chosen().filter((r) => !r.dir).map((r) => r.path);
      const got = await ask({ title: "New playlist", text: paths.length ? `Starts with ${count(paths.length, "selected file")}.` : "", ok: "Make it", fields: [{ label: "Name" }] });
      if (got?.[0]) await act("playlist", { name: got[0], paths });
    }, S.playlists.length ? "" : "main")))));
}

export function readTile(L, region) {
  const S = L.S;
  return region("read", [S.settings.read_files, S.reading], () => h("section.tile", h("div.pad", h("h1", "Look inside files"),
    check("Read documents and photos in the background", "Finds words in documents and PDF files, names inside archives, and the date, camera and look of photos. Each file is downloaded once. What is learned stays on this computer, encrypted.",
      S.settings.read_files, (on) => set({ read_files: on })),
    S.settings.read_files && h("p", S.reading ? `${count(S.reading, "file")} left to read.` : "Everything has been read."),
    h("p.dim", 'Then search for text:"rent contract", taken:2026-05 or camera:pixel.'))));
}

export function relatedList(r, L) {
  const el = h("div");
  fetch(`/api/related?id=${encodeURIComponent(r.id)}`).then((x) => x.json()).then((rows) => {
    if (rows.length) el.replaceChildren(h("h2", "Belongs together"), ...rows.map((x) => h("div.row.spread", h("button.plain.long", { onclick: () => L.reveal(x.path) }, x.name), h("small.dim", x.why))));
  }).catch(() => {});
  return el;
}

/** Add or take away tags of the chosen files. */
export async function tagLine(rows, L) {
  const now = [...new Set(rows.flatMap((r) => r.tags || []))];
  const got = await ask({ title: rows.length === 1 ? `Tags of ${rows[0].name}` : `Tags of ${count(rows.length, "item")}`, text: "Separate tags with commas.", ok: "Save tags", fields: [{ label: "Tags", value: now.join(", ") }] });
  if (!got) return;
  const next = got[0].split(",").map((t) => t.trim()).filter(Boolean);
  if (await act("tag", { paths: rows.map((r) => r.path), add: next, remove: now.filter((t) => !next.includes(t)) })) await L.reload();
}

export function renameMany(rows, L) {
  const d = $("#ask"), show = h("div.chats"), problem = h("p.bad");
  const find = h("input", { spellcheck: false }), put = h("input", { spellcheck: false }), kind = h("select", [["replace", "Find and replace"], ["regex", "Regular expression"], ["number", "Number them"], ["date", "Put the date first"], ["lower", "Lower case"], ["upper", "Upper case"]].map(([v, l]) => h("option", { value: v }, l)));
  const a = h("label.field", h("span", "Find"), find), b = h("label.field", h("span", "Replace with"), put);
  const rule = () => ({ replace: { kind: "replace", find: find.value, replace: put.value }, regex: { kind: "regex", find: find.value, replace: put.value }, number: { kind: "number" }, date: { kind: "date" }, lower: { kind: "case", case: "lower" }, upper: { kind: "case", case: "upper" } })[kind.value];
  const paths = rows.map((r) => r.path);
  let turn = 0;
  const look = async () => {
    a.hidden = b.hidden = !["replace", "regex"].includes(kind.value);
    const mine = ++turn;
    problem.textContent = "";
    if (!a.hidden && !find.value) return show.replaceChildren();
    try {
      const r = await fetch("/api/do/rename-many", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ paths, rule: rule() }) }), o = await r.json();
      if (mine !== turn) return;
      if (!r.ok) throw new Error(o.error);
      show.replaceChildren(...o.names.filter((x) => x.old !== x.new).map((x) => h("div.chat", h("span.name", x.new, h("small", { class: x.conflict ? "bad" : "" }, x.conflict || x.old)))));
    } catch (e) { if (mine === turn) problem.textContent = e.message; }
  };
  kind.onchange = find.oninput = put.oninput = look;
  d.onclose = null;
  d.replaceChildren(h("form.pad", { onsubmit: async (e) => { e.preventDefault(); if (await act("rename-many", { paths, rule: rule(), really: true }, "Renamed")) { d.close(); await L.reload(); } } },
    h("h2", `Rename ${count(rows.length, "item")}`), h("label.field", h("span", "How"), kind), a, b, problem, show, h("div.row", h("button.main", "Rename"), h("button.plain", { type: "button", onclick: () => d.close() }, "Cancel"))));
  d.showModal();
  look();
}
