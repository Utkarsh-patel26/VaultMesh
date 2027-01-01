// State arrives over a WebSocket; actions go out as POST /api/do/<action>. Building blocks are in kit.js, looking at files in
// viewer.js, and rules, keys and shortcuts in rules.js.

import { $, KIND, act, ask, button, call, check, chip, count, ext, fileUrl, h, join, newPassphrase, paint, parent, pickFolder, select, set, showSecret, size, toast, when } from "./kit.js";
import { stage, viewOf } from "./viewer.js";
import { listsTile as playlistsTile, loadLibrary, photosTile, readTile, relatedList, renameMany, savedTile, tagLine } from "./library.js";
import { bindings, combo, help, keepTile, programsTile, rebuildTile, shortcutsTile, sortTile, storageTile } from "./rules.js";
import { folderKeys, guardOf, isShut, shut, waysIn, waysSetup } from "./keys.js";
import { nearTile } from "./near.js";
import { updatesTile } from "./updates.js";
import { syncTile } from "./sync.js";
import { mine, speak } from "./words.js";
import { rescueTile, storageForm, storesTile } from "./stores.js";

// ---------------------------------------------------------------- state

let S = null;                       // latest state from the engine
let space = "files";                // current workspace
const F = { path: "/", rows: [], sel: new Set(), at: 0, query: "", clip: null, seen: null, preview: null };
let trashRows = [], chats = null, chatsTurn = 0;
const memo = new Map();

const SPACES = [["files", "Files"], ["trash", "Trash"], ["sources", "Channels"], ["settings", "Settings"], ["log", "Log"], ["health", "Health"], ["safety", "Safety"], ["library", "Library"]];

/** Re-render a region only when what it shows changed, so typing and scrolling are left alone. */
function region(id, deps, render) {
  const key = JSON.stringify(deps);
  const old = memo.get(id);
  if (old && old.key === key && old.el.isConnected) return old.el;
  const el = render();
  if (old?.el.isConnected) {
    const top = [...old.el.querySelectorAll(".scroll,.list,.moves,.log,.chats")].map((x) => x.scrollTop);
    const typing = old.el.contains(document.activeElement);
    old.el.replaceWith(el);
    el.querySelectorAll(".scroll,.list,.moves,.log,.chats").forEach((x, i) => { x.scrollTop = top[i] || 0; });
    if (typing) el.querySelector("[autofocus]")?.focus();
  }
  memo.set(id, { key, el });
  return el;
}

let layout = "";
let pressed = false;  // a click is lost when its button is replaced between pressing and releasing
document.addEventListener("pointerdown", () => { pressed = true; }, true);
for (const end of ["pointerup", "pointercancel", "dragend"]) document.addEventListener(end, () => { pressed = false; setTimeout(draw); }, true);
addEventListener("blur", () => { pressed = false; });

function draw() {
  if (!S || pressed) return;
  document.body.dataset.theme = S.settings.theme;
  document.body.toggleAttribute("data-private", S.settings.privacy);
  drawBar();
  drawNotice();
  const mode = S.status !== "ready" ? "login" : S.vault.locked ? "locked" : space;
  const tiles = {
    login: () => [loginTile()], locked: () => [lockedTile()],
    files: () => [filesTile(), previewTile(), movesTile()], trash: () => [trashTile()],
    sources: () => [folderTile(), importTile(), sortTile(S, region)],
    library: () => [photosTile(LIB, region), savedTile(LIB, region), playlistsTile(LIB, region), readTile(LIB, region)],
    settings: () => [driveTile(), copyTile(), storesTile(S, region, draw), storageTile(S, region), nearTile(S, region, { open: reveal }), vaultTile(), themeTile(), shortcutsTile(S, region), programsTile(S, region), updatesTile(S, region), accountTile()], log: () => [logTile()], health: () => [trafficTile(), integrityTile(), spaceTile(), duplicatesTile(), biggestTile()],
    safety: () => [backupTile(), syncTile(S, region), keepTile(S, region), listsTile(), rebuildTile(S, region), saveTile(), lockTile(), devicesTile(), accessTile(), rescueTile(S, region, { go })],
  }[mode]().filter(Boolean);
  if (layout !== mode + tiles.length) {
    layout = mode + tiles.length;
    $("#deck").className = { login: "login", locked: "login", files: "files", trash: "one", log: "one" }[mode] || "board";
    $("#deck").replaceChildren(...tiles);
  }
}

function go(to) {
  space = to;
  if (to === "trash") loadTrash();
  if (to === "sources") loadChats();
  if (to === "health") loadHealth();
  if (to === "library") loadLibrary(draw);
  if (to === "safety") loadSafety();
  if (to === "settings") call("autostart").then((r) => { auto = r.on; draw(); }).catch(() => {});
  draw();
  $("#deck").focus();
}

let lastStats = "";
function receive(state) {
  S = state;
  const stats = JSON.stringify([S.revision, S.status]);
  if (stats !== lastStats && S.status === "ready") {
    lastStats = stats;
    load();
    if (space === "trash") loadTrash();
    if (space === "health") loadHealth();
    if (space === "library") loadLibrary(draw);
  }
  draw();
}

let spoken = null;  // the words have to be there before anything is drawn

function connect() {
  const ws = new WebSocket(`ws://${location.host}/api/live`);
  ws.onmessage = (e) => { const s = JSON.parse(e.data); spoken ??= speak(s.settings?.language); spoken.then(() => receive(s)); };
  ws.onclose = () => setTimeout(connect, 1500);
}

// ---------------------------------------------------------------- status bar

function drawBar() {
  const ready = S.status === "ready" && !S.vault.locked;
  const d = S.drive;
  const bar = region("bar", [ready, space, d.mounted, d.busy, S.sync.pending, S.sync.error, S.offline, S.vault, S.stats.trashed > 0, S.demo, S.settings.read_only], () => {
    const el = h("header", { id: "bar" },
      ready && h("nav", { "aria-label": "Workspaces" }, SPACES.map(([id, label], i) =>
        h("button", { onclick: () => go(id), "aria-current": space === id && "page", title: `Press ${i + 1}` }, label))),
      ready && h("button.find", { onclick: openPalette }, h("span", "Search files or run a command"), h("kbd", "Ctrl K")),
      ready && h("button.seg", { onclick: driveClick, title: d.mounted ? `Open in ${files()}` : "Drive settings" },
        d.busy || (d.mounted ? (d.windows ? `Drive ${d.mounted}` : "Drive on") : "Drive off")),
      ready && S.vault.exists && h("span.seg.opt", S.vault.seal ? "Sealing uploads" : "Not sealing"),
      ready && h("button.seg.opt", { onclick: () => act("sync", {}, "Synced"), title: "Sync now", class: S.sync.error ? "bad" : "" },
        S.offline ? "Offline" : S.sync.error ? "Sync problem" : S.sync.pending ? "Saving list" : "In sync"),
      ready && S.settings.read_only && h("button.seg", { onclick: () => go("settings") }, "Read-only"),
      S.demo && h("span.seg.opt", "Demo"));
    return el;
  });
  if (!bar.isConnected) $("#bar").replaceWith(bar);
}

function drawNotice() {
  const show = S.status === "ready" && !S.vault.locked, d = S.drive;
  const driver = show && !S.demo && S.settings.auto_mount && !d.winfsp;
  const el = region("notice", [show, S.frozen, S.alerts, driver, d.busy, d.fuse_help], () => h("section", { id: "notice" },
    driver && h("div.notice", { role: "status" }, h("span", h("b", "Your drive is almost ready. "),
      !d.windows ? d.fuse_help : d.busy ? "Installing the free driver WinFsp. If Windows asks for permission, choose Yes."
        : "It needs the free driver WinFsp. Windows will ask for permission."),
      h("div.row", d.windows && button("Set up my drive", () => act("get-winfsp", {}, "Your drive is ready"), "main", { disabled: !!d.busy }),
        button("No drive, thanks", () => set({ auto_mount: false }), "plain", { disabled: !!d.busy }))),
    show && S.frozen > 0 && h("div.notice", { role: "alert" }, h("span", h("b", "Changes are on hold. "),
      `${count(S.frozen, "file")} were altered within minutes, the way ransomware does it. Check this computer before you continue. Nothing has been synced or deleted since.`),
      h("div.row", button("Undo those changes", async () => { const o = await act("thaw", { undo: true }); if (o) toast(`${count(o.restored, "file")} put back`); }, "main"),
        button("It was me, continue", () => act("thaw", { undo: false })))),
    show && S.alerts.slice(-3).map((a) => h("div.notice", { role: "status" }, h("span", a.text),
      h("div.row", button("Show file", () => reveal(a.path)), button("Dismiss", () => act("dismiss", { id: a.id }), "plain")))),
    show && S.alerts.length > 3 && h("div.row", h("span.dim", `${S.alerts.length - 3} more`), button("Dismiss all", () => act("dismiss"), "plain"))));
  if (!el.isConnected) $("#notice").replaceWith(el);
}

const reveal = (path) => open(parent(path)).then(() => choose(F.rows.findIndex((x) => x.path === path)));

function driveClick() {
  if (S.drive.mounted) act("open-drive");
  else go("settings");
}

// ---------------------------------------------------------------- signing in

let phoneMode = false, editKey = false;

