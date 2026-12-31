// Looking at files: pictures, films, music, documents. In the preview pane, or over everything as a stage.

import { $, KIND, act, button, call, count, ext, fileUrl, h, select, size, toast } from "./kit.js";

const TEXT = new Set("txt log json ini py js ts css xml yml yaml toml sh bat ps1 c h cpp java go rs sql srt vtt html".split(" "));
const DOCS = new Set("docx xlsx pptx epub csv zip tar tgz gz".split(" "));
const clock = (t) => new Date(t * 1000).toISOString().slice(t < 3600 ? 14 : 11, 19);
const none = (text) => h("p.dim", text);

export function viewOf(r, S, big = false) {
  const e = ext(r.name), kind = KIND[e], url = fileUrl(r.path);
  let el;
  if (kind === "photos" && e !== "svg") el = h("img", { src: url, alt: r.name });
  else if (kind === "videos" || kind === "music") return player(r, url, S, big);
  else if (e === "cbz" || e === "cbt") return comic(r);
  else if (e === "pdf") el = h("iframe", { src: url, title: r.name });
  else if (r.size && e === "md") return text(url, markdown);
  else if (r.size && TEXT.has(e)) return text(url, (t) => h("pre", t));
  else if (DOCS.has(e) && (e !== "gz" || r.name.endsWith(".tar.gz"))) return doc(r);
  else return none("No preview for this kind of file.");
  el.onerror = () => el.replaceWith(none("This file cannot be shown here."));
  return el;
}

function text(url, make) {
  const box = h("div.doc", none("Loading."));
  fetch(url, { headers: { Range: "bytes=0-262143" } }).then((x) => (x.ok ? x.text() : Promise.reject())).then((t) => box.replaceChildren(make(t)), () => box.replaceChildren(none("This file could not be read.")));
  return box;
}

