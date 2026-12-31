// Several storages in one drive, and what to do when something was lost.

import { $, act, ask, button, count, h, newPassphrase, select, size, toast } from "./kit.js";

const field = (label, input) => h("label.field", h("span", label), input);
const input = (value = "", more = {}) => h("input", { value, spellcheck: false, autocomplete: "off", ...more });

/** Choose a kind of storage and where it is. `work(name, options, label)` returns something when it went well. */
export function storageForm(kinds, { title, text, ok, named = false }, work) {
  const pick = h("select", kinds.map((n) => h("option", { value: n.name }, n.label))), where = input(), label = input("", { placeholder: "Optional" });
  const hint = h("span"), d = $("#ask");
  const say = () => { hint.textContent = { folder: "Full path of the folder", rclone: "Remote and folder, like mybucket:vaultmesh" }[pick.value] || "Options as JSON, or nothing"; };
  pick.onchange = say;
  say();
  d.onclose = null;
  d.replaceChildren(h("form.pad", { onsubmit: async (e) => {
    e.preventDefault();
    let options = { folder: { path: where.value }, rclone: { remote: where.value } }[pick.value];
    try { options ??= JSON.parse(where.value || "{}"); } catch { return toast("Those options are not valid JSON.", true); }
    if (await work(pick.value, options, label.value)) d.close();
  } }, h("h2", title), h("p.dim", text), field("Storage", pick), h("label.field", hint, where), named && field("Name", label),
    h("div.row", h("button.main", ok), h("button.plain", { type: "button", onclick: () => d.close() }, "Cancel"))));
  d.showModal();
}

let V = null, asked = "";
async function load(redraw) {
  const r = await fetch("/api/stores");
  if (!r.ok) return;
  const fresh = await r.json();
  if (JSON.stringify(fresh) !== JSON.stringify(V)) { V = fresh; redraw(); }
}

/** Runs an action and shows its result here at once. */
const does = (redraw) => async (action, args, done) => {
  const o = await act(action, args, done);
  await load(redraw);
  return o;
};

const speed = (r) => [r.rate_up && `${size(r.rate_up)}/s up`, r.rate_down && `${size(r.rate_down)}/s down`].filter(Boolean).join(", ");