function loginTile() {
  return region("login", [S.status, S.qr, S.has_key, S.offline, S.providers, phoneMode, editKey], () => {
    const page = (title, ...kids) => h("section.tile", h("div.pad", h("div.brand", h("img", { src: "/web/icon.png", alt: "" }), h("h1", title)), ...kids));
    const form = (fields, label, work) => {
      const inputs = fields.map((f, i) => h("input", { autocomplete: "off", spellcheck: false, autofocus: !i, ...f, label: undefined }));
      const go = h("button.main", label);
      return h("form.pad", { onsubmit: async (e) => {
        e.preventDefault();
        go.disabled = true;
        await work(...inputs.map((i) => i.value));
        go.disabled = false;
      } }, fields.map((f, i) => h("label.field", h("span", f.label), inputs[i])), h("div.row", go));
    };
    if (!S.has_key || editKey) {
      return page("Add your Telegram app key",
        h("p.dim", "VaultMesh talks to Telegram with a key that belongs to you. Sign in at ",
          h("a", { href: "https://my.telegram.org/apps", target: "_blank", rel: "noopener" }, "my.telegram.org"),
          ", open API development tools, create an app, and copy its two values here. They are stored encrypted on this computer."),
        form([{ label: "api_id", inputMode: "numeric" }, { label: "api_hash", type: "password" }], "Save key",
          async (api_id, api_hash) => { if (await act("app-key", { api_id, api_hash })) { editKey = false; draw(); } }),
        S.has_key && h("div.row", button("Back", () => { editKey = false; draw(); }, "plain")));
    }
    if (S.status === "connecting") {
      return page("Signing in", h("p.dim", S.offline ? "No connection to Telegram yet. Trying again until there is one." : "Opening your files."),
        h("div.row", button("Use another account", () => act("cancel-login"), "plain")));
    }
    if (S.status === "code") {
      return page("Enter the code", h("p.dim", "Telegram sent a code to your other devices, or by SMS."),
        form([{ label: "Code", inputMode: "numeric", autocomplete: "one-time-code" }], "Sign in", (code) => act("code", { code })),
        h("div.row", button("Start over", () => act("cancel-login"), "plain")));
    }
    if (S.status === "password") {
      return page("Enter your Telegram password", h("p.dim", "Your account has two-step verification."),
        form([{ label: "Password", type: "password" }], "Sign in", (password) => act("password", { password })),
        h("div.row", button("Start over", () => act("cancel-login"), "plain")));
    }
    const change = button("Change app key", () => { editKey = true; draw(); }, "plain");
    if (phoneMode) {
      return page("Sign in to Telegram",
        form([{ label: "Phone number with country code", inputMode: "tel", placeholder: "+91 98765 43210" }], "Send code", (phone) => act("phone", { phone })),
        h("div.row", button("Use a QR code", () => { phoneMode = false; draw(); }, "plain"), change));
    }
    return page("Sign in to Telegram",
      S.qr ? h("div.qr", h("img", { src: `/api/qr.svg?at=${S.qr.expires}`, alt: "Sign-in QR code" }))
        : h("div.row", button("Show QR code", () => act("qr"), "main")),
      S.qr && h("ol.steps", h("li", "Open Telegram on your phone."), h("li", "Go to Settings, Devices, Link Desktop Device."), h("li", "Point the camera at this code.")),
      S.providers.length > 0 && h("div.row", button("Store files somewhere else", otherStorage, "plain")),
      h("div.row", button("Use a phone number", async () => { phoneMode = true; await act("cancel-login"); draw(); }, "plain"), change));
  });
}

function otherStorage() {
  storageForm(S.providers, { title: "Store files somewhere else", text: "Instead of Telegram, use a folder, a network disk, or a cloud set up in rclone. Folder channels, imports and other computers need Telegram.", ok: "Use it" }, (name, options) => act("use-provider", { name, options }));
}

function lockedTile() {
  return region("locked", [S.recovery, S.keys], () => {
    const pass = h("input", { type: "password", autocomplete: "off", autofocus: true });
    return h("section.tile", h("form.pad", { onsubmit: async (e) => { e.preventDefault(); await act("vault-unlock", { passphrase: pass.value }, "Vault unlocked"); } },
      h("h1", "Unlock your vault"),
      h("p.dim", "The file list in this account is sealed. Enter the vault passphrase to open it on this computer."),
      h("label.field", h("span", "Vault passphrase"), pass),
      h("div.row", h("button.main", "Unlock"), waysIn(S), S.recovery && button("Use the recovery key", async () => {
        const got = await ask({ title: "Open with the recovery key", text: "You also choose a new passphrase, because the old one is forgotten.", ok: "Open the vault",
          fields: [{ label: "Recovery key" }, { label: "New passphrase, at least 8 characters", type: "password", autocomplete: "new-password" }, { label: "Repeat it", type: "password", autocomplete: "new-password" }] });
        if (!got) return;
        if (got[1] !== got[2]) return toast("The two passphrases are different.", true);
        await act("vault-recover", { key: got[0], passphrase: got[1] }, "Vault opened with a new passphrase");
      }, "plain"), button("Sign out", signOut, "plain"))));
  });
}

// ---------------------------------------------------------------- files

let loads = 0, going = null, newest = null;
/** Only the newest request counts, and earlier callers wait for it. A refresh meanwhile asks for the folder being opened. */
const load = (path = going ?? F.path) => (newest = fetchList(path, ++loads));
async function fetchList(path, turn) {
  going = path;
  const url = F.query ? `/api/list?q=${encodeURIComponent(F.query)}` : `/api/list?path=${encodeURIComponent(path)}`;
  const r = await fetch(url).catch(() => null), data = await r?.json().catch(() => null);
  if (turn !== loads) return newest;
  going = null;
  if (!data) return;  // the connection notice says why
  if (r.status === 404 && path !== "/") return open("/");
  for (const row of data.rows || []) mine(row.name, row.path);
  mine(...(data.path || path).split("/"));
  if (!r.ok) return toast(data.error, true);
  const moved = path !== F.path || F.seen === null;
  const names = new Set(data.rows.map((x) => x.id));
  F.fresh = moved || F.query ? new Set() : new Set([...names].filter((x) => !F.seen.has(x)));
  Object.assign(F, { rows: data.rows, turn, seen: names, path: data.path || path });
  if (F.sel.size) F.sel = new Set(chosen().map((r) => r.path));
  F.at = Math.min(F.at, Math.max(0, F.rows.length - 1));
  draw();
}

function open(path) {
  Object.assign(F, { query: "", sel: new Set(), at: 0, seen: null, preview: null });
  space = "files";
  return load(path);
}

const chosen = () => F.rows.filter((r) => F.sel.has(r.path));

function choose(i, e = {}) {
  const r = F.rows[i];
  if (!r) return;
  if (e.shiftKey) {
    const [a, b] = [Math.min(F.at, i), Math.max(F.at, i)];
    F.sel = new Set(F.rows.slice(a, b + 1).map((x) => x.path));
  } else {
    if (e.ctrlKey || e.metaKey) F.sel.has(r.path) ? F.sel.delete(r.path) : F.sel.add(r.path);
    else F.sel = new Set([r.path]);
    F.at = i;
  }
  const only = chosen();
  F.preview = only.length === 1 ? only[0] : null;
  draw();
  document.querySelector("#deck.files .list")?.reveal?.(i);
  document.querySelector(".item.at")?.scrollIntoView({ block: "nearest" });
}

function activate(r) {
  if (r.dir) open(r.path);
  else if (F.query) { const p = r.path; open(parent(p)).then(() => choose(F.rows.findIndex((x) => x.path === p))); }
  else download([r]);
}

function download(rows) {
  for (const r of rows.filter((x) => !x.dir)) {
    const a = h("a", { href: fileUrl(r.path, "&download"), download: r.name });
    document.body.append(a);
    a.click();
    a.remove();
  }
}

async function newFolder() {
  const got = await ask({ title: "New folder", fields: [{ label: "Name" }], ok: "Create" });
  if (got?.[0].trim()) await act("mkdir", { path: join(F.path, got[0].trim()) });
}

async function rename(r = chosen()[0]) {
  if (!r) return;
  const got = await ask({ title: "Rename", fields: [{ label: "Name", value: r.name }], ok: "Rename" });
  if (got?.[0].trim() && got[0] !== r.name) await act("move", { src: r.path, dst: join(parent(r.path), got[0].trim()) });
}

async function remove(rows = chosen()) {
  if (!rows.length) return;
  if (await act("delete", { paths: rows.map((r) => r.path) })) {
    toast(`Moved ${rows.length === 1 ? rows[0].name : count(rows.length, "item")} to the trash`);
    F.preview = null;
  }
}

function clip(mode) {
  if (!F.sel.size) return;
  F.clip = { mode, items: chosen().map((r) => ({ path: r.path, name: r.name })) };
  toast(`${count(F.clip.items.length, "item")} ready. Press Ctrl+V in another folder.`);
  draw();
}

async function paste() {
  if (!F.clip || F.query) return;
  const { mode, items } = F.clip;
  for (const it of items) {
    let name = it.name;
    if (mode === "copy" && parent(it.path) === F.path) name = name.replace(/(\.[^.]*)?$/, (e) => " copy" + e);
    if (!await act(mode, { src: it.path, dst: join(F.path, name) })) break;
  }
  if (mode === "move") F.clip = null;
  draw();
}

