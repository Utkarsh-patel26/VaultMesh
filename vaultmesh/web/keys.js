// Folders with their own passphrase, and Windows Hello and security keys for the vault.

import { act, ask, button, h, newPassphrase, showSecret, toast, when } from "./kit.js";

/** The protected folder a path is in, if any. */
export const guardOf = (S, path) => S.keys.folders.find((g) => path === g.path || path.startsWith(`${g.path}/`));
export const isShut = (S, path) => { const g = guardOf(S, path); return !!g && !g.open && !g.off; };

/** What stands in place of a preview while the folder is locked. */
export function shut(S, path) {
  const g = guardOf(S, path), pass = h("input", { type: "password", autocomplete: "off", "aria-label": "Folder passphrase" });
  return h("form.doc", { onsubmit: async (e) => { e.preventDefault(); if (!await act("folder-unlock", { id: g.id, passphrase: pass.value }, "Folder open")) pass.select(); } },
    h("h2", "This folder is locked"), h("p.dim", `Enter the passphrase of ${g.path}, or its recovery key.`), h("label.field", h("span", "Passphrase"), pass), h("div.row", h("button.main", "Open it")));
}

export function folderKeys(S, r) {
  const g = S.keys.folders.find((x) => x.id === r.id);
  if (!g) {
    return guardOf(S, r.path) ? null : button("Give it a passphrase", async () => {
      const got = await newPassphrase({ title: `A passphrase for ${r.name}`, text: "Its files are sealed with a key of their own, on top of what Telegram sees, and open only after this passphrase. Names and sizes stay visible. Files linked from your chats stay in those chats as they are.", ok: "Protect it" });
      const o = got && await act("folder-protect", { path: r.path, passphrase: got[0] });
      if (o) showSecret({ title: "Write this down", text: "It opens the folder if you forget the passphrase. It is shown only once.", ok: "I wrote it down", label: "Recovery key", value: o.key });
    });
  }
  if (!g.open) return null;
  return [button("Lock it", () => act("folder-lock", { id: g.id }, "Folder locked")),
    button("Change passphrase", async () => {
      const got = await newPassphrase({ title: "Change the passphrase", ok: "Change it" }, [{ label: "Passphrase now", type: "password" }]);
      if (got) await act("folder-change", { id: g.id, old: got[0], new: got[1] }, "Passphrase changed");
    }),
    !g.off && button("Remove passphrase", async () => {
      const got = await ask({ title: `Remove the passphrase of ${r.name}?`, text: "Its files are stored like all others again, in the background.", ok: "Remove it", fields: [{ label: "Passphrase", type: "password" }] });
      if (got) await act("folder-unprotect", { id: g.id, passphrase: got[0] }, "The files are being stored again");
    })];
}

/** Buttons for a locked vault. */
export const waysIn = (S) => [S.keys.hello === "on" && button("Use Windows Hello", () => act("hello-open", {}, "Vault unlocked")),
  S.keys.fido.length > 0 && button("Use a security key", async () => { toast("Touch the key when it blinks."); await act("fido-open", {}, "Vault unlocked"); })];

/** Setting them up, while the vault is open. */
export const waysSetup = (S) => [
  S.keys.hello && h("div.chat", h("span.name", "Windows Hello", h("small", S.keys.hello === "on" ? "Opens the vault on this computer" : "Open the vault with your face, finger or PIN")),
    S.keys.hello === "on" ? button("Turn off", () => act("hello", { on: false }, "Turned off"), "plain")
      : button("Set up", () => { toast("Windows asks twice: once to make the key, once to try it."); return act("hello", { on: true }, "Windows Hello opens the vault now"); }, "plain")),
  ...S.keys.fido.map((k) => h("div.chat", h("span.name", k.name, h("small", `Security key, added ${when(k.at)}`)), button("Remove", async () => {
    if (await ask({ title: `Remove ${k.name}?`, text: "It no longer opens the vault. If it was stolen, also replace the vault key in Settings.", ok: "Remove it", danger: true })) await act("fido-drop", { id: k.id }, "Removed");
  }, "plain"))),
  h("div.row", button("Add a security key", async () => {
    const got = await ask({ title: "Add a security key", text: "For example a YubiKey. It opens the vault on every computer. Touch it each time it blinks. Keep the passphrase too, in case the key is lost.", ok: "Add it", fields: [{ label: "Name", value: "Security key" }] });
    if (got) await act("fido-add", { name: got[0] }, "The security key opens the vault now");
  }, "plain"))];