export function storesTile(S, region, redraw) {
  const key = JSON.stringify([S.stores?.up, S.stores?.count, S.stores?.busy, S.stores?.moving, S.revision]), run = does(redraw);
  if (key !== asked) { asked = key; load(redraw); }
  return region("stores", [V, S.stores], () => {
    const rows = V?.rows || [], here = rows.filter((r) => r.here), names = here.map((r) => [r.id, r.label]), name = (id) => rows.find((r) => r.id === id)?.label || id;
    const add = () => storageForm(V.kinds, { title: "Connect another storage", text: "It joins this drive. Files there are as you seal them: with sealing off, anyone who can open that storage can read them.", ok: "Connect", named: true },
      (kind, options, label) => run("store-add", { name: kind, options, label }, "Connected"));
    const policy = V?.copies, mode = policy ? policy.mode : "none", busy = S.stores?.busy;
    const protect = () => {
      const chosen = new Set(policy?.to || here.filter((r) => r.id !== "main").map((r) => r.id)), d = $("#ask");
      let how = mode === "none" ? "copy" : mode, parity = policy?.parity || 1;
      d.onclose = null;
      d.replaceChildren(h("form.pad", { onsubmit: async (e) => { e.preventDefault(); if (await run("store-copies", { mode: how, to: [...chosen], parity }, "Saved")) d.close(); } },
        h("h2", "Protect files with copies"), h("p.dim", "When a message is lost or damaged, files open from the copy, and the message is stored again."),
        field("How", select([["copy", "A whole copy in every chosen storage"], ["shards", "Pieces spread over them, which take less space"]], how, (v) => { how = v; })),
        h("div.checks", here.map((r) => h("label.check", h("input", { type: "checkbox", checked: chosen.has(r.id), onchange: (e) => { if (e.target.checked) chosen.add(r.id); else chosen.delete(r.id); } }), h("span", r.label)))),
        field("With pieces, how many storages may fail", select([[1, "1, needs at least 3 storages"], [2, "2, needs at least 4"], [3, "3, needs at least 5"]], parity, (v) => { parity = +v; })),
        h("div.row", h("button.main", "Save"), h("button.plain", { type: "button", onclick: () => d.close() }, "Cancel"))));
      d.showModal();
    };
    const move = () => {
      let src = here[0].id, dst = here[1].id;
      const d = $("#ask");
      d.onclose = null;
      d.replaceChildren(h("form.pad", { onsubmit: async (e) => { e.preventDefault(); if (await run("store-move", { src, dst }, "Moving in the background")) d.close(); } },
        h("h2", "Move all files to another storage"), h("p.dim", "Each file is copied, read back and compared before the original is deleted. You can keep using the drive, and it continues after a restart. Folders that are channels stay where they are."),
        h("div.row", field("From", select(names, src, (v) => { src = v; })), field("To", select(names, dst, (v) => { dst = v; }))),
        h("div.row", h("button.main", "Move"), h("button.plain", { type: "button", onclick: () => d.close() }, "Cancel"))));
      d.showModal();
    };
    return h("section.tile", h("div.pad", h("h1", "Storages"),
      rows.length < 2 && h("p.dim", "Add a disk, a network folder or a cloud to this drive. Then files can have copies outside Telegram, and stay readable when Telegram is not."),
      rows.length > 1 && h("div.chats", rows.map((r) => h("div.chat", h("span.name", r.label,
        h(r.up ? "small" : "small.bad", !r.here ? "Set up on another computer only" : !r.up ? r.error || "Out of reach" : [`${count(r.files, "message")}, ${size(r.bytes)}`, r.copies && count(r.copies, "copy", "copies"), r.free != null && `${size(r.free)} free`, speed(r)].filter(Boolean).join(", "))),
        r.id !== "main" && r.here && button("Disconnect", async () => {
          if (await ask({ title: `Disconnect ${r.label}?`, text: "Copies there are forgotten. The files in that place are not deleted.", ok: "Disconnect" })) await run("store-drop", { id: r.id }, "Disconnected");
        }, "plain")))),
      h("div.row", button("Connect a storage", add, rows.length > 1 ? "" : "main")),
      here.length > 1 && [
        h("h2", "Copies"),
        h("p", { none: "Files are stored once.", copy: `Every file has a copy in ${policy?.to.map(name).join(", ")}.`, shards: `Pieces of every file are in ${policy?.to.map(name).join(", ")}. ${count(policy?.parity || 1, "storage")} may fail.` }[mode],
          policy && V.left > 0 && ` ${count(V.left, "copy is", "copies are")} still to be made.`),
        busy && h("progress", { max: busy.total || 1, value: busy.done }),
        h("div.row", button(policy ? "Change" : "Protect files with copies", protect), policy && button("Stop making copies", () => run("store-copies", { mode: "none" }), "plain")),
        h("h2", "Where new files go"),
        h("div.row", field("Usually", select([...names, ["fast", "Whichever is fastest"]], V.default, (v) => run("store-place", { to: v }, "Saved"))),
          button("Choose for a folder", async () => {
            const got = await ask({ title: "Folder with its own storage", text: "New files in it go to the storage you choose next. Files already there stay where they are.", fields: [{ label: "Folder on the drive", value: "/" }], ok: "Next" });
            if (!got) return;
            let to = names[1][0];
            const d = $("#ask");
            d.onclose = null;
            d.replaceChildren(h("form.pad", { onsubmit: async (e) => { e.preventDefault(); if (await run("store-place", { folder: got[0], to }, "Saved")) d.close(); } }, h("h2", `New files in ${got[0]}`), field("Go to", select(names, to, (v) => { to = v; })), h("div.row", h("button.main", "Save"))));
            if (!d.open) d.showModal();
          })),
        V.folders.length > 0 && h("div.chats", V.folders.map((f) => h("div.chat", h("span.name", f.path, h("small", name(f.to))), button("Remove", () => run("store-place", { folder: f.path }), "plain")))),
        h("div.row", V.moving ? [h("span.dim", `Moving from ${name(V.moving.from)} to ${name(V.moving.to)}`), button("Stop moving", () => run("store-move", { stop: true }), "plain")] : button("Move all files", move, "plain"))]));
  });
}

// ---------------------------------------------------------------- when something was lost