// uploads: two at a time, never overwriting
const queue = [];
const PIECE = 4 * 1024 * 1024; // the app window holds every request body in memory, so big files go in pieces
let sending = 0;
function upload(files, base = F.path) {
  for (const { file, rel } of files) queue.push({ file, path: join(base, rel) });
  while (sending < 2 && queue.length) next();
}
async function next() {
  const job = queue.shift();
  if (!job) return;
  sending++;
  try {
    const { file, path } = job, id = crypto.randomUUID();
    let at = 0;
    do {
      const body = file.slice(at, at + PIECE);
      const r = await fetch(fileUrl(path, `&keep=1&mtime=${file.lastModified / 1000}&id=${id}&at=${at}&size=${file.size}`), { method: "PUT", body, headers: { "Content-Type": "application/octet-stream" } });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || "Upload failed");
      at += PIECE;
    } while (at < file.size);
  } catch (e) { toast(`${job.file.name}: ${e.message}`, true); }
  sending--;
  next();
}

async function dropped(items) {
  const out = [];
  const walk = async (entry, prefix) => {
    if (entry.isFile) out.push({ file: await new Promise((ok, no) => entry.file(ok, no)), rel: prefix + entry.name });
    else {
      const reader = entry.createReader();
      for (;;) {
        const batch = await new Promise((ok, no) => reader.readEntries(ok, no));
        if (!batch.length) break;
        for (const e of batch) await walk(e, `${prefix}${entry.name}/`);
      }
    }
  };
  const entries = [...items].map((i) => i.webkitGetAsEntry?.()).filter(Boolean);
  for (const e of entries) await walk(e, "");
  return out;
}

/** Drop target for files from the computer and for rows dragged inside the list. */
function dropZone(el, path) {
  const mark = (on) => el.classList.toggle("drop", on);
  el.ondragover = (e) => { if (F.query && el.classList.contains("tile")) return; e.preventDefault(); e.stopPropagation(); mark(true); };
  el.ondragleave = () => mark(false);
  el.ondrop = async (e) => {
    e.preventDefault();
    e.stopPropagation();
    mark(false);
    const inside = e.dataTransfer.getData("application/x-vaultmesh");
    if (inside) {
      for (const p of JSON.parse(inside)) {
        if (p !== path && parent(p) !== path) await act("move", { src: p, dst: join(path, p.split("/").pop()) });
      }
    } else upload(await dropped(e.dataTransfer.items), path);
  };
}

/** Squarified layout of [weight] into w x h. Returns [x, y, w, h] per entry. */
function pack(weights, w, ht) {
  const total = weights.reduce((a, b) => a + b, 0), out = [];
  const areas = weights.map((v) => (v / total) * w * ht);
  let x = 0, y = 0, i = 0;
  while (i < areas.length) {
    const side = Math.min(w, ht);
    let sum = 0, best = Infinity, j = i;
    for (; j < areas.length; j++) {
      const s = sum + areas[j], worst = Math.max((side * side * areas[i]) / (s * s), (s * s) / (side * side * areas[j]));
      if (worst > best) break;
      best = worst;
      sum = s;
    }
    const thick = sum / side;
    let at = 0;
    for (; i < j; i++) {
      const len = areas[i] / thick;
      out.push(w >= ht ? [x, y + at, thick, len] : [x + at, y, len, thick]);
      at += len;
    }
    if (w >= ht) { x += thick; w -= thick; } else { y += thick; ht -= thick; }
  }
  return out;
}

function plan() {
  const el = h("div.plan", { role: "group", "aria-label": "Folder contents by size" });
  // Square root keeps small files visible next to a film; folders get a steady middling size.
  const rows = F.rows.map((r, i) => ({ r, i, w: r.dir ? 0 : Math.sqrt(r.size + 1) }));
  const mean = rows.reduce((a, x) => a + x.w, 0) / Math.max(1, rows.filter((x) => x.w).length) || 1;
  rows.forEach((x) => { x.w = Math.max(x.w || mean, mean / 6); });
  rows.sort((a, b) => b.w - a.w);
  const shown = rows.slice(0, 60);
  if (!shown.length) {
    el.append(h("div.none", F.query ? [h("h2", "Nothing matches"), h("p.dim", `Nothing fits "${F.query}". Filters look like kind:photos, ext:pdf, size>10mb, after:2026-01-31, sealed:no, in:/Folder, tag:holiday, text:invoice.`)]
      : [h("h2", "This folder is empty"), h("p.dim", "Drop files here, or press U to choose some.")]));
    return el;
  }
  const lay = () => {
    const spots = pack(shown.map((x) => x.w), el.clientWidth, el.clientHeight);
    el.replaceChildren(...shown.map(({ r, i }, k) => {
      const [x, y, w, ht] = spots[k];
      const b = h("button.box", { "--paint": r.dir ? "var(--bay, var(--rail))" : paint(r), "--lines": Math.max(1, Math.floor((ht - 12) / 17)), title: S.settings.privacy ? "" : `${r.name}${r.dir ? "" : `, ${size(r.size)}`}`, tabIndex: -1,
        class: (F.sel.has(r.path) ? "on " : "") + (F.fresh?.has(r.id) ? "new" : ""),
        onclick: (e) => choose(i, e), ondblclick: () => activate(r) }, w > 46 && ht > 28 && h("span", r.name));
      Object.assign(b.style, { left: `${x}px`, top: `${y}px`, width: `${w}px`, height: `${ht}px` });
      return b;
    }));
    F.fresh = null;
  };
  let width = 0;
  new ResizeObserver(() => { if (el.clientWidth !== width) { width = el.clientWidth; lay(); } }).observe(el);
  return el;
}

/** In a large folder keep just the visible rows and a margin for scrolling. */
function fileList(rows, render) {
  const list = h("div.list", { onclick: (e) => {
    if (e.target === list) { F.sel.clear(); F.preview = null; draw(); }
  } });
  if (rows.length <= 150) {
    list.append(...rows.map(render));
    return list;
  }
  const height = 34, margin = 12;
  list.classList.add("windowed");
  list.style.setProperty("--row-height", `${height}px`);
  const before = h("div"), after = h("div");
  let first = -1, end = -1;
  const paintRows = () => {
    const a = Math.max(0, Math.floor(list.scrollTop / height) - margin);
    const b = Math.min(rows.length, Math.ceil((list.scrollTop + list.clientHeight) / height) + margin);
    if (first === a && end === b) return;
    first = a;
    end = b;
    before.style.height = `${a * height}px`;
    after.style.height = `${(rows.length - b) * height}px`;
    list.replaceChildren(before, ...rows.slice(a, b).map((r, i) => render(r, i + a)), after);
  };
  list.reveal = (i) => {
    const top = i * height;
    if (top < list.scrollTop) list.scrollTop = top;
    else if (top + height > list.scrollTop + list.clientHeight) list.scrollTop = top + height - list.clientHeight;
    paintRows();
  };
  list.onscroll = paintRows;
  new ResizeObserver(paintRows).observe(list);
  paintRows();
  return list;
}

function filesTile() {
  return region("files", [F.path, F.query, F.turn, [...F.sel], F.at, F.clip, S.settings.privacy, S.settings.label], () => {
    const picked = chosen(), one = picked.length === 1;
    const cut = new Set(F.clip?.mode === "move" ? F.clip.items.map((x) => x.path) : []);
    const segs = F.path.split("/").filter(Boolean);
    const crumbs = F.query ? [h("button.plain", { onclick: () => open(F.path) }, "All files"), h("i", "/"), h("button.plain", `Results for "${F.query}"`)]
      : [h("button.plain", { onclick: () => open("/") }, S.settings.label),
        segs.map((s, i) => [h("i", "/"), h("button.plain", { onclick: () => open("/" + segs.slice(0, i + 1).join("/")) }, s)])];
    const tools = picked.length ? [h("span.dim", one ? "" : count(picked.length, "item")),
      picked.some((r) => !r.dir) && button("Download", () => download(picked)), one ? button("Rename", () => rename()) : button("Rename all", () => renameMany(picked, LIB)),
      button("Tag", () => tagLine(picked, LIB)),
      button("Delete", () => remove(), "danger")]
      : [F.clip && !F.query && button("Paste", paste), !F.query && button("New folder", newFolder), !F.query && button("Upload", () => $("#pick").click(), "main")];
    const tile = h("section.tile", { "aria-label": "Files" },
      h("div.top", h("div.crumbs", crumbs), h("div.row", F.query && !picked.length && button("Keep this search", async () => {
        const got = await ask({ title: "Keep this search", text: "It stays in Library, on every computer.", ok: "Keep it", fields: [{ label: "Name", value: F.query }] });
        if (got) await act("keep-search", { name: got[0], query: F.query }, "Kept in Library");
      }), tools)), plan(),
      fileList(F.rows, (r, i) => {
        const el = h("div.item", { draggable: true, class: [F.sel.has(r.path) && "on", i === F.at && "at",
          cut.has(r.path) && "cut"].filter(Boolean).join(" "),
          onclick: (e) => choose(i, e), ondblclick: () => activate(r),
          ondragstart: (e) => {
            if (!F.sel.has(r.path)) F.sel = new Set([r.path]);
            e.dataTransfer.setData("application/x-vaultmesh", JSON.stringify([...F.sel]));
          } },
          chip(r), h("span.name", r.name, F.query && h("small", parent(r.path))),
          h("span.tag", [r.tags?.map((t) => `#${t}`).join(" "), r.channel && "channel", r.sealed && "sealed", r.borrowed && "from a chat", r.offline && (r.offline === "here" ? "offline" : "fetching")].filter(Boolean).join(", ")),
          h("span", r.dir ? "" : size(r.size)), h("span", when(r.mtime)));
        if (r.dir) dropZone(el, r.path);
        return el;
      }));
    dropZone(tile, F.path);
    return tile;
  });
}

