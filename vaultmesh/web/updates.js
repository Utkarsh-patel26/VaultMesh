// New versions of the packaged app.

import { act, ask, button, check, h, input, set, size } from "./kit.js";

export function updatesTile(S, region) {
  const u = S.updates, s = S.settings;
  if (!u) return null;
  return region("updates", [u, s.update_from, s.update_auto], () => h("section.tile", h("div.pad", h("h1", "Updates"),
    h("p.dim", `This is version ${u.version}. A new one is used only if you signed it with your own key.`),
    !u.key && h("p.bad", "This build has no key for updates. See packaging/README.md."),
    u.key && [
      h("label.field", h("span", "Where new versions are, a folder or an https address"), input(s.update_from, { onchange: (e) => set({ update_from: e.target.value }) })),
      u.error && h("p.bad", u.error),
      u.busy && h("p", u.found && u.done ? `${size(u.done)} of ${size(u.found.size)} fetched` : "Looking for a new version."),
      u.found && h("p", h("b", `Version ${u.found.version}`)), u.found?.notes && h("p.dim", u.found.notes),
      h("div.row", u.ready && button(`Restart with version ${u.ready}`, () => act("update-use", { version: u.ready }), "main"),
        !u.ready && s.update_from && button(u.found ? "Download it" : "Look now", () => act("update-look", { get: !!u.found }), "", { disabled: u.busy }),
        u.back && button(`Go back to version ${u.back}`, async () => {
          if (await ask({ title: `Go back to version ${u.back}?`, text: "The program restarts. Your files and settings stay as they are. An older version may not know settings made since.", ok: "Go back" })) await act("update-use", { version: u.back });
        }, "plain")),
      check("Fetch new versions and install them when I quit", "Looks once a day.", s.update_auto, (on) => set({ update_auto: on }))])));
}
