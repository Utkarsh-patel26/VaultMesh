// The interface in another language. English is the key; what has no translation stays English.

let exact = null, shapes = [];
const seen = new Map(), names = new Set();

/** Names of files are never translated, even one called "Settings". */
export const mine = (...list) => { if (exact) for (const x of list) if (x) names.add(x); };

export async function speak(language) {
  if (!language) return;
  const r = await fetch(`/web/languages/${language}.json`).catch(() => null);
  if (!r?.ok) return;
  exact = await r.json();
  document.documentElement.lang = language;
  shapes = Object.entries(exact).filter(([k]) => /\{\d+\}/.test(k) && k.replace(/\{\d+\}/g, "").replace(/[^A-Za-z]/g, "").length > 2)
    .map(([k, v]) => ({ weight: k.replace(/\{\d+\}/g, "").length, order: [...k.matchAll(/\{(\d+)\}/g)].map((m) => +m[1]), to: v,
      re: new RegExp(`^${k.split(/\{\d+\}/).map((x) => x.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("([\\s\\S]*?)")}$`) }))
    .sort((a, b) => b.weight - a.weight);
}

export function t(text) {
  if (!exact || typeof text !== "string" || names.has(text)) return text;
  if (exact[text]) return exact[text];
  if (!/[A-Za-z]{2}/.test(text)) return text;
  if (seen.has(text)) return seen.get(text);
  let out = text;
  for (const s of shapes) {
    const m = s.re.exec(text);
    if (!m) continue;
    out = s.to.replace(/\{(\d+)\}/g, (_, n) => { const x = m[s.order.indexOf(+n) + 1] ?? ""; return names.has(x) ? x : exact[x] || x; });
    break;
  }
  if (seen.size > 5000) seen.clear();
  seen.set(text, out);
  return out;
}