function previewTile() {
  const r = F.preview;
  return region("preview", [r && [r.id, r.path, r.size, r.mtime, r.offline, r.tags, guardOf(S, r.path)], !r && [S.stats, S.user?.name]], () => {
    if (!r) {
      return h("section.tile", { "aria-label": "Overview" }, h("div.pad", h("h2", "In this drive"),
        h("p", `${count(S.stats.files, "file")} in ${count(S.stats.folders, "folder")}, ${size(S.stats.bytes)} in total.`),
        h("p.dim", "Select a file to look at it here. Press ? for every shortcut.")));
    }
    const closed = isShut(S, r.path), view = closed ? shut(S, r.path) : r.dir ? null : viewOf(r, S);
    return h("section.tile", { "aria-label": "Preview" },
      h("div.top", h("h2.crumbs", r.name)), view && h("div.view", view),
      h("div.facts", h("span.dim", r.dir ? "Folder" : `${size(r.size)}${r.parts > 1 ? ` in ${r.parts} parts` : ""}`),
        h("span.dim", `Changed ${new Date(r.mtime * 1000).toLocaleString()}`),
        r.sealed && h("span.dim", "Sealed. Telegram only sees scrambled bytes."),
        r.borrowed && h("span.dim", "Points at a message in one of your chats. Deleting it here leaves the message alone."),
        h("div.row", !r.dir && !closed && button("Full view", () => fullView(r), "main"), button(r.dir ? "Open" : "Download", () => activate(r)), r.dir && folderKeys(S, r),
          r.dir ? button("As it was on a day", () => asOf(r)) : S.drive.mounted && button("Open with another program", () => act("open-file", { path: r.path })), button("Verify", () => verify([r.path])),
          button(r.offline ? "Do not keep offline" : "Keep offline", async () => {
            if (!await act("offline", { paths: [r.path], on: !r.offline }, r.offline ? "It opens from Telegram again" : "Downloading it so it opens without internet")) return;
            await load();
            F.preview = F.rows.find((x) => x.id === r.id) || null;
            draw();
          })),
        r.offline && h("span.dim", r.offline === "here" ? `Kept on this computer, using ${size(r.size)} of its disk. Opens without internet.` : "Being kept on this computer. It opens without internet once it is complete."),
        r.tags?.length > 0 && h("div.row", r.tags.map((t) => button(`#${t}`, () => search(`tag:"${t}"`), "plain"))),
        !r.dir && versionList(r), !r.dir && relatedList(r, LIB)));
  });
}

function versionList(r) {
  const el = h("div");
  fetch(`/api/versions?id=${encodeURIComponent(r.id)}`).then((x) => x.json()).then((rows) => {
    if (rows.length) el.replaceChildren(h("h2", "Earlier versions"), ...rows.map((v) => h("div.row.spread",
      h("span", `${size(v.size)}, replaced ${when(v.replaced)}`), button("Bring back", async () => {
        if (!await act("revert", { id: r.id, version: v.id }, "Earlier version is back")) return;
        await load();
        F.preview = F.rows.find((x) => x.id === r.id) || null;
        draw();
      }, "plain"))));
  }).catch(() => {});
  return el;
}

async function asOf(r) {
  const d = new Date(Date.now() - 864e5), local = new Date(d - d.getTimezoneOffset() * 6e4).toISOString().slice(0, 16);
  const got = await ask({ title: `${r.name} as it was`, text: "A copy of the folder as it was at that time appears next to it. It takes no space. Contents that are no longer kept cannot be included.",
    ok: "Make the copy", fields: [{ label: "Day and time", type: "datetime-local", value: local }] });
  const o = got?.[0] && await act("folder-as-of", { path: r.path, when: new Date(got[0]) / 1000 });
  if (o) { toast(`${count(o.files, "file")} in ${o.path}`); await reveal(o.path); }
}

async function verify(paths) {
  const o = await act("verify", { paths });
  if (!o) return;
  if (o.damaged.length) toast(`${count(o.damaged.length, "file")} damaged`, true);
  else toast(`${count(o.checked, "file")} intact${o.unknown ? `, ${o.unknown} without a fingerprint` : ""}`);
}

const speed = new Map();
function movesTile() {
  const T = S.transfers;
  const keep = S.offline_files.busy, back = S.backups.running;
  return region("moves", [T, S.paused, keep, back, S.cast], () => h("section.tile", { "aria-label": "Transfers" }, h("div.pad",
    h("div.row.spread", h("h2", "Transfers"), (S.paused || T.some((t) => t.kind === "up" && t.state === "active")) && button(S.paused ? "Resume uploads" : "Pause uploads", () => act("pause", { on: !S.paused }), "plain")),
    !T.length && !keep && !back && h("p.dim", S.paused ? "Uploads are paused." : "Nothing is moving."),
    S.cast && h("div.row.spread", h("span", `Playing on ${S.cast.player}`), button("Stop", () => act("cast-stop"), "plain")),
    back && h("p.dim", back.total ? `Backing up ${back.name}: ${back.done.toLocaleString()} of ${count(back.total, "file")}.` : "Looking for files to back up."),
    keep && h("div.move", h("b", `Keeping ${keep.name}`), h("span"), h("div.track", h("i", { "--at": (keep.total ? (keep.done / keep.total) * 100 : 0) + "%" })), h("small", `${size(keep.done)} of ${size(keep.total)}`)),
    T.length > 0 && h("div.moves", T.map((t) => {
      const failed = t.state === "failed", part = t.total ? Math.min(100, (t.done / t.total) * 100) : 0;
      const secs = Date.now() / 1000 - t.started;
      if (!speed.has(t.id) || secs > 2) speed.set(t.id, t.done / Math.max(secs, 1));
      const note = failed ? t.error : t.state === "queued" ? "Waiting to upload. Keep the original until it is gone from this list."
        : `${size(t.done)}${t.total ? ` of ${size(t.total)}` : ""}, ${t.paused || (S.paused && t.kind === "up") ? "paused" : `${size(speed.get(t.id))}/s`}`;
      const several = T.filter((x) => x.kind === "up" && x.state === "active").length > 1;
      return h("div.move", h("b", { title: S.settings.privacy ? "" : t.path }, ({ up: "Up  ", down: "Down  ", save: "Saving  ", subs: "Subtitles  ", reseal: "Sealing again  " })[t.kind] + (t.path.split("/").pop() || S.settings.label)),
        t.kind !== "down" && t.state !== "queued" ? h("span.row", !failed && button(t.paused ? "Resume" : "Pause", () => act("pause", { id: t.id, on: !t.paused }), "plain"),
          !failed && several && t.kind === "up" && select([[1, "First"], [0, "Normal"], [-1, "Last"]], t.level, (v) => act("priority", { id: t.id, level: +v })),
          button(failed ? "Dismiss" : "Cancel", () => act("cancel", { id: t.id }), "plain")) : h("span"),
        !failed && h("div.track", h("i", { "--at": part + "%" })), h("small", { class: failed ? "bad" : "" }, note));
    })))));
}

// ---------------------------------------------------------------- trash

async function loadTrash() {
  const r = await fetch("/api/list?trash");
  if (r.ok) trashRows = (await r.json()).rows;
  draw();
}

function trashTile() {
  return region("trash", [trashRows, S.settings.trash_days], () => h("section.tile", { "aria-label": "Trash" },
    h("div.top", h("h1.crumbs", "Trash"), trashRows.length > 0 && button("Empty trash", async () => {
      if (await ask({ title: "Empty the trash?", text: "Files and older versions here are deleted from Telegram for good.", ok: "Delete for good", danger: true })) await act("empty-trash", {}, "Trash emptied");
      await loadTrash();
    }, "danger")),
    h("div.pad", h("p.dim", trashRows.length ? `Deleted files and replaced versions stay for ${count(S.settings.trash_days, "day")}, then leave Telegram too.`
      : `Nothing here. Deleted files and replaced versions wait ${count(S.settings.trash_days, "day")} before they leave Telegram.`)),
    h("div.list", trashRows.map((r) => h("div.item", chip(r), h("span.name", r.name),
      h("span.row", button("Restore", async () => { const o = await act("restore", { id: r.id }); if (o) toast(`Restored to ${o.path}`); await loadTrash(); }, "plain"),
        button("Delete", async () => {
          if (await ask({ title: `Delete ${r.name} for good?`, text: "This cannot be undone.", ok: "Delete for good", danger: true })) await act("empty-trash", { id: r.id });
          await loadTrash();
        }, "plain")),
      h("span", r.dir ? "" : size(r.size)), h("span", when(r.dead)))))));
}

// ---------------------------------------------------------------- channels and imports

async function loadChats() {
  try {
    const r = await fetch("/api/chats");
    chats = r.ok ? await r.json() : [];
    if (!r.ok) toast("Could not load your chats.", true);
  } catch { chats = []; }
  chatsTurn++;
  draw();
}


