"""What happened, for later: an access log whose lines are chained by hashes, notices to addresses the owner chose (webhooks), and
how much was moved each day. The access log holds codes and file ids, never names."""

import secrets
import time
from collections import deque

from . import audit, hooks

# Actions of the server worth remembering. Everything else is reading or cosmetics.
AUDITED = {"sign_out", "delete", "empty_trash", "vault_create", "vault_unlock", "vault_change", "vault_lock", "vault_recover", "vault_rotate",
           "recovery_key", "end_device", "restore_list", "rebuild", "make_key", "drop_key", "hook", "use_provider", "save_copy", "backup_add",
           "backup_drop", "cast", "merge_duplicates", "drop_orphans", "folder_protect", "folder_unlock", "folder_change", "folder_unprotect", "hello", "hello_open",
           "fido_add", "fido_open", "fido_drop"}
DAYS = 400


class Notices:
    def __init__(self, engine):
        self.e = engine
        self.folder = engine.config.root / "audit"
        self._log: audit.Audit | None = None
        self.broken = ""
        self.speeds = deque([[0, 0]] * 90, maxlen=90)
        self._last = [0, 0]
        self._day = [0, 0]

    # ------------------------------------------------------------ access log

    def open_log(self) -> None:
        """Check the chain. The last known hash is kept with the settings: a line missing at the end is noticed too."""
        want, seen = self.e.config["audit_head"], not self.e.config["audit_head"]
        self._log = None
        try:
            extra = 0  # a crash may come between writing the last line and remembering it
            if self.folder.exists():
                for _, head in audit._lines(self.folder):
                    extra += seen
                    seen = seen or head == want
            if not seen or want and extra > 1:
                raise ValueError("lines are missing or were added")
            self._log = audit.Audit(self.folder)
        except (ValueError, KeyError, TypeError, OSError) as err:
            self.broken = str(err) or "unreadable"
            aside = self.folder.with_name(f"audit-damaged-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}")
            try:
                self.folder.rename(aside)
            except OSError:
                return
            self.e.log(f"The access log was changed from outside ({self.broken}). It was set aside as {aside.name}.", error=True)
            self.e.config.update(audit_head="")
            self._log = audit.Audit(self.folder)
            self.write("log-damaged", "error")

    def write(self, action: str, outcome: str = "ok") -> None:
        if self._log is None:
            self.open_log()
        if self._log is None:
            return
        try:
            self.e.config.update(audit_head=self._log.append(action[:64], outcome[:64], time.time()))
        except OSError as err:
            self.e.fail("Could not write the access log", err)

    def rows(self, count: int = 200) -> list[dict]:
        if not self.folder.exists():
            return []
        try:
            got = audit.last(self.folder, count)
        except (ValueError, KeyError):
            return []
        return [{"at": r["at"], "action": r["action"], "outcome": r["outcome"]} for r in reversed(got)]

    # ------------------------------------------------------------ webhooks

    def set_hook(self, id: str | None, url: str = "", names: bool = False) -> dict:
        have = [h for h in self.e.config["hooks"] if h["id"] != id]
        if url:
            if not hooks._allowed(url.strip()):
                raise ValueError("Use an https address, or http to 127.0.0.1 on this computer.")
            have.append({"id": id or secrets.token_hex(4), "url": url.strip(), "names": bool(names)})
        if not self.e.config["hook_secret"]:
            self.e.config.update(hook_secret=secrets.token_hex(32))
        self.e.config.update(hooks=have)
        self.e.emit()
        return {"secret": self.e.config["hook_secret"]}

    def tell(self, event: str, **facts) -> None:
        if targets := self.e.config["hooks"]:
            secret = (self.e.config["hook_secret"] or "").encode()
            self.e.spawn(self._send({"event": event, "at": time.time(), **facts}, [h | {"secret": lambda: secret} for h in targets]), "Could not send a notice")

    async def _send(self, event: dict, targets: list[dict]) -> None:
        for h, ok in zip(targets, await hooks.send(event, targets), strict=True):
            if not ok:
                self.e.log(f"{h['url'].split('/')[2]} did not accept a notice.", error=True)

    # ------------------------------------------------------------ traffic

    def tick(self) -> None:
        """Once a second: what was moved since."""
        if not self.e.cargo:
            return
        now = [self.e.cargo.up.moved, self.e.cargo.down.moved]
        step = [max(0, a - b) for a, b in zip(now, self._last, strict=True)]
        self._last = now
        self.speeds.append(step)
        self._day = [a + b for a, b in zip(self._day, step, strict=True)]
        if any(step):
            self.e.emit()

    async def keep_day(self) -> None:
        if any(self._day):
            days = self.e.manifest.local("traffic", {})
            today = time.strftime("%Y-%m-%d")
            days[today] = [a + b for a, b in zip(days.get(today, [0, 0]), self._day, strict=True)]
            self._day = [0, 0]
            self.e.manifest.set_local("traffic", dict(sorted(days.items())[-DAYS:]))
