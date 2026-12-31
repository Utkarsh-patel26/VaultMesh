// Rules that run by themselves, keys for other programs, and shortcuts.

import { $, act, ask, button, check, count, h, select, set, showSecret, size, toast, when } from "./kit.js";

const DAYS = [[0, "Not at all"], [1, "1 day"], [7, "7 days"], [30, "30 days"], [90, "90 days"], [365, "1 year"], [36500, "For good"]];
const days = (n) => (DAYS.find(([v]) => v === n)?.[1] || count(n, "day")).toLowerCase();

/** A small form in a dialog. `make(close)` returns its fields and the work of its button. */
function form(title, note, ok, fields, work) {
  const d = $("#ask");
  d.onclose = () => d.replaceChildren();
  d.replaceChildren(h("form.pad", { onsubmit: async (e) => { e.preventDefault(); if (await work()) d.close(); } }, h("h2", title), h("p.dim", note), fields,
    h("div.row", h("button.main", ok), h("button.plain", { type: "button", onclick: () => d.close() }, "Cancel"))));
  d.showModal();
}
const field = (label, input) => h("label.field", h("span", label), input);
const input = (value = "", more = {}) => h("input", { value, spellcheck: false, autocomplete: "off", ...more });

export function keepTile(S, region) {
  const s = S.settings;
  const edit = (r = {}) => {
    const v = { folder: "/", days: 30, version_days: 90, versions: 0, thin: false, ...r }, folder = input(v.folder), versions = input(v.versions || "", { type: "number", min: 0, placeholder: "No limit" });
    form("How long things stay in a folder", "The rule of the closest folder counts.", "Save rule", [field("Folder on the drive", folder),
      field("Deleted files stay", select(DAYS, v.days, (x) => { v.days = +x; })), field("Earlier versions stay", select(DAYS, v.version_days, (x) => { v.version_days = +x; })),
      field("Most versions of one file", versions), check("Thin out versions", "After a week, one version a day stays. After a month, one a week.", v.thin, (on) => { v.thin = on; })],
    () => act("keep-rule", { ...v, folder: folder.value, versions: +versions.value || 0 }, "Rule saved"));
  };
  return region("keep", [S.keep_rules, s.trash_days, s.restore_days], () => h("section.tile", h("div.pad", h("h1", "How long things stay"),
    h("p.dim", "After this time, deleted files and earlier versions leave the trash and Telegram."),
    h("div.row", field("Everywhere else", select([...DAYS.slice(0, -1), ...(DAYS.some(([v]) => v === s.trash_days) ? [] : [[s.trash_days, count(s.trash_days, "day")]])], s.trash_days, (v) => set({ trash_days: +v }))),
      field("Going back in time reaches", select([[0, "Only the trash"], [7, "7 more days"], [30, "30 more days"], [90, "90 more days"], [365, "1 more year"]], s.restore_days, (v) => set({ restore_days: +v })))),
    S.keep_rules.length > 0 && h("div.chats", S.keep_rules.map((r) => h("div.chat", h("span.name", r.folder, h("small", `Deleted files ${days(r.days)}, versions ${days(r.version_days)}${r.versions ? `, at most ${r.versions}` : ""}${r.thin ? ", thinned out" : ""}`)),
      button("Edit", () => edit(r), "plain"), button("Remove", () => act("keep-rule", { id: r.id }), "plain")))),
    h("div.row", button("Add a rule for a folder", () => edit())))));
}

const KIND_NAMES = ["Photos", "Videos", "Music", "Documents", "Programs", "Archives", "Other"];
export function sortTile(S, region) {
  const edit = (r = {}) => {
    const v = { folder: "/Inbox", to: "/{kind}", kind: "", pattern: "", ...r }, folder = input(v.folder), to = input(v.to), pattern = input(v.pattern, { placeholder: "Any name" });
    form("Sort files by themselves", "Files lying directly in the first folder move a minute after they arrive. {kind}, {year}, {month} and {ext} are filled in for each file.", "Save rule",
      [field("From this folder", folder), field("Only", select([["", "Every kind"], ...KIND_NAMES.map((k) => [k, k])], v.kind, (x) => { v.kind = x; })),
        field("Only names that match (regular expression)", pattern), field("To this folder", to)],
      () => act("sort-rule", { ...v, folder: folder.value, to: to.value, pattern: pattern.value }, "Rule saved"));
  };
  return region("sort", [S.sort_rules], () => h("section.tile", h("div.pad", h("h1", "Sort files"),
    h("p.dim", "Drop files into one folder and let rules put them where they belong. An equal name gets a number; nothing is replaced."),
    S.sort_rules.length > 0 && h("div.chats", S.sort_rules.map((r) => h("div.chat", h("span.name", `${r.folder} to ${r.to}`, h("small", [r.kind || "Every kind", r.pattern && `named ${r.pattern}`].filter(Boolean).join(", "))),
      button("Edit", () => edit(r), "plain"), button("Remove", () => act("sort-rule", { id: r.id }), "plain")))),
    h("div.row", button("Add a rule", () => edit(), S.sort_rules.length ? "" : "main"),
      button("Screenshots by month", () => edit({ folder: "/Pictures", to: "/Pictures/Screenshots/{year}-{month}", pattern: "^(screen ?shot|screen ?recording|snip)" }))))));
}

