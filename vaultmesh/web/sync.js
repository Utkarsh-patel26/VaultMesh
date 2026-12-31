// Folders kept the same here and on the drive, and files that were changed on both sides.

import { $, act, ask, button, count, fileUrl, h, pickFolder, size, when } from "./kit.js";

export function syncTile(S, region) {
  const y = S.syncs;
  const add = async () => {
    const folder = await pickFolder("Folder on this computer to keep in sync");
    if (!folder) return;
    const got = await ask({ title: `Sync ${folder}`, text: "Both sides end up with all files of both. After that, every change and deletion on one side happens on the other too.", ok: "Start",
      fields: [{ label: "Folder on the drive", value: `/${folder.replace(/[\\/]+$/, "").split(/[\\/]/).pop()}` }] });
    if (got) await act("sync-add", { folder, to: got[0] }, "Syncing now");
  };
  const choose = async (p) => {
    const r = await fetch(`/api/list?path=${encodeURIComponent(p.to)}`), names = r.ok ? (await r.json()).rows.filter((x) => x.dir).map((x) => x.name) : [];
    const on = new Set(p.folders || names), d = $("#ask");
    d.onclose = null;
    d.replaceChildren(h("form.pad", { onsubmit: async (e) => { e.preventDefault(); if (await act("sync-choose", { id: p.id, folders: on.size === names.length ? null : [...on] }, "Saved")) d.close(); } },
      h("h2", "Folders on this computer"), h("p.dim", "Leaving one out deletes nothing. Files directly in the synced folder take part only when every folder does."),
      h("div.checks", names.map((n) => h("label.check", h("input", { type: "checkbox", checked: on.has(n), onchange: (e) => { if (e.target.checked) on.add(n); else on.delete(n); } }), h("span", n)))),
      !names.length && h("p", "There are no folders in it yet."), h("div.row", h("button.main", "Save"), h("button.plain", { type: "button", onclick: () => d.close() }, "Cancel"))));
    d.showModal();
  };
  const line = (p) => (y.running?.id === p.id ? `${y.running.done} of ${count(y.running.total, "change")}` : p.problem || (p.at ? `${count(p.files, "file")}, the same on both sides ${when(p.at)}` : "Starts soon"));
  return region("sync", [y], () => h("section.tile", h("div.pad", h("h1", "Sync folders"),
    h("p.dim", "A folder on this computer and one on the drive stay the same, in both directions. What is replaced or deleted stays in the drive's trash, and for 30 days in a hidden folder here."),
    y.conflicts.length > 0 && h("div.clash", h("h2", `Changed on both sides: ${count(y.conflicts.length, "file")}`), y.conflicts.map(conflict)),
    y.rows.length > 0 && h("div.chats.tall", y.rows.map((p) => h("div.chat", h("span.name", `${p.from} and ${p.to}`, h(p.problem ? "small.bad" : "small", line(p))),
      p.stopped && button("They were meant to go", async () => {
        if (await ask({ title: "Delete them on the other side too?", text: `${p.problem} If you deleted them on purpose, continue. They go to the trash first.`, ok: "Delete them there too", danger: true })) await act("sync-now", { id: p.id, sure: true });
      }, "plain"),
      button("Folders", () => choose(p), "plain"), button("Sync now", () => act("sync-now", { id: p.id }), "plain"),
      button("Stop", async () => { if (await ask({ title: "Stop syncing?", text: "Both folders keep their files.", ok: "Stop syncing" })) await act("sync-drop", { id: p.id }); }, "plain")))),
    h("div.row", button("Choose a folder", add, y.rows.length ? "" : "main")))));
}

function conflict(c) {
  const side = (f, title, keep) => h("div.side", h("strong", title), f ? [
    /\.(png|jpe?g|gif|webp)$/i.test(f.name) && h("img", { src: fileUrl(f.path), alt: "" }),
    h("span.dim", `${size(f.size)}, ${when(f.mtime)}`),
    h("div.row", h("a", { href: fileUrl(f.path), target: "_blank", rel: "noopener" }, "Look at it"), button("Keep this one", () => act("conflict", { id: c.id, keep }, "The other one is in the trash"))),
  ] : h("span.dim", "It was moved or deleted"));
  return h("div.pair", h("p", c.path), h("div.sides", side(c.mine, "This computer", "mine"), side(c.drive, "The drive", "drive")), button("Keep both files", () => act("conflict", { id: c.id, keep: "both" }), "plain"));
}