function folderTile() {
  const free = (chats || []).filter((c) => c.kind === "channel" && c.mine && c.private && !c.folder);
  return region("folders", [S.settings.folder_channels, chats, F.rows.filter((r) => r.channel).map((r) => r.name)], () => h("section.tile", h("div.pad",
    h("h1", "Folders as channels"),
    check("Give every top folder its own private channel", "Files then show up in a channel with the folder's name, so you can browse them on your phone. Off, everything goes to one channel.",
      S.settings.folder_channels, (on) => set({ folder_channels: on })),
    h("h2", "Turn a channel into a folder"),
    h("p.dim", "Anything you send to the channel appears in the folder within two minutes. VaultMesh never deletes messages it did not send."),
    !chats ? h("p.dim", "Loading your channels.") : !free.length ? h("p.dim", "No other private channels of yours. Create one in Telegram and it will be listed here.")
      : h("div.chats", free.map((c) => h("div.chat", h("span.name", c.title), button("Make a folder", async () => {
        const o = await act("link", { chat: c.chat, title: c.title });
        if (o) { toast(`${o.path} now follows ${c.title}`); await loadChats(); }
      })))))));
}

let chatFilter = "";
function importTile() {
  const I = S.imports, s = S.settings;
  return region("sources", [I.running, I.at, I.count, s.import_auto, s.import_mode, s.import_minutes, s.import_time, chatsTurn], () => {
    const picks = new Set((chats || []).filter((c) => c.importing).map((c) => c.chat));
    const list = h("div.chats");
    const fill = () => list.replaceChildren(...(chats || []).filter((c) => !c.folder && c.title.toLowerCase().includes(chatFilter)).map((c) =>
      h("label.chat", h("input", { type: "checkbox", checked: picks.has(c.chat), onchange: (e) => (e.target.checked ? picks.add(c.chat) : picks.delete(c.chat)) }),
        h("span.name", c.title), h("span.tag", c.kind === "saved" ? "" : c.mine ? `your ${c.kind}` : c.kind))));
    fill();
    return h("section.tile", h("div.pad", h("h1", "Import from chats"),
      h("p.dim", "Lists files you already have on Telegram under the Telegram folder, sorted by kind. Nothing is copied, so it takes no space, and the messages stay as they are."),
      h("p", I.running ? `Importing ${I.running.title || ""}: ${count(I.running.count, "new file")}.` : I.at ? `Last import ${when(I.at)}, from ${count(I.count, "chat")}.` : "Pick chats, then import."),
      chats && chats.length > 12 && h("input", { placeholder: "Filter chats", value: chatFilter, oninput: (e) => { chatFilter = e.target.value.toLowerCase(); fill(); } }),
      chats ? list : h("p.dim", "Loading your chats."),
      h("div.row", button("Save and import", async () => { if (await act("import-from", { chats: [...picks] })) { await act("import-now"); await loadChats(); } }, "main", { disabled: !!I.running || !chats })),
      check("Import new files automatically", null, s.import_auto, (on) => set({ import_auto: on })),
      s.import_auto && h("div.row",
        h("label.field", h("span", "When"), select([["interval", "Regularly"], ["daily", "Once a day"]], s.import_mode, (v) => set({ import_mode: v }))),
        s.import_mode === "daily" ? h("label.field", h("span", "Time"), h("input", { type: "time", value: s.import_time, onchange: (e) => e.target.value && set({ import_time: e.target.value }) }))
          : h("label.field", h("span", "Every"), select([[5, "5 minutes"], [15, "15 minutes"], [30, "30 minutes"], [60, "1 hour"], [360, "6 hours"], [1440, "24 hours"]], s.import_minutes, (v) => set({ import_minutes: +v }))))));
  });
}

// ---------------------------------------------------------------- settings

let auto = false;
const files = () => S.drive.windows ? "File Explorer" : navigator.platform.startsWith("Mac") ? "Finder" : "your file manager";

function driveTile() {
  const d = S.drive, s = S.settings;
  return region("drive", [d, s.write_mode, s.letter, s.label, s.auto_mount, s.start_hidden, s.send_menu, auto, S.icons], () => {
    const label = h("input", { value: s.label, maxLength: 32, onchange: (e) => set({ label: e.target.value }) });
    return h("section.tile", h("div.pad", h("h1", d.mounted ? `Mounted at ${d.mounted}` : "Drive"),
      h("p.dim", `Shows your files in ${files()}, so any program can use them.`),
      d.busy && h("p", d.busy + "."),
      !d.rclone && h("div.row.spread", h("span", "rclone is needed to mount the drive."), button("Download rclone", () => act("get-rclone", {}, "rclone is ready"), "main", { disabled: !!d.busy })),
      !d.winfsp && !d.windows && h("p.bad", d.fuse_help),
      !d.winfsp && d.windows && h("div.row.spread", h("span", "WinFsp is needed too. Windows will ask for permission."), button("Install WinFsp", () => act("get-winfsp", {}, "WinFsp is ready"), "main", { disabled: !!d.busy })),
      d.rclone && d.winfsp && h("div.row", d.mounted ? [button(`Open in ${files()}`, () => act("open-drive"), "main"), button("Unmount", () => act("unmount"))]
        : button("Mount drive", () => act("mount"), "main", { disabled: !!d.busy })),
      h("div.row", d.windows && h("label.field", h("span", "Letter"), select(d.letters.map((x) => [x, x + ":"]), s.letter, (v) => set({ letter: v }))),
        h("label.field", h("span", "Name"), label),
        !d.windows && h("label.field", h("span", "Folder"), h("input", { value: d.folder, onchange: (e) => set({ mount_dir: e.target.value.trim() || null }) }))),
      d.winfsp && s.write_mode === "direct" && [h("h2", "Drives for single folders"),
        d.extra.length > 0 && h("div.chats", d.extra.map((x) => h("div.chat", h("span.name", x.label, h("small", x.path ? `${x.path}${x.mounted ? `, at ${x.mounted}` : ""}` : "Its folder was deleted")),
          x.path && button(x.mounted ? "Unmount" : "Mount", () => act("drive-show", { id: x.id, on: !x.mounted }), "plain"), button("Remove", () => act("drive-drop", { id: x.id }, "The drive is gone. Its files stay."), "plain")))),
        h("div.row", button("Add one", async () => {
          const got = await ask({ title: "A drive for one folder", text: "The folder appears as a drive of its own, next to the main one.", ok: "Add it", fields: [{ label: "Folder on the drive", value: F.path === "/" ? "/" : F.path }, { label: "Name", value: F.path.split("/").pop() }, ...(d.windows ? [{ label: "Letter", maxLength: 1, value: d.letters.findLast((x) => x !== s.letter) || "" }] : [])] });
          if (got) await act("drive-add", { path: got[0], label: got[1], letter: got[2] || "" }, "The drive is there");
        }, "plain"))],
      check("Mount when VaultMesh starts", null, s.auto_mount, (on) => set({ auto_mount: on })),
      !navigator.platform.startsWith("Mac") && check(`Add "Send to VaultMesh" to the right-click menu`, `For files in ${files()}. They go to the top folder of the drive.`, s.send_menu, (on) => set({ send_menu: on })),
      S.icons.can && check("Show marks on icons in File Explorer", "For files kept here, being sent and in conflict. Windows asks for permission, and shows them after you sign in again.", S.icons.on, async (on) => { await act("icons", { on }); draw(); }),
      check(d.windows ? "Start with Windows" : "Start when I sign in", d.windows ? "Opens quietly in the tray." : "Opens quietly in the background.", auto, async (on) => { const r = await act("autostart", { on }); if (r) auto = r.on; draw(); })));
  });
}

const LIMITS = [[0, "None"], [256, "256 KB/s"], [512, "512 KB/s"], [1024, "1 MB/s"], [2048, "2 MB/s"], [5120, "5 MB/s"], [10240, "10 MB/s"]];

function copyTile() {
  const s = S.settings;
  const radio = (value, label, note) => h("label.check", h("input", { type: "radio", name: "mode", checked: s.write_mode === value, onchange: () => set({ write_mode: value }) }), h("span", label, h("small", note)));
  return region("copy", [s.write_mode, s.write_cache_gb, s.read_cache_mb, s.cache_dir, s.trash_days, S.cache_bytes >> 20, s.up_limit_kb, s.down_limit_kb, s.read_only], () => h("section.tile", h("div.pad", h("h1", "Copying and cache"),
    radio("direct", "Send straight to Telegram", "Uses no space on this computer. The copy window shows the real upload speed. Files up to 64 MB can be edited in place."),
    radio("cache", "Copy to disk first, upload in the background", "Copies finish fast and programs can edit files in place, but files take up disk space until they are uploaded. Keep originals until Transfers is empty."),
    h("div.row", s.write_mode === "cache" && h("label.field", h("span", "Upload cache, GB"), h("input", { type: "number", min: 1, max: 500, value: s.write_cache_gb, onchange: (e) => set({ write_cache_gb: +e.target.value }) })),
      h("label.field", h("span", "Preview cache on disk"), select([[0, "Off"], [256, "256 MB"], [1024, "1 GB"], [5120, "5 GB"], [10240, "10 GB"]], s.read_cache_mb, (v) => set({ read_cache_mb: +v }))),
      h("label.field", h("span", "Keep trash for, days"), h("input", { type: "number", min: 0, max: 365, value: s.trash_days, onchange: (e) => set({ trash_days: +e.target.value }) }))),
    h("div.row", h("label.field", h("span", "Upload limit"), select(LIMITS, s.up_limit_kb, (v) => set({ up_limit_kb: +v }))),
      h("label.field", h("span", "Download limit"), select(LIMITS, s.down_limit_kb, (v) => set({ down_limit_kb: +v })))),
    check("Fetch what probably comes next", "The start of the next episode or photo, so it opens at once. Up to 6 MB for a file you open.", s.foresee, (on) => set({ foresee: on })),
    check("Read-only", "Nothing can be changed or deleted, from here or from the drive.", s.read_only, (on) => set({ read_only: on })),
    h("p.dim", `The preview cache holds ${size(S.cache_bytes)} in ${s.cache_dir}`),
    h("div.row", button("Move cache", async () => {
      const got = await act("pick-folder").then((o) => o?.path);
      const p = got || (await ask({ title: "Cache folder", fields: [{ label: "Full path", value: s.cache_dir }], ok: "Move" }))?.[0];
      if (p) await set({ cache_dir: p }, "Cache moved");
    }), button("Clear preview cache", () => act("clear-cache", {}, "Cache cleared"))))));
}