export function rebuildTile(S, region) {
  return region("rebuild", [S.sync.error], () => h("section.tile", h("div.pad", h("h1", "Find lost files"),
    S.sync.error && h("p.bad", S.sync.error),
    h("p.dim", "If the file list is damaged or empty, this reads every message on Telegram and lists the files again. Files that are listed already stay as they are. Names given after the upload are lost, and files you deleted may return while their messages exist."),
    h("div.row", button("Only look", async () => {
      const o = await act("look-for-lost");
      if (!o) return;
      if (!o.count) return toast("Every stored file is listed already");
      if (await ask({ title: `${count(o.count, "file")} on Telegram ${o.count === 1 ? "is" : "are"} in no list`, text: `${size(o.bytes)}: ${o.lost.slice(0, 12).map((x) => x.path).join(", ")}${o.count > 12 ? " and more" : ""}. List them again, then keep or delete them as usual.`, ok: "List them" })) {
        const r = await act("rebuild");
        if (r) toast(`${count(r.found, "file")} found`);
      }
    }), button("Look through the messages", async () => {
      if (!await ask({ title: "Look through all messages?", text: "This can take several minutes. Nothing is deleted.", ok: "Start" })) return;
      const o = await act("rebuild");
      if (o) toast(o.found ? `${count(o.found, "file")} found` : "Every stored file is listed already");
    })))));
}

export function storageTile(S, region) {
  const s = S.settings, time = (key) => h("input", { type: "time", value: s[key], onchange: (e) => set({ [key]: e.target.value }) });
  return region("storage", [s.part_mb, s.share_blocks, s.hours_from, s.hours_to, s.pause_metered, s.pause_battery, S.waits], () => h("section.tile", h("div.pad", h("h1", "Storage"),
    check("Store equal pieces once", "Changing a large file sends only what changed, and copies of a file take no space. Sealed files are also compressed.", s.share_blocks, (on) => set({ share_blocks: on })),
    field("Largest message", select([...new Set([64, 256, 512, 1024, 1900, s.part_mb])].sort((a, b) => a - b).map((v) => [v, v < 1024 ? `${v} MB` : `${(v / 1024).toFixed(1)} GB`]), s.part_mb, (v) => set({ part_mb: +v }))),
    h("p.dim", "An upload that breaks off continues after the last complete message, so smaller ones lose less. Files larger than this do not open in the Telegram app itself."),
    h("div.row", field("Background transfers from", time("hours_from")), field("until", time("hours_to"))),
    h("p.dim", s.hours_from && s.hours_to ? "Backups, kept files, checks and sealing again wait for these hours. What you copy yourself always runs."
      : "Backups, kept files and checks run at any time. Fill in both times to limit them, for example to the night."),
    check("Also wait on mobile hotspots", "And on any connection this system calls metered.", s.pause_metered, (on) => set({ pause_metered: on })),
    field("On battery, wait below", select([[0, "Never wait"], [20, "20%"], [50, "50%"], [100, "Always wait on battery"]], s.pause_battery, (v) => set({ pause_battery: +v }))),
    S.waits && h("p", { metered: "Waiting now: this connection is metered.", battery: "Waiting now: the battery is low.", hours: "Waiting now for the chosen hours." }[S.waits]))));
}

export function programsTile(S, region) {
  return region("programs", [S.api_keys, S.settings.api_port, S.hooks], () => h("section.tile", h("div.pad", h("h1", "Other programs"),
    h("p.dim", "Programs on this computer can use your files through a local address with a key. It cannot be reached from the network. The guide is docs/API.md."),
    S.api_keys.length > 0 && h("div.chats", S.api_keys.map((k) => h("div.chat", h("span.name", k.name, h("small", `${k.write ? "Can change files" : "Can only read"}, made ${when(k.at)}`)),
      button("Remove", () => act("drop-key", { id: k.id }, "The key no longer works"), "plain")))),
    h("div.row", button("Make a key", () => {
      const name = input("", { placeholder: "Which program is it for?" });
      let write = false;
      form("Make a key", "The key is shown once.", "Make the key", [field("Name", name), check("May change files", "Without this it can only read.", false, (on) => { write = on; })], async () => {
        const o = await act("make-key", { name: name.value, write });
        if (o) setTimeout(() => showSecret({ title: "Copy this key now", text: `It is not shown again. The address is ${location.origin}.`, label: "Key", value: o.key }), 50);
        return o;
      });
    })),
    h("h2", "Tell another program"),
    h("p.dim", "Sends a short signed notice to an address when an upload ends. File names are left out unless you allow them."),
    S.hooks.length > 0 && h("div.chats", S.hooks.map((k) => h("div.chat", h("span.name", k.url, k.names && h("small", "with file names")), button("Remove", () => act("hook", { id: k.id }), "plain")))),
    h("div.row", button("Add an address", () => {
      const url = input("", { placeholder: "https://" });
      let names = false;
      form("Add an address", "Use https, or http to 127.0.0.1.", "Add it", [field("Address", url), check("Include file names", null, false, (on) => { names = on; })], async () => {
        const o = await act("hook", { url: url.value, names });
        if (o) setTimeout(() => showSecret({ title: "Check notices with this secret", text: "Each notice carries X-VaultMesh-Signature: sha256= and the HMAC of its body.", label: "Secret", value: o.secret }), 50);
        return o;
      });
    })),
    field("Port, 0 for any free one. Counts after a restart", h("input", { type: "number", min: 0, max: 65535, value: S.settings.api_port, onchange: (e) => set({ api_port: +e.target.value }, "Saved. It counts after a restart.") })))));
}

