"""Settings on this computer. Secret fields are encrypted before they reach the disk."""

import json
import os
import sys
import uuid
from pathlib import Path

from . import secrets

SECRET = {"api_hash", "session", "master_key", "disk_key", "hook_secret"}
DEFAULTS = {
    "api_id": None, "api_hash": None, "session": None, "master_key": None, "disk_key": None,
    "device": None, "account": None, "hold": None,
    "seal_uploads": False, "folder_channels": False,
    "letter": "S", "label": "Personal Storage", "mount_dir": None, "auto_mount": True, "driver_asked": False, "settled_in": False,
    "write_mode": "direct", "write_cache_gb": 10, "read_cache_mb": 0, "cache_dir": None,
    "trash_days": 7, "import_auto": True, "import_mode": "interval", "import_minutes": 30, "import_time": "03:00",
    "start_hidden": False, "theme": "harbor", "privacy": False, "read_only": False,
    "up_limit_kb": 0, "down_limit_kb": 0, "scrub_mb_day": 100,
    "lock_minutes": 0, "lock_with_screen": False, "list_backups": 30, "backups": [], "backup_minutes": 15,
    "part_mb": 512, "share_blocks": True, "hours_from": "", "hours_to": "",
    "restore_days": 0, "api_keys": [], "api_port": 0, "shortcuts": {}, "provider": None, "stores": {}, "syncs": [], "read_files": False,
    "pause_metered": True, "pause_battery": 20, "hooks": [], "hook_secret": None, "audit_head": "", "send_menu": False, "foresee": True, "lan": False, "lan_name": "", "lan_folder": "", "phone": False, "hello": None, "drives": [], "language": "", "update_from": "", "update_auto": True,
}


def home() -> Path:
    if env := os.environ.get("VAULTMESH_HOME"):
        return Path(env)
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "VaultMesh"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/VaultMesh"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "vaultmesh"


def peek(root: Path, name: str):
    """One setting, without opening the settings for real: nothing is created or repaired."""
    try:
        return json.loads((root / "config.json").read_text("utf-8")).get(name, DEFAULTS[name])
    except (OSError, ValueError, AttributeError):
        return DEFAULTS[name]


class Config:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self._file = root / "config.json"
        self._data = dict(DEFAULTS)
        self.problem: str | None = None
        self._load()
        if not self._data["device"]:
            self._data["device"] = uuid.uuid4().hex[:8]
            self.save()
        if not self._data["disk_key"]:  # for what this program keeps on this computer: list, cache, kept files
            self._data["disk_key"] = os.urandom(32).hex()
            self.save()

    def _load(self) -> None:
        if not self._file.exists():
            return
        try:
            raw = json.loads(self._file.read_text("utf-8"))
        except (OSError, ValueError):
            self._file.replace(self._file.with_suffix(".broken.json"))
            self.problem = "The settings file was unreadable. It was set aside as config.broken.json."
            return
        for k, v in raw.items():
            if k not in DEFAULTS:
                continue
            if k in SECRET and v:
                try:
                    v = secrets.reveal(v)
                except (OSError, ValueError):
                    self.problem = "Saved sign-in details belong to another Windows account. Sign in again."
                    v = None
            self._data[k] = v

    def __getitem__(self, key):
        return self._data[key]

    def update(self, **values) -> None:
        for k in values:
            if k not in DEFAULTS:
                raise KeyError(k)
        self._data.update(values)
        self.save()

    def save(self) -> None:
        out = {k: (secrets.protect(v) if k in SECRET and v else v) for k, v in self._data.items()}
        tmp = self._file.with_suffix(".tmp")
        tmp.write_text(json.dumps(out, indent=2), "utf-8")
        if sys.platform != "win32":
            tmp.chmod(0o600)
        tmp.replace(self._file)

    @property
    def cache_root(self) -> Path:
        return Path(self["cache_dir"]) if self["cache_dir"] else self.root / "cache"