function vaultTile() {
  const v = S.vault;
  return region("vault", v, () => h("section.tile", h("div.pad", h("h1", "Vault"),
    h("p.dim", "Seals files on this computer before they leave it. Telegram then stores scrambled bytes under random names, and any tampering is detected. Sealed files only open in VaultMesh."),
    !v.exists ? h("div.row", button("Create vault", async () => {
      const got = await ask({ title: "Create a vault", text: "Write this passphrase down. If you lose it, nobody can open your sealed files.", ok: "Create vault",
        fields: [{ label: "Passphrase, at least 8 characters", type: "password", autocomplete: "new-password" }, { label: "Repeat it", type: "password", autocomplete: "new-password" }] });
      if (!got) return;
      if (got[0] !== got[1]) return toast("The two passphrases are different.", true);
      await act("vault-create", { passphrase: got[0] }, "Vault created");
    }, "main")) : [
      check("Seal new uploads", "Files already on Telegram stay as they are.", v.seal, (on) => act("vault-seal", { on })),
      h("div.row", button("Change passphrase", async () => {
        const got = await ask({ title: "Change the passphrase", ok: "Change it", fields: [{ label: "Current passphrase", type: "password" },
          { label: "New passphrase", type: "password", autocomplete: "new-password" }, { label: "Repeat it", type: "password", autocomplete: "new-password" }] });
        if (!got) return;
        if (got[1] !== got[2]) return toast("The two new passphrases are different.", true);
        await act("vault-change", { old: got[0], new: got[1] }, "Passphrase changed");
      }), button("Replace the key", async () => {
        const got = await ask({ title: "Replace the vault key", text: "Every sealed file is downloaded and sealed again with a new key, in the background. Files open normally meanwhile. Other computers ask for the passphrase once, and the recovery key must be made again.",
          ok: "Replace the key", fields: [{ label: "Vault passphrase", type: "password" }] });
        if (got) await act("vault-rotate", { passphrase: got[0] }, "The vault has a new key");
      })), v.left > 0 && h("p.dim", `${count(v.left, "file")} still use an earlier key.${v.resealing ? ` Working on ${v.resealing.name}.` : ""}`)])));
}

const THEMES = { harbor: "Harbor", fog: "Fog", rust: "Rust", kelp: "Kelp", aurora: "Aurora" };
function themeTile() {
  return region("theme", [S.settings.theme, S.settings.language], () => h("section.tile", h("div.pad", h("h1", "Colours"),
    h("div.themes", Object.entries(THEMES).map(([id, name]) => h("button", { "data-theme": id, "aria-pressed": S.settings.theme === id, onclick: () => set({ theme: id }) },
      h("span.swatch", ["photos", "videos", "documents", "programs", "signal"].map((c) => {
        const i = h("i");
        i.style.background = `var(--${c})`;
        return i;
      })), name))),
    h("label.field", h("span", "Language"), select([["", "English"], ["hi", "हिन्दी"]], S.settings.language, async (x) => { if (await set({ language: x })) location.reload(); })),
    h("p.dim", "The translation is a draft. Some messages stay English."))));
}

async function signOut() {
  if (await ask({ title: "Sign out?", text: "Your files stay on Telegram. Sign in again to get them back.", ok: "Sign out", danger: true })) await act("sign-out");
}

function accountTile() {
  return region("account", [S.user, S.sync.at && when(S.sync.at), S.sync.error, S.settings.data_dir], () => h("section.tile", h("div.pad", h("h1", "Account"),
    h("p.who", S.user ? `${S.user.name}${S.user.username ? ` (@${S.user.username})` : ""}` : ""),
    h("p", { class: S.sync.error ? "bad" : "dim" }, S.sync.error || `File list last synced ${S.sync.at ? when(S.sync.at) : "never"}. Other computers signed in to this account see the same files.`),
    h("p.dim", `Settings, file list and log are in ${S.settings.data_dir}`),
    h("div.row", button("Sync now", () => act("sync", {}, "Synced")), button("Check for missing files", async () => {
      const o = await act("check");
      if (o) toast(o.dropped.length ? `${count(o.dropped.length, "file")} had been deleted on Telegram` : "Every file is in place");
    }), button("Sign out", signOut, "danger"), button("Quit VaultMesh", () => act("quit"))))));
}

let health = null;
let traffic = {};
async function loadHealth() {
  fetch("/api/traffic").then((x) => x.json()).then((x) => { traffic = x; draw(); }).catch(() => {});
  const r = await fetch("/api/health");
  if (r.ok) health = await r.json();
  draw();
}

function integrityTile() {
  const s = S.settings;
  return region("integrity", [S.health, s.scrub_mb_day], () => h("section.tile", h("div.pad", h("h1", "Integrity"),
    h("p.dim", "VaultMesh keeps a fingerprint of every file it stores. In the background it downloads a little each day and compares, oldest check first."),
    h("p", S.health.at ? `${count(S.health.checked, "stored part")} checked, last ${when(S.health.at)}.` : "No background check has run yet."),
    h("label.field", h("span", "Check each day"), select([[0, "Nothing"], [100, "100 MB"], [500, "500 MB"], [2048, "2 GB"], [10240, "10 GB"]], s.scrub_mb_day, (v) => set({ scrub_mb_day: +v }))),
    h("div.row", button("Check everything now", async () => {
      if (await ask({ title: "Check every file now?", text: `This downloads ${size(S.stats.bytes)}.`, ok: "Check everything" })) await verify(["/"]);
    })))));
}

const fileRow = (r, extra) => h("div.chat", chip(r), h("span.name", { title: S.settings.privacy ? "" : r.path }, r.path), h("span.dim", extra), button("Show", () => reveal(r.path), "plain"));

function duplicatesTile() {
  const groups = health?.duplicates;
  return region("duplicates", [groups, S.settings.privacy], () => {
    const waste = (groups || []).reduce((a, g) => a + g[0].size * (g.length - 1), 0);
    return h("section.tile", h("div.pad", h("h1", "Duplicates"),
      !groups ? h("p.dim", "Looking.") : !groups.length ? h("p.dim", "No file is stored twice.") : [
        h("p", `${size(waste)} is stored more than once.`),
        h("p.dim", "Merging keeps every file where it is, but stores the contents once. The copy that stays is checked first."),
        h("div.row", button("Merge duplicates", async () => {
          const o = await act("merge-duplicates");
          if (o) toast(`${count(o.merged, "duplicate")} merged, ${size(o.freed)} freed`);
          await loadHealth();
        }, "main")),
        h("div.chats", groups.map((g) => g.map((r) => fileRow(r, size(r.size)))))]));
  });
}

function trafficTile() {
  const live = S.speeds.some(([a, b]) => a || b) ? S.speeds : null;
  return region("traffic", [traffic, live], () => {
    const svg = (tag, more) => { const e = document.createElementNS("http://www.w3.org/2000/svg", tag); for (const [k, v] of Object.entries(more)) e.setAttribute(k, v); return e; };
    const day = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    const most = Math.max(1, ...Object.values(traffic).map(([a, b]) => a + b)), start = new Date();
    start.setDate(start.getDate() - 7 * 25 - ((start.getDay() + 6) % 7));
    const map = svg("svg", { viewBox: "0 0 338 91", class: "heat", role: "img", "aria-label": "Amount moved on each of the last 180 days" });
    for (let i = 0, d = new Date(start); d <= new Date(); i++, d.setDate(d.getDate() + 1)) {
      const [a, b] = traffic[day(d)] || [0, 0], level = a + b ? 0.25 + 0.75 * Math.sqrt((a + b) / most) : 0;
      const box = svg("rect", { x: Math.floor(i / 7) * 13, y: (i % 7) * 13, width: 11, height: 11, rx: 2, class: level ? "some" : "", "fill-opacity": level || 1 }), tip = svg("title", {});
      tip.textContent = `${d.toLocaleDateString()}: ${size(a)} up, ${size(b)} down`;
      box.append(tip);
      map.append(box);
    }
    const line = (k) => { const top = Math.max(1, ...S.speeds.flat()); return S.speeds.map((x, i) => `${(i / (S.speeds.length - 1)) * 340},${60 - (x[k] / top) * 56}`).join(" "); };
    const sum = Object.values(traffic).reduce((a, x) => [a[0] + x[0], a[1] + x[1]], [0, 0]);
    let graph = null;
    if (live) {
      graph = svg("svg", { viewBox: "0 0 340 62", class: "speed", role: "img", "aria-label": "Speed over the last 90 seconds" });
      graph.append(svg("polyline", { points: line(0), class: "up" }), svg("polyline", { points: line(1), class: "down" }));
    }
    return h("section.tile", h("div.pad", h("h1", "Traffic"), map, h("p.dim", `${size(sum[0])} up and ${size(sum[1])} down on this computer so far. Point at a day to see it.`),
      graph && [h("h2", "Last 90 seconds"), graph, h("div.row", h("span.up", "Up"), h("span.down", "Down"), h("span.dim", `highest ${size(Math.max(...S.speeds.flat()))}/s`))]));
  });
}