/** The common parts of Markdown, built from elements, so nothing in a file can become code. */
function markdown(source) {
  const inline = (t) => {
    const out = [];
    let at = 0;
    for (const m of t.matchAll(/`([^`]+)`|\*\*([^*]+)\*\*|\*([^*\s][^*]*)\*|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g)) {
      out.push(t.slice(at, m.index));
      out.push(m[1] ? h("code", m[1]) : m[2] ? h("strong", m[2]) : m[3] ? h("em", m[3]) : h("a", { href: m[5], target: "_blank", rel: "noopener noreferrer" }, m[4]));
      at = m.index + m[0].length;
    }
    return [...out, t.slice(at)];
  };
  const box = h("article.md");
  let list = null, code = null, para = [];
  const flush = () => { if (para.length) box.append(h("p", inline(para.join(" ")))); para = []; list = null; };
  for (const line of source.split(/\r?\n/)) {
    let m;
    if (/^\s*```/.test(line)) { if (code) code = null; else { flush(); box.append(code = h("pre", "")); } }
    else if (code) code.textContent += line + "\n";
    else if ((m = /^(#{1,6})\s+(.*)/.exec(line))) { flush(); box.append(h(`h${Math.min(6, m[1].length + 1)}`, inline(m[2]))); }
    else if ((m = /^\s*(?:([-*+])|\d+[.)])\s+(?:\[([ xX])\]\s+)?(.*)/.exec(line))) {
      const tag = m[1] ? "ul" : "ol";
      if (list?.localName !== tag) { flush(); box.append(list = h(tag)); }
      list.append(h("li", m[2] && h("input", { type: "checkbox", disabled: true, checked: m[2] !== " " }), inline(m[3])));
    } else if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { flush(); box.append(h("hr")); }
    else if ((m = /^\s*>\s?(.*)/.exec(line))) { flush(); box.append(h("blockquote", inline(m[1]))); }
    else if (!line.trim()) flush();
    else { list = null; para.push(line.trim()); }
  }
  flush();
  return box;
}

function comic(r) {
  const box = h("div.doc.comic", { tabIndex: 0 }, none("Loading.")), path = encodeURIComponent(r.path);
  fetch(`/api/comic?path=${path}`).then(async (x) => { const o = await x.json(); if (!x.ok) throw new Error(o.error); return o.pages; }).then((pages) => {
    box.replaceChildren(...pages.map((p, i) => h("img", { src: `/api/comic?path=${path}&name=${encodeURIComponent(p)}`, alt: `Page ${i + 1} of ${pages.length}`, loading: "lazy" })));
    if (!pages.length) box.append(none("There are no pages in it."));
  }).catch((e) => box.replaceChildren(none(e.message)));
  return box;
}

let joined = "";
/** The player of this film follows the party that was just joined. */
export const joinNext = (path) => { joined = path; };

/** Watching together: the one who starts leads, the others follow its play, pause and seek. */
function together(r, v, extra) {
  const place = h("span");
  let timer = 0, quiet = 0;
  const stop = () => { clearInterval(timer); timer = 0; paint(); };
  const tell = async (action = "") => {
    if (!v.isConnected) { stop(); act("party-leave"); return; }
    if (action && performance.now() < quiet) return;  // our own correction, not the viewer's doing
    let o;
    try { o = await call("party-follow", { at: where(v), playing: !v.paused, action }); } catch { return; }
    if (o.leading) return;
    if (o.ended) { stop(); toast("Watching together has ended"); return; }
    quiet = performance.now() + 700;
    if (o.seek !== null) jump(v, o.seek);
    v.playbackRate = o.rate;
    if (o.playing && v.paused) v.play().catch(() => toast("Press play once, so this window may play sound."));
    if (!o.playing && !v.paused) v.pause();
  };
  const start = () => { timer = setInterval(tell, 1000); for (const [event, action] of [["play", "play"], ["pause", "pause"], ["seeked", "seek"]]) v.addEventListener(event, () => timer && tell(action)); paint(); };
  const paint = () => place.replaceChildren(timer ? button("Leave", async () => { await act("party-leave"); stop(); }) : button("Watch together", async () => {
    if (await act("party-host", { path: r.path }, "Others on this network can join now, in Settings, Near you")) { start(); tell(v.paused ? "pause" : "play"); }
  }));
  if (joined === r.path) { joined = ""; start(); } else paint();
  extra.append(place);
}

/** Choose a television or speaker on the local network. */
async function castTo(r) {
  toast("Looking for players.");
  const o = await act("cast-look");
  if (!o) return;
  if (!o.players.length) return toast("No player answered. Switch the television on, and use the same network.", true);
  const d = $("#ask");
  d.onclose = null;
  d.replaceChildren(h("div.pad", h("h2", "Play on"), h("p.dim", "While it plays, that device can fetch this one file from this computer over your network. Windows may ask whether to allow it."),
    h("div.chats", o.players.map((name, i) => h("div.chat", h("span.name", name), button("Play", async () => { if (await act("cast", { index: i, path: r.path }, `Playing on ${name}`)) d.close(); }, "plain")))),
    h("div.row", button("Cancel", () => d.close(), "plain"))));
  d.showModal();
}

function doc(r) {
  const box = h("div.doc", none("Loading."));
  fetch(`/api/document?path=${encodeURIComponent(r.path)}`).then(async (x) => { const o = await x.json(); if (!x.ok) throw new Error(o.error); return o; }).then((o) => {
    if (o.text !== undefined) box.replaceChildren(h("article.md", o.text.split("\n").map((p) => h("p", p))));
    else if (o.members) {
      box.replaceChildren(h("p.dim", count(o.members.length, "file")), h("div.chats", o.members.slice(0, 1000).map((m) => h("div.chat", h("span.name", { title: m.name }, m.name), h("span.dim", size(m.size)),
        m.size <= 4 << 20 && h("a", { href: `/api/member?path=${encodeURIComponent(r.path)}&name=${encodeURIComponent(m.name)}`, download: m.name.split("/").pop() }, "Save")))));
    } else {
      const sheets = Object.entries(o.tables), place = h("div.sheet");
      const show = (i) => {
        const rows = sheets[i]?.[1] || [], wide = Math.max(0, ...rows.slice(0, 1000).map((x) => x.length));
        place.replaceChildren(h("table", rows.slice(0, 1000).map((row) => h("tr", Array.from({ length: wide }, (_, c) => h("td", row[c] ?? ""))))), rows.length > 1000 && none(`Showing 1,000 of ${rows.length.toLocaleString()} rows.`) || "");
      };
      show(0);
      box.replaceChildren(...(sheets.length > 1 ? [select(sheets.map((_, i) => [i, `Sheet ${i + 1}`]), 0, show)] : []), place);
    }
  }).catch((e) => box.replaceChildren(none(e.message)));
  return box;
}

/** Films and music with subtitles, speed, and the place where they were left, on any computer. */
export function player(r, url, S, big = false, ended = null) {
  const film = KIND[ext(r.name)] === "videos";
  const v = h(film ? "video" : "audio", { src: url, controls: true, preload: "metadata", autoplay: big });
  const extra = h("div.row", h("label.field", h("span", "Speed"), select([0.5, 0.75, 1, 1.25, 1.5, 1.75, 2].map((x) => [x, `${x}x`]), 1, (x) => { v.playbackRate = +x; })),
    film && document.pictureInPictureEnabled && button("Small window", () => v.requestPictureInPicture().catch((e) => toast(e.message, true))));
  extra.append(button("Play on a TV", () => castTo(r)));
  if (film && S.lan.on) together(r, v, extra);
  const facts = h("p.dim"), box = h("div.player", v, extra, big && facts);
  const note = () => { const all = v.whole || v.duration, now = where(v); if (all > 300 && now > 5) call("watched", { path: r.path, at: now > all * 0.95 ? 0 : now, share: true }).catch(() => {}); };
  v.onpause = note;
  v.onended = ended;
  const gone = new MutationObserver(() => { if (!box.isConnected) { gone.disconnect(); if (!v.paused) note(); v.pause(); } });
  gone.observe(document.body, { childList: true, subtree: true });
  if (film) { subtitles(r, v, extra); sounds(r, v, extra); moments(r, v, box, extra); }
  fetch(`/api/watch?path=${encodeURIComponent(r.path)}`).then((x) => x.json()).then(({ at }) => {
    if (at > 0) extra.append(button(`Continue at ${clock(at)}`, () => { jump(v, at); return v.play(); }, "main"));
  }).catch(() => {});
  if (big && film) describe(r, v, facts);
  v.onerror = () => {
    v.replaceWith(none(film ? "This film cannot be shown here. Its format is not supported by the window." : "This cannot be played here."));
    extra.replaceChildren(...(S.drive.mounted ? [button("Open with another program", () => act("open-file", { path: r.path }), "main")] : [none("Mount the drive to open it with another player.")]));
  };
  return box;
}

// With another sound track the film arrives as a stream that begins at `v.base`, so places in it are counted from there.
const where = (v) => (v.base || 0) + v.currentTime;
export function jump(v, to) {
  if (!v.stream) { v.currentTime = to; return; }
  const on = !v.paused, base = v.base || 0, ready = [...Array(v.buffered.length).keys()].some((i) => to - base >= v.buffered.start(i) && to - base <= v.buffered.end(i));
  if (ready) { v.currentTime = to - base; return; }
  v.base = to;
  v.src = `${v.stream}&from=${to}`;
  if (on) v.play().catch(() => {});
}

const SILENT = new Set(["ac3", "eac3", "dca", "dts", "truehd", "mlp"]);
function sounds(r, v, extra) {
  const path = encodeURIComponent(r.path), url = v.src;
  fetch(`/api/film?path=${path}`).then((x) => (x.ok ? x.json() : null)).then((film) => {
    if (!film?.audio.length || (film.audio.length < 2 && !SILENT.has(film.audio[0].codec))) return;
    const choose = (i) => {
      const at = where(v), on = !v.paused, speed = v.playbackRate, plain = film.quick && +i === film.audio[0].index && !SILENT.has(film.audio[0].codec);
      v.whole = film.seconds;
      v.stream = plain ? "" : `/api/sound?path=${path}&track=${i}`;
      v.base = plain ? 0 : at;
      v.src = plain ? url : `${v.stream}&from=${at}`;
      v.addEventListener("loadedmetadata", () => { v.playbackRate = speed; if (plain) v.currentTime = at; if (on) v.play().catch(() => {}); }, { once: true });
      [...v.querySelectorAll("track")].forEach((t) => t.remove());
      if (!plain) [...extra.querySelectorAll(".subs")].forEach((x) => { x.hidden = true; });
    };
    if (SILENT.has(film.audio[0].codec)) choose(film.audio[0].index);
    if (film.audio.length > 1) extra.append(h("label.field", h("span", "Sound"), select(film.audio.map((a) => [a.index, a.label]), film.audio[0].index, choose)));
  }).catch(() => {});
}

/** Pictures along the film. Made when asked for, because each place in the film has to be read. */
function moments(r, v, box, extra) {
  const path = encodeURIComponent(r.path), get = async (make) => { const x = await fetch(`/api/frames?path=${path}${make ? "&make" : ""}`); return x.ok ? (await x.json()).rows : []; };
  const show = (rows) => v.after(h("div.moments", rows.map((m) => h("button.plain", { title: clock(m.at), "aria-label": `Go to ${clock(m.at)}`, onclick: () => jump(v, m.at) }, h("img", { src: `data:image/jpeg;base64,${m.jpeg}`, alt: "" }), h("small", clock(m.at))))));
  get(false).then((rows) => {
    if (rows.length) return show(rows);
    const b = button("Pictures of the film", async () => {
      b.disabled = true;
      const made = await get(true);
      b.remove();
      if (made.length) show(made); else toast("No pictures could be taken from this film.", true);
    });
    extra.append(b);
  }).catch(() => {});
}

function subtitles(r, v, extra) {
  const path = encodeURIComponent(r.path);
  const pick = h("select", { onchange: (e) => { [...v.textTracks].forEach((t) => { t.mode = t.id === e.target.value ? "showing" : "disabled"; }); } }, h("option", { value: "" }, "Off"));
  const field = h("label.field.subs", h("span", "Subtitles"), pick), get = h("span");
  const add = (id, label, src, on) => {
    v.append(h("track", { id, kind: "subtitles", label, src, default: on }));
    pick.append(h("option", { value: id, selected: on }, label));
    if (!field.isConnected) extra.append(field);
  };
  let have = 0;
  fetch(`/api/watch?path=${path}`).then((x) => x.json()).then((o) => { o.subtitles.forEach((s, i) => add(`side-${i}`, s.label, `/api/subtitle?path=${encodeURIComponent(s.path)}`, !have++)); }).catch(() => {}).then(async () => {
    const inside = async () => {
      const x = await fetch(`/api/film?path=${path}`);
      return x.ok ? x.json() : { subtitles: [] };
    };
    const film = await inside(), ready = (f) => f.subtitles.filter((s) => s.ready), text = film.subtitles.filter((s) => s.text);
    const show = (f) => ready(f).forEach((s) => { if (!v.querySelector(`#in-${s.index}`)) add(`in-${s.index}`, s.label, `/api/subtitle?path=${path}&index=${s.index}`, !have++); });
    show(film);
    if (text.length > ready(film).length) {
      extra.append(get);
      get.replaceChildren(button(`Get ${count(text.length, "subtitle")} from the film`, async () => {
        if (!film.quick && r.size > 200 << 20) toast(`The subtitles are spread through the film, so ${size(r.size)} is read once. You can keep watching.`);
        if (!await act("film-subtitles", { path: r.path })) return;
        get.replaceChildren(h("span.dim", "Reading subtitles. See Transfers."));
        while (get.isConnected) {
          await new Promise((ok) => setTimeout(ok, 1500));
          const now = await inside();
          if (ready(now).length >= text.length) { get.remove(); return show(now); }
        }
      }));
    }
  }).catch(() => {});
}

/** What the film is, and whether this computer decodes it in hardware. */
async function describe(r, v, facts) {
  const x = await fetch(`/api/film?path=${encodeURIComponent(r.path)}`).catch(() => null);
  if (!x?.ok) return;
  const { video, audio } = await x.json(), pic = video[0];
  if (!pic) return;
  const type = { h264: 'video/mp4; codecs="avc1.640028"', hevc: 'video/mp4; codecs="hvc1.1.6.L120.90"', av1: 'video/mp4; codecs="av01.0.08M.08"', vp9: 'video/webm; codecs="vp09.00.40.08"', vp8: 'video/webm; codecs="vp8"' }[pic.codec];
  const can = type && await navigator.mediaCapabilities?.decodingInfo({ type: "file", video: { contentType: type, width: pic.width, height: pic.height, bitrate: 8e6, framerate: 30 } }).catch(() => null);
  facts.textContent = [`${pic.width} x ${pic.height}, ${pic.codec}.`, can && (can.supported ? (can.powerEfficient ? "Decoded by the graphics hardware." : "Decoded by the processor.") : "This window cannot decode it; use another player."),
    audio.length > 1 && `${audio.length} audio tracks (${audio.map((a) => a.label).join(", ")}). Choose one under Sound.`].filter(Boolean).join(" ");
}

/** One file over everything, with its neighbours of the same kind next to it. */
export function stage(row, rows, S) {
  const d = $("#stage"), kind = KIND[ext(row.name)], group = rows.filter((r) => !r.dir && KIND[ext(r.name)] === kind);
  let at = Math.max(0, group.findIndex((r) => r.id === row.id)), mix = false;
  const plays = kind === "videos" || kind === "music";
  const place = h("div.view", { tabIndex: -1 }), title = h("h2.crumbs"), list = h("div.queue");
  const next = () => (mix && group.length > 2 ? go((at + 1 + Math.floor(Math.random() * (group.length - 1))) % group.length) : at < group.length - 1 && go(at + 1));
  const go = (i) => {
    at = (i + group.length) % group.length;
    const r = group[at];
    title.textContent = r.name;
    place.replaceChildren(plays ? player(r, fileUrl(r.path), S, true, next) : viewOf(r, S, true));
    list.replaceChildren(...group.map((x, n) => h("button.plain", { "aria-current": n === at && "true", onclick: () => go(n) }, x.name)));
    list.children[at]?.scrollIntoView({ block: "nearest" });
  };
  d.replaceChildren(h("div.top", title, plays && group.length > 2 && h("label.check", h("input", { type: "checkbox", onchange: (e) => { mix = e.target.checked; } }), h("span", "Shuffle")),
    group.length > 1 && [button("Previous", () => go(at - 1)), button("Next", () => go(at + 1))], button("Close", () => d.close(), "main")),
    h("div.split", place, group.length > 1 && list));
  d.onkeydown = (e) => {
    if (/^(INPUT|SELECT|VIDEO|AUDIO)$/.test(document.activeElement?.tagName) || plays) return;
    if (e.key === "ArrowRight") go(at + 1);
    if (e.key === "ArrowLeft") go(at - 1);
  };
  d.onclose = () => d.replaceChildren();
  go(at);
  d.showModal();
  place.focus();
}
