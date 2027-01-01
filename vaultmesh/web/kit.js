// Building blocks every part of the interface uses.

import { t } from "./words.js";

// ---------------------------------------------------------------- small helpers

export const $ = (s) => document.querySelector(s);

const SAID = new Set(["title", "placeholder", "alt", "aria-label"]);

/** h("button.main", {onclick}, "Save") */
export function h(tag, props, ...kids) {
  const [name, ...classes] = tag.split(".");
  const el = document.createElement(name);
  if (classes.length) el.className = classes.join(" ");
  if (props && (typeof props !== "object" || props instanceof Node || Array.isArray(props))) { kids.unshift(props); props = null; }
  for (const [k, given] of Object.entries(props || {})) {
    const v = SAID.has(k) ? t(given) : given;
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("--")) el.style.setProperty(k, v);
    else if (k === "class") el.className += " " + v;
    else if (k in el && k !== "list") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat(3).filter((x) => x !== null && x !== undefined && x !== false).map(t));
  return el;
}

export function size(n) {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < 4) { n /= 1024; i++; }
  return `${i && n < 100 ? n.toFixed(1) : Math.round(n)} ${units[i]}`;
}

const clock = new Intl.DateTimeFormat([], { hour: "2-digit", minute: "2-digit" });
const shortDate = new Intl.DateTimeFormat([], { day: "numeric", month: "short" });
const fullDate = new Intl.DateTimeFormat([], { day: "numeric", month: "short", year: "numeric" });

export function when(t) {
  const d = new Date(t * 1000), now = new Date();
  if (!Number.isFinite(d.getTime())) return "";
  if (d.toDateString() === now.toDateString()) return clock.format(d);
  return (d.getFullYear() === now.getFullYear() ? shortDate : fullDate).format(d);
}

export const count = (n, one, many = one + "s") => {
  const word = n === 1 ? one : many;
  return `${n.toLocaleString()} ${t(word) === word ? t(one) === one ? word : t(one) : t(word)}`;
};
export const join = (dir, name) => (dir === "/" ? "" : dir) + "/" + name;
export const parent = (p) => p.slice(0, p.lastIndexOf("/")) || "/";
export const fileUrl = (p, extra = "") => `/api/file?path=${encodeURIComponent(p)}${extra}`;

export const KINDS = {
  photos: "jpg jpeg png gif webp bmp heic heif tif tiff svg ico raw cr2 nef dng psd",
  videos: "mp4 mkv avi mov wmv flv webm m4v 3gp ts mts mpg mpeg vob",
  music: "mp3 wav flac aac ogg oga opus m4a wma aif aiff mid",
  documents: "pdf doc docx xls xlsx ppt pptx txt rtf odt ods odp csv epub mobi md json xml html srt log",
  programs: "exe msi msix apk aab dmg pkg deb rpm appimage bat cmd ps1 jar sh py js",
  archives: "zip rar 7z tar gz tgz bz2 xz zst iso img cab",
};
export const KIND = Object.fromEntries(Object.entries(KINDS).flatMap(([k, v]) => v.split(" ").map((e) => [e, k])));
export const ext = (name) => name.includes(".") ? name.split(".").pop().toLowerCase() : "";
export const paint = (r) => `var(--${r.dir ? "folder" : KIND[ext(r.name)] || "other"})`;
export const chip = (r) => h(r.dir ? "i.chip.dir" : "i.chip", { "--paint": paint(r) });

export function toast(text, bad = false) {
  const el = h("div.toast", { class: bad ? "bad" : "" }, text);
  $("#toasts").append(el);
  setTimeout(() => el.remove(), bad ? 8000 : 3500);
}