/** One question at a time, then the steps that help, each with its button. */
export function rescueTile(S, region, { go }) {
  const open = (title, steps) => {
    const d = $("#ask");
    d.onclose = null;
    d.replaceChildren(h("div.pad", h("h2", title), h("ol.steps", steps.filter(Boolean).map(([text, label, work]) => h("li", h("p", text), label && button(label, work)))),
      h("div.row", button("Back", start, "plain"), button("Close", () => d.close(), "plain"))));
    if (!d.open) d.showModal();
  };
  const leave = (n) => () => { $("#ask").close(); go(n); };
  const look = async () => {
    const o = await act("look-for-lost");
    if (!o) return;
    if (!o.count) return toast("Every stored file is listed already");
    if (await ask({ title: `${count(o.count, "file")} on Telegram ${o.count === 1 ? "is" : "are"} in no list`, text: `${size(o.bytes)}: ${o.lost.slice(0, 12).map((x) => x.path).join(", ")}${o.count > 12 ? " and more" : ""}.`, ok: "List them again" })) {
      const r = await act("rebuild");
      if (r) toast(`${count(r.found, "file")} found`);
    }
  };
  const missing = () => open("Files are missing", [
    ["Deleted files stay in the trash for a while. Look there first.", "Open Trash", leave("trash")],
    ["The file list is copied every day. Going back in time returns every file to where it was.", "Show earlier lists", leave("safety")],
    ["Files that are on Telegram but in no list can be found by reading the messages.", "Look through the messages", look],
    S.stores && ["Messages that were deleted from Telegram can be stored again from their copies.", "Repair from copies", async () => { const o = await act("store-repair"); if (o) toast(o.fixed ? `${count(o.fixed, "message")} stored again` : "Nothing was missing"); }],
  ]);
  const damaged = () => open("Files do not open or look wrong", [
    ["Compare every stored file with its fingerprint. This downloads them, and repairs what has a copy.", "Check everything now", leave("health")],
    ["A file that a program changed badly has earlier versions. Select it in Files and choose Bring back.", "Open Files", leave("files")],
    S.frozen > 0 && [`${count(S.frozen, "file")} changed in a way that looks like ransomware. Changes are on hold until you decide.`, "Review them", leave("files")],
  ]);
  const passphrase = () => open("The vault passphrase is forgotten", [
    ["With the recovery key you can open the vault and set a new passphrase.", S.vault.exists && "Use the recovery key", async () => {
      const got = await newPassphrase({ title: "Open the vault with the recovery key", text: "Your passphrase is replaced by the new one.", ok: "Open the vault" }, [{ label: "Recovery key" }]);
      if (got) await act("vault-recover", { key: got[0], passphrase: got[1] }, "The vault is open");
    }],
    ["Another computer where the vault is still open can make a new recovery key, in Safety."],
    ["Without any of these, sealed files cannot be opened by anyone. That is what the vault is for."],
  ]);
  const account = () => open("The Telegram account is gone", [
    ["Sign in here with another account, or start VaultMesh with a new data folder and sign in there."],
    ["Connect the storages that hold your copies. They are recognised.", "Open Settings", leave("settings")],
    ["Bring the files back from their list there.", S.stores && "Choose the storage", async () => {
      const v = await (await fetch("/api/stores")).json(), d = $("#ask"), pass = input("", { type: "password", placeholder: "Only if there was a vault" });
      const rows = v.rows.filter((r) => r.id !== "main" && r.here);
      if (!rows.length) return toast("Connect a storage first.", true);
      let id = rows[0].id;
      d.replaceChildren(h("form.pad", { onsubmit: async (e) => {
        e.preventDefault();
        const o = await act("store-recover", { id, passphrase: pass.value });
        if (!o) return;
        d.close();
        toast(`${count(o.files, "file")} back${o.lost_count ? `, ${o.lost_count} had no copy` : ""}`);
      } }, h("h2", "Bring files back"), field("From", select(rows.map((r) => [r.id, r.label]), id, (x) => { id = x; })), field("Passphrase of the vault", pass), h("div.row", h("button.main", "Bring files back"), button("Back", account, "plain"))));
    }],
    ["Files without a copy outside Telegram cannot come back. The computer that used the drive may still have some offline."],
  ]);
  const computer = () => open("A new or empty computer", [
    ["Install VaultMesh and sign in with the same Telegram account. The file list arrives by itself."],
    ["If there is a vault, enter its passphrase or the recovery key when asked."],
    ["If the list does not arrive or is damaged, it can be put together from the messages.", "Look through the messages", look],
    ["Backups of folders are in /Backup, under the name of the old computer.", "Open Files", leave("files")],
  ]);
  const start = () => {
    const d = $("#ask");
    d.onclose = null;
    d.replaceChildren(h("div.pad", h("h2", "What happened?"), h("div.choices", [["Files are missing", missing], ["Files do not open or look wrong", damaged], ["The vault passphrase is forgotten", passphrase], ["The Telegram account is gone", account], ["This is a new or empty computer", computer]]
      .map(([label, work]) => button(label, work))), h("div.row", button("Close", () => d.close(), "plain"))));
    if (!d.open) d.showModal();
  };
  return region("rescue", [S.stores?.count, S.frozen, S.vault.exists], () => h("section.tile", h("div.pad", h("h1", "Something went wrong?"),
    h("p.dim", "Answer one question and get the steps that help, in order. Nothing is deleted by them."), h("div.row", button("Start", start, "main")))));
}