function spaceTile() {
  const x = health?.space;
  return region("space", [x], () => {
    const row = (label, n, note) => h("div.row.spread", h("span", label, note && h("small.dim", ` ${note}`)), h("span", size(n)));
    const all = x ? x.live + x.older : 0;
    return h("section.tile", h("div.pad", h("h1", "Space"), !x ? h("p.dim", "Looking.") : [
      row("Your files", x.live), x.older > 0 && row("Trash and earlier versions", x.older), x.shared > 0 && row("Saved by storing equal pieces once", x.shared), x.compressed > 0 && row("Saved by compression", x.compressed),
      row("Stored on Telegram", x.stored, `in ${count(x.messages, "message")}`), all > 0 && x.stored < all && h("p.dim", `That is ${Math.round((1 - x.stored / all) * 100)}% less than the files themselves.`)]));
  });
}

function biggestTile() {
  return region("biggest", [health?.biggest, S.settings.privacy], () => h("section.tile", h("div.pad", h("h1", "Biggest files"),
    h("div.chats", (health?.biggest || []).map((r) => fileRow(r, `${size(r.size)}, ${when(r.mtime)}`))))));
}

// ---------------------------------------------------------------- safety

let safety = null, devices = null;
let access = null;
async function loadSafety() {
  fetch("/api/audit").then((x) => x.json()).then((x) => { access = x; draw(); }).catch(() => {});
  devices = null;
  const r = await fetch("/api/safety");
  if (r.ok) safety = await r.json();
  draw();
  devices = (await call("devices").catch(() => ({ rows: [] }))).rows;
  draw();
}

function backupTile() {
  const b = S.backups, s = S.settings;
  return region("backup", [b.rows, !!b.running, s.backup_minutes, safety?.usual], () => {
    const have = new Set(b.rows.map((x) => x.from.toLowerCase()));
    const add = async (folder, git = false) => { const o = folder && await act("backup-add", { folder, git }); if (o) toast(`Copies go to ${o.to}`); };
    return h("section.tile", h("div.pad", h("h1", "Back up folders"),
      h("p.dim", "New and changed files in these folders are copied to Telegram within a minute or so. Deleting a file on this computer never deletes its copy, and changed files keep their earlier versions for a year. A disk on USB is copied whenever you plug it in. A Git repository is stored as one file with its history; changes that are not committed are not in it."),
      b.rows.length > 0 && h("div.chats", b.rows.map((x) => h("div.chat", h("span.name", { title: S.settings.privacy ? "" : x.from }, x.from,
        h("small", { class: x.problem ? "bad" : "" }, x.problem || (x.waiting ? "Waits until this disk is plugged in" : x.git && x.at ? `Whole history, last checked ${when(x.at)}` : x.at ? `${count(x.files, "file")}, last checked ${when(x.at)}` : "Waiting for the first run"))),
        button("Show", () => reveal(x.to), "plain"), button("As it was on a day", () => asOf({ path: x.to, name: x.to.split("/").pop() }), "plain"), button("Stop", () => act("backup-drop", { id: x.id }, "Stopped. The copies stay."), "plain")))),
      h("div.row", (safety?.usual || []).filter((f) => !have.has(f.path.toLowerCase())).map((f) => button(f.name, () => add(f.path))),
        button("Choose a folder", async () => add(await pickFolder("Folder to back up")), b.rows.length ? "" : "main"), button("Git repository", async () => add(await pickFolder("Repository to back up"), true))),
      b.rows.length > 0 && h("div.row", button("Back up now", () => act("backup-now", {}, "Backup started"), "main", { disabled: !!b.running }),
        h("label.field", h("span", "Look at everything"), select([[1, "Every minute"], [15, "Every 15 minutes"], [60, "Every hour"], [360, "Every 6 hours"], [1440, "Once a day"]], s.backup_minutes, (v) => set({ backup_minutes: +v })))),
      h("p.dim", "Folders like node_modules and temporary files are left out. A file named .driveignore can leave out more, with the same rules as .gitignore.")));
  });
}

function listsTile() {
  const rows = safety?.lists;
  return region("lists", [rows, S.settings.list_backups], () => h("section.tile", h("div.pad", h("h1", "Go back in time"),
    h("p.dim", "A copy of the file list is kept on this computer every day. Going back returns every file and folder to where it was. Files that left Telegram since then cannot come back."),
    !rows ? h("p.dim", "Looking.") : !rows.length ? h("p.dim", "No copy yet. The first one is made a few minutes after starting.")
      : h("div.chats", rows.map((x) => h("div.chat", h("span.name", x.label || new Date(x.at * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }), x.label && h("small", new Date(x.at * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }))),
        x.label && button("Remove", async () => { await act("forget-list", { name: x.name }); await loadSafety(); }, "plain"), button("Go back to this", async () => {
        if (!await ask({ title: "Go back to this list?", text: "Anything added since goes to the trash. The list as it is now is saved first, so you can return to it.", ok: "Go back" })) return;
        const o = await act("restore-list", { name: x.name });
        if (o) toast(`${count(o.restored, "item")} restored${o.missing_count ? `, ${o.missing_count} no longer on Telegram` : ""}`);
        await loadSafety();
      })))),
    h("div.row", button("Save a copy now", async () => {
      const got = await ask({ title: "Save the list as it is now", text: "A copy with a name stays until you remove it.", ok: "Save", fields: [{ label: "Name, or leave it empty", value: "" }] });
      if (!got) return;
      await act(got[0].trim() ? "name-list" : "save-list", got[0].trim() ? { label: got[0] } : {}, "Saved");
      await loadSafety();
    }),
      h("label.field", h("span", "Keep"), select([[0, "None"], [7, "7 copies"], [30, "30 copies"], [90, "90 copies"], [365, "365 copies"]], S.settings.list_backups, (v) => set({ list_backups: +v })))))));
}

function saveTile() {
  return region("save", [S.stats.bytes, S.offline_files.count, S.offline_files.bytes], () => h("section.tile", h("div.pad", h("h1", "Copies on this computer"),
    h("p.dim", "Save everything as ordinary files, for example to a USB disk. Run it again to add what is new."),
    h("div.row", button("Save everything to a folder", async () => {
      const folder = await pickFolder("Where to save everything");
      if (folder && await ask({ title: "Save everything?", text: `Up to ${size(S.stats.bytes)} will be downloaded to ${folder}.`, ok: "Save everything" })) await act("save-copy", { path: "/", folder }, "Saving. See Transfers in Files.");
    }, "main")),
    h("p.dim", S.offline_files.count ? `${count(S.offline_files.count, "item")} kept offline, using ${size(S.offline_files.bytes)}.` : "Select a file and choose Keep offline to open it without internet."))));
}

function lockTile() {
  const v = S.vault, s = S.settings;
  return region("lock", [v, S.keys, S.recovery, s.lock_minutes, s.lock_with_screen], () => h("section.tile", h("div.pad", h("h1", "Vault lock"),
    !v.exists ? [h("p.dim", "Create a vault in Settings first. Then it can lock itself when you leave."), h("div.row", button("Open Settings", () => go("settings")))] : [
      h("p.dim", "While the vault is locked, the drive looks empty and nothing opens until the passphrase is entered."),
      h("label.field", h("span", "Lock when not used for"), select([[0, "Never"], [5, "5 minutes"], [15, "15 minutes"], [60, "1 hour"], [240, "4 hours"]], s.lock_minutes, (x) => set({ lock_minutes: +x }))),
      check("Lock together with the screen", null, s.lock_with_screen, (on) => set({ lock_with_screen: on })),
      h("p", { class: S.recovery ? "dim" : "" }, S.recovery ? "A recovery key exists for this vault." : "There is no recovery key. If you forget the passphrase, sealed files are lost."),
      h("div.row", button("Lock now", () => act("vault-lock", {}, "Vault locked"), "main"), button(S.recovery ? "Make a new recovery key" : "Make a recovery key", async () => {
        const got = await ask({ title: "Make a recovery key", text: "It opens the vault if you forget the passphrase.", ok: "Make the key", fields: [{ label: "Vault passphrase", type: "password" }] });
        const o = got && await act("recovery-key", { passphrase: got[0] });
        if (o) showSecret({ title: "Write this down", text: "It is shown only once. Keep it on paper, away from this computer.", ok: "I wrote it down", label: "Recovery key", value: o.key });
      })), h("h2", "Quicker ways in"), waysSetup(S)])));
}

function devicesTile() {
  return region("devices", [devices, S.settings.privacy], () => h("section.tile", h("div.pad", h("h1", "Devices on your account"),
    h("p.dim", "Everything signed in to your Telegram account. Sign out what you do not know."),
    !devices ? h("p.dim", "Asking Telegram.") : h("div.chats", devices.map((d) => h("div.chat", h("span.name", d.app, h("small", [d.device, d.where, d.current ? "" : `active ${when(d.active)}`].filter(Boolean).join(", "))),
      d.current ? h("span.tag", "this one") : button("Sign out", async () => {
        if (!await ask({ title: `Sign out ${d.app}?`, text: "That device will have to sign in to Telegram again.", ok: "Sign out", danger: true })) return;
        if (await act("end-device", { id: d.id }, "Signed out")) await loadSafety();
      }, "plain")))))));
}