export async function call(action, args = {}) {
  const r = await fetch(`/api/do/${action}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(args) });
  const out = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(out.error || "That did not work.");
  return out;
}

/** Run an action; report failure. Resolves to undefined when it failed. */
export async function act(action, args, done) {
  try {
    const out = await call(action, args);
    if (done) toast(done);
    return out;
  } catch (e) { toast(e.message, true); }
}

/** A button that stays disabled while its work runs. */
export function button(label, work, cls = "", props = {}) {
  return h("button" + (cls && "." + cls), { type: "button", ...props, onclick: async (e) => {
    const b = e.currentTarget;
    b.disabled = true;
    try { await work(); } finally { b.disabled = false; }
  } }, label);
}

/** Ask for text (fields) or a yes/no (no fields). Resolves to the values, or null. */
export function ask({ title, text, fields = [], ok = "OK", danger = false }) {
  const d = $("#ask");
  return new Promise((resolve) => {
    const inputs = fields.map((f) => h("input", { type: "text", spellcheck: false, autocomplete: "off", ...f, label: undefined }));
    const form = h("form.pad", { method: "dialog" }, h("h2", title), text && h("p.dim", text),
      fields.map((f, i) => h("label.field", h("span", f.label), inputs[i])),
      h("div.row", h("button" + (danger ? ".danger" : ".main"), { value: "ok" }, ok), h("button.plain", { value: "", type: "button", onclick: () => d.close("") }, "Cancel")));
    d.replaceChildren(form);
    d.returnValue = "";
    d.onclose = () => {
      if (d.open) return;  // the late event of the dialog before this one
      resolve(d.returnValue === "ok" ? inputs.map((i) => i.value) : null);
      d.replaceChildren();  // passphrases must not linger in the page
    };
    d.showModal();
    if (inputs[0]) {
      inputs[0].focus();
      const dot = inputs[0].value.lastIndexOf(".");
      inputs[0].setSelectionRange?.(0, dot > 0 ? dot : inputs[0].value.length);
    }
  });
}

/** A secret shown once. Copying it empties the clipboard again after a minute, unless something else was copied since. */
export function showSecret({ title, text, label, value, ok = "Done" }) {
  const d = $("#ask"), field = h("input", { value, readOnly: true, "aria-label": label });
  const copy = button("Copy", async () => {
    try { await navigator.clipboard.writeText(value); } catch { field.select(); document.execCommand("copy"); }
    toast("Copied. The clipboard is emptied in a minute.");
    call("clear-clipboard", { value }).catch(() => {});
  });
  d.onclose = () => { if (!d.open) d.replaceChildren(); };
  d.replaceChildren(h("div.pad", h("h2", title), h("p.dim", text), h("label.field", h("span", label), field), h("div.row", button(ok, () => d.close(), "main"), copy)));
  if (!d.open) d.showModal();
  field.select();
}

/** Where a tile is chosen from fixed values. */
export function select(options, value, change) {
  return h("select", { onchange: (e) => change(e.target.value) }, options.map(([v, l]) => h("option", { value: v, selected: String(v) === String(value) }, l)));
}

export const field = (label, control) => h("label.field", h("span", label), control);
export const input = (value = "", more = {}) => h("input", { value, spellcheck: false, autocomplete: "off", ...more });
export function check(label, note, on, change) {
  return h("label.check", h("input", { type: "checkbox", checked: on, onchange: (e) => change(e.target.checked) }), h("span", label, note && h("small", note)));
}
export const set = (values, done) => act("settings", values, done);
export const pickFolder = async (title) => (await act("pick-folder"))?.path || (await ask({ title, fields: [{ label: "Full path" }], ok: "Use this folder" }))?.[0];

/** Two passphrases that must be equal, or null. */
export async function newPassphrase(options, first = []) {
  const got = await ask({ ...options, fields: [...first, { label: "New passphrase, at least 8 characters", type: "password", autocomplete: "new-password" }, { label: "Repeat it", type: "password", autocomplete: "new-password" }] });
  if (got && got.at(-1) !== got.at(-2)) { toast("The two passphrases are different.", true); return null; }
  return got;
}
