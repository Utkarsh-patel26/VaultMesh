// Other computers on this network, and the phone.

import { $, act, ask, button, check, count, h, input, select, set, size, toast, when } from "./kit.js";
import { joinNext } from "./viewer.js";

export function nearTile(S, region, { open }) {
  const n = S.lan, s = S.settings, phones = S.api_keys.filter((k) => k.phone);
  const text = async (p) => {
    let had = "";
    try { had = await navigator.clipboard.readText(); } catch { /* not allowed: typed instead */ }
    const got = await ask({ title: `Send text to ${p.name}`, text: "It appears there in Settings, Near you. What is on the clipboard is filled in.", ok: "Send", fields: [{ label: "Text", value: had.slice(0, 100000) }] });
    if (got?.[0]) await act("lan-text", { device: p.device, text: got[0] }, "Sent");
  };
  const file = async (p) => {
    const got = await ask({ title: `Send a file to ${p.name}`, text: "It goes straight to the Downloads folder there. The computers do not use the internet for it if this one has the file offline.", ok: "Send", fields: [{ label: "File on the drive", value: "/" }] });
    if (got) await act("lan-file", { device: p.device, path: got[0] }, "Sent");
  };
  const watch = async () => {
    const o = await act("party-list");
    if (!o) return;
    if (!o.rows.length) return toast("Nobody is watching. Open a film on the other computer and choose Watch together.");
    const d = $("#ask");
    d.onclose = null;
    d.replaceChildren(h("div.pad", h("h2", "Watch together"), h("div.chats", o.rows.map((r) => h("div.chat", h("span.name", r.path, h("small", r.name)), button("Join", async () => {
      const got = await act("party-join", { device: r.device });
      if (got) { d.close(); joinNext(got.path); open(got.path); }
    }, "main")))), h("div.row", button("Close", () => d.close(), "plain"))));
    d.showModal();
  };
  const pair = async () => {
    const o = await act("phone-pair", { name: "Phone" });
    if (!o) return;
    const d = $("#ask");
    d.onclose = () => { if (!d.open) d.replaceChildren(); };
    d.replaceChildren(h("div.pad", h("h2", "Scan this with the VaultMesh app"), h("p.dim", "The phone has to be on the same network. The code holds a key to all your files: show it to nobody else. It is not shown again."),
      h("img.qr", { src: `data:image/svg+xml;base64,${o.svg}`, alt: "Code to connect a phone" }), h("div.row", button("Done", () => d.close(), "main"))));
    d.showModal();
  };
  return region("near", [n, s.lan, s.lan_name, s.phone, phones], () => h("section.tile", h("div.pad", h("h1", "Near you"),
    check("Work with my other computers on this network", "They recognise each other by this drive. Files that one keeps offline reach the others without the internet, and stay sealed on the way.", s.lan, (on) => set({ lan: on })),
    s.lan && [
      h("label.field", h("span", "Name of this computer"), input(s.lan_name, { placeholder: "As the system calls it", onchange: (e) => set({ lan_name: e.target.value }) })),
      n.error && h("p.bad", n.error),
      n.peers.length ? h("div.chats", n.peers.map((p) => h("div.chat", h("span.name", p.name), button("Send text", () => text(p), "plain"), button("Send a file", () => file(p), "plain")))) : h("p.dim", "No other computer has answered yet. Switch this on there too. Windows may ask whether to allow it."),
      n.saved > 0 && h("p.dim", `${size(n.saved)} came from another computer instead of the internet.`),
      h("div.row", button("Look again", () => act("lan-look")), n.peers.length > 0 && button("Watch together", watch)),
      n.received.length > 0 && [h("h2", "Received"), h("div.chats", n.received.map((x) => h("div.chat", h("span.name", x.file || x.text.slice(0, 300), h("small", [x.from, when(x.at)].filter(Boolean).join(", "))),
        !x.file && button("Copy", async () => { try { await navigator.clipboard.writeText(x.text); toast("Copied"); } catch { toast("Click in the window and try again.", true); } }, "plain")))),
        h("div.row", button("Clear", () => act("lan-forget"), "plain"))]],
    h("h2", "Phone"),
    check("Let my phone connect on this network", "Only a phone that scanned a code from here gets in. The connection is encrypted.", s.phone, (on) => set({ phone: on })),
    s.phone && h("div.row", button("Connect a phone", pair)),
    phones.length > 0 && h("div.chats", phones.map((k) => h("div.chat", h("span.name", k.name, h("small", `Since ${when(k.at)}`)), button("Remove", () => act("drop-key", { id: k.id }, `${count(1, "phone")} removed`), "plain")))))));
}