const DID = { open: "Opened", delete: "Deleted files", empty_trash: "Emptied the trash", vault_create: "Vault created", vault_unlock: "Vault opened", vault_lock: "Vault locked", vault_change: "Passphrase changed", vault_recover: "Vault opened with the recovery key",
  vault_rotate: "Vault key replaced", recovery_key: "Recovery key made", end_device: "Device signed out", restore_list: "Went back in time", rebuild: "Lost files looked for", make_key: "Key for a program made", drop_key: "Key for a program removed", key: "A program with a wrong key",
  hook: "Notice address changed", save_copy: "Everything saved to a folder", backup_add: "Backup added", backup_drop: "Backup stopped", cast: "Played on another device", merge_duplicates: "Duplicates merged", sign_out: "Signed out", use_provider: "Storage changed", "log-damaged": "The log had been changed from outside",
  drop_orphans: "Unused messages removed", folder_protect: "Folder given a passphrase", folder_unlock: "Protected folder opened", folder_change: "Passphrase of a folder changed", folder_unprotect: "Passphrase of a folder removed", hello: "Windows Hello set up or turned off", hello_open: "Vault opened with Windows Hello", fido_add: "Security key added", fido_open: "Vault opened with a security key", fido_drop: "Security key removed" };
function accessTile() {
  return region("access", [access, S.settings.privacy], () => h("section.tile", h("div.pad", h("h1", "Who opened what"),
    h("p.dim", "Kept on this computer. Every line depends on the one before, so a changed or missing line is noticed."),
    !access?.rows.length ? h("p.dim", "Nothing yet.") : h("div.chats", access.rows.map((x) => h("div.chat", h("span.name", x.action === "open" ? x.name || "A file that is gone" : DID[x.action] || x.action, x.outcome === "refused" && h("small.bad", "Refused")), h("span.dim", when(x.at))))))));
}

function logTile() {
  return region("log", S.log, () => h("section.tile", { "aria-label": "Log" }, h("div.top", h("h1.crumbs", "Log")),
    h("div.log", S.log.length ? S.log.toReversed().map((l) => h("div", h("span.dim", new Date(l.at * 1000).toLocaleTimeString([], { hour12: false })), h("span", { class: l.error ? "bad" : "" }, l.text))) : h("p.dim", "Nothing has happened yet."))));
}

// ---------------------------------------------------------------- command palette and keys

function commands() {
  return [
    ...SPACES.map(([id, label], i) => [`Go to ${label}`, () => go(id), String(i + 1)]),
    ["Upload files", () => $("#pick").click(), "U"], ["New folder", newFolder, "N"], ["Sync now", () => act("sync", {}, "Synced")],
    S.drive.mounted ? ["Open the drive", () => act("open-drive")] : ["Mount the drive", () => act("mount")],
    S.drive.mounted && ["Unmount the drive", () => act("unmount")], ["Import from chats now", () => act("import-now")],
    ["Keep a tag on the chosen files", () => chosen().length && tagLine(chosen(), LIB)], ["Recently opened files", () => search("is:recent")], ["Files you open most", () => search("is:frequent")], ["Large files you never open", () => search("is:forgotten")],
    [S.paused ? "Resume all uploads" : "Pause all uploads", () => act("pause", { on: !S.paused })],
    S.backups.rows.length > 0 && ["Back up folders now", () => act("backup-now", {}, "Backup started")],
    S.vault.exists && ["Lock the vault", () => act("vault-lock", {}, "Vault locked")],
    ["Save a report for troubleshooting", saveReport],
    ...Object.entries(THEMES).map(([id, name]) => [`Use ${name} colours`, () => set({ theme: id })]),
    [S.settings.privacy ? "Show names again" : "Hide names (privacy mode)", togglePrivacy, "P"], ["Keyboard shortcuts", () => help(BINDINGS()), "?"], ["Quit VaultMesh", () => act("quit")],
  ].filter(Boolean);
}

const LIB = { get S() { return S; }, search: (q) => search(q), reveal: (p) => reveal(p), stage: (r, rows) => stage(r, rows, S), reload: async () => { await load(); F.preview = F.preview && F.rows.find((x) => x.id === F.preview.id) || null; draw(); }, chosen: () => chosen(), redraw: () => draw() };
const search = (q) => { space = "files"; Object.assign(F, { query: q, sel: new Set(), at: 0, preview: null }); return load(); };
function saveReport() {
  const a = h("a", { href: "/api/report", download: "vaultmesh-report.txt" });
  document.body.append(a);
  a.click();
  a.remove();
  toast("The report has no file names, keys or personal details in it.");
}

const togglePrivacy = () => set({ privacy: !S.settings.privacy });

function openPalette() {
  if (S?.status !== "ready" || S.vault.locked) return;
  const d = $("#palette"), input = h("input", { placeholder: "Search files or run a command", "aria-label": "Search files or run a command", spellcheck: false }), list = h("ul", { role: "listbox" });
  let items = [], at = 0, turn = 0;
  const run = (i) => { d.close(); items[i]?.[1](); };
  const show = () => {
    list.replaceChildren(...items.map(([label, , key], i) => h("li", { role: "option", "aria-selected": String(i === at), onclick: () => run(i) }, h("span", label), key && h("span.dim", key))));
    list.children[at]?.scrollIntoView({ block: "nearest" });
  };
  const update = async () => {
    const q = input.value.trim(), mine = ++turn;
    items = commands().filter(([l]) => l.toLowerCase().includes(q.toLowerCase()));
    at = 0;
    show();
    if (!q) return;
    const r = await fetch(`/api/list?q=${encodeURIComponent(q)}`);
    if (!r.ok) return;
    const { rows } = await r.json();
    if (mine !== turn) return;
    items = [...items, ...rows.slice(0, 12).map((x) => [x.name, () => (x.dir ? open(x.path) : open(parent(x.path)).then(() => choose(F.rows.findIndex((y) => y.path === x.path)))), parent(x.path)]),
      rows.length && [`Show all results for "${q}"`, () => search(q)]].filter(Boolean);
    show();
  };
  let latest = null;
  input.oninput = () => { latest = update().catch(() => {}); };
  input.onkeydown = (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); at = (at + (e.key === "ArrowDown" ? 1 : -1) + items.length) % (items.length || 1); show(); }
    if (e.key === "Enter") { e.preventDefault(); const was = turn; Promise.resolve(latest).then(() => was === turn && d.open && run(at)); }  // the list may still be on its way
  };
  d.replaceChildren(input, list);
  d.showModal();
  update();
}

const BINDINGS = () => bindings(S.settings.shortcuts);
const RUN = {
  ...Object.fromEntries(SPACES.map(([id]) => [`go-${id}`, () => go(id)])),
  palette: openPalette, palette2: openPalette, help: () => help(BINDINGS()), privacy: togglePrivacy, upload: () => $("#pick").click(), folder: newFolder, rename: () => rename(),
  remove: () => remove(), full: () => F.preview && fullView(F.preview), sync: () => act("sync", {}, "Synced"), pause: () => act("pause", { on: !S.paused }),
  lock: () => S.vault.exists && act("vault-lock", {}, "Vault locked"), drive: driveClick,
};
const IN_FILES = new Set(["upload", "folder", "rename", "remove", "full"]);
const fullView = (r) => stage(r, F.rows, S);

document.addEventListener("keydown", (e) => {
  if (!S || document.querySelector("dialog[open]")) return;
  const ctrl = e.ctrlKey || e.metaKey, k = e.key, keys = combo(e), what = Object.entries(BINDINGS()).find(([, x]) => x === keys)?.[0];
  const hit = (fn) => { e.preventDefault(); fn(); };
  if (what === "palette") return hit(openPalette);  // also while typing
  if (/^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement?.tagName) || S.status !== "ready" || S.vault.locked) return;
  if (what && (space === "files" || !IN_FILES.has(what))) return hit(RUN[what]);
  if (space !== "files" || e.altKey) return;
  if (ctrl) {
    const fn = { a: () => { F.sel = new Set(F.rows.map((r) => r.path)); F.preview = null; draw(); }, x: () => clip("move"), c: () => clip("copy"), v: paste }[k.toLowerCase()];
    if (fn && !(k.toLowerCase() === "c" && getSelection().toString())) hit(fn);
    return;
  }
  const onButton = document.activeElement?.tagName === "BUTTON";
  const step = (n) => choose(F.sel.size ? Math.max(0, Math.min(F.rows.length - 1, F.at + n)) : F.at, {});
  const fn = { ArrowDown: () => step(1), j: () => step(1), ArrowUp: () => step(-1), k: () => step(-1), Home: () => choose(0), End: () => choose(F.rows.length - 1),
    Enter: !onButton && (() => F.rows[F.at] && F.sel.size && activate(F.rows[F.at])), Backspace: () => (F.query || F.path !== "/") && open(F.query ? F.path : parent(F.path)),
    Escape: () => { F.sel.clear(); F.preview = null; F.clip = null; draw(); } }[k];
  if (fn) hit(fn);
});

$("#pick").onchange = (e) => { upload([...e.target.files].map((file) => ({ file, rel: file.name }))); e.target.value = ""; };
addEventListener("dragover", (e) => e.preventDefault());
addEventListener("drop", (e) => e.preventDefault());
connect();