// ---------------------------------------------------------------- shortcuts

const ACTIONS = [["palette", "Search and commands", "Ctrl+K"], ["palette2", "Search and commands, second", "/"], ["help", "Show shortcuts", "?"], ["go-files", "Files", "1"], ["go-trash", "Trash", "2"],
  ["go-sources", "Channels", "3"], ["go-settings", "Settings", "4"], ["go-log", "Log", "5"], ["go-health", "Health", "6"], ["go-safety", "Safety", "7"], ["go-library", "Library", "8"], ["privacy", "Hide or show names", "P"],
  ["upload", "Upload", "U"], ["folder", "New folder", "N"], ["rename", "Rename", "F2"], ["remove", "Move to trash", "Delete"], ["full", "Full view", "F"],
  ["sync", "Sync now", ""], ["pause", "Pause or resume uploads", ""], ["lock", "Lock the vault", ""], ["drive", "Open the drive", ""]];
const FIXED = [["Up, Down or K, J", "Move"], ["Enter", "Open or download"], ["Backspace", "Up one folder"], ["Ctrl+X, C, V", "Cut, copy, paste"], ["Ctrl+A", "Select everything"], ["Esc", "Clear"]];
const RESERVED = new Set(["ArrowUp", "ArrowDown", "Home", "End", "Enter", "Backspace", "Escape", "J", "K", "Tab", " ", "Ctrl+A", "Ctrl+X", "Ctrl+C", "Ctrl+V"]);

export const bindings = (own) => ({ ...Object.fromEntries(ACTIONS.map(([id, , k]) => [id, k])), ...own });
/** "Ctrl+Shift+F2", "?", "P": the same text for the same keys. */
export const combo = (e) => `${e.ctrlKey || e.metaKey ? "Ctrl+" : ""}${e.altKey ? "Alt+" : ""}${e.shiftKey && (e.key.length > 1 || /[a-z]/i.test(e.key)) ? "Shift+" : ""}${e.key.length === 1 ? e.key.toUpperCase() : e.key}`;

export function help(now) {
  const d = $("#ask");
  d.replaceChildren(h("div.pad", h("h2", "Keyboard shortcuts"), h("div.chats", [...ACTIONS.filter(([id]) => now[id]).map(([id, label]) => [now[id], label]), ...FIXED].map(([k, t]) => h("div.row.spread", h("span", t), h("kbd", k)))),
    h("p.dim", "Change them in Settings."), h("div.row", button("Close", () => d.close(), "main"))));
  d.onclose = null;
  d.showModal();
}

export function shortcutsTile(S, region) {
  const own = S.settings.shortcuts, now = bindings(own);
  const change = (id, label) => {
    const d = $("#ask"), shown = h("kbd", "Press the keys"), problem = h("p.bad");
    d.onclose = () => { d.onkeydown = null; d.replaceChildren(); };
    d.replaceChildren(h("div.pad", h("h2", label), h("p", shown), problem, h("p.dim", "Esc leaves it as it is."), h("div.row", button("No shortcut", async () => { if (await set({ shortcuts: { ...now, [id]: "" } })) d.close(); }), button("Cancel", () => d.close(), "plain"))));
    d.onkeydown = async (e) => {
      if (["Control", "Shift", "Alt", "Meta", "Escape", "Tab"].includes(e.key)) return;
      if (e.key === "Enter" && document.activeElement?.tagName === "BUTTON") return;
      e.preventDefault();
      const keys = combo(e), other = ACTIONS.find(([x]) => x !== id && now[x] === keys);
      shown.textContent = keys;
      if (RESERVED.has(keys)) { problem.textContent = "Those keys already move, open or copy."; return; }
      if (other) { problem.textContent = `Those keys are used for "${other[1]}".`; return; }
      if (await set({ shortcuts: { ...now, [id]: keys } })) d.close();
    };
    d.showModal();
  };
  return region("shortcuts", [own], () => h("section.tile", h("div.pad", h("h1", "Shortcuts"), h("div.chats", ACTIONS.map(([id, label]) => h("div.chat", h("span.name", label), h("button.plain", { onclick: () => change(id, label), "aria-label": `Change the shortcut for ${label}` }, now[id] ? h("kbd", now[id]) : h("span.dim", "None"))))),
    Object.keys(own).length > 0 && h("div.row", button("Use the original ones", () => set({ shortcuts: {} }))))));
}
