"""A text about this installation for asking for help. It holds no names of files or people, no keys and no addresses."""

import platform
import re
import sys
import time
from importlib.metadata import PackageNotFoundError, version

from . import __version__, tools

PACKAGES = ("telethon", "cryptg", "aiohttp", "cryptography", "mfusepy", "pywebview")
SETTINGS = ("write_mode", "write_cache_gb", "read_cache_mb", "folder_channels", "auto_mount", "trash_days", "read_only", "up_limit_kb",
            "down_limit_kb", "scrub_mb_day", "import_auto", "import_mode", "seal_uploads", "lock_minutes", "lock_with_screen",
            "list_backups", "backup_minutes")
KEPT = re.compile(r"^(The connection|Telegram asked|Drive mounted|Drive unmounted|The drive|The window|No internet|Connected|Sync failed|"
                  r"Vault|WinFsp|rclone|No tray|Import finished|Merged|Changes)")


def _line(text: str) -> str:
    """Only messages known to be harmless are quoted, and even those lose anything that looks like a path or a number."""
    if not KEPT.match(text):
        return "(left out, may name a file or a person)"
    return re.sub(r"\d{5,}", "#", re.sub(r"(?:[A-Za-z]:)?[\\\\/].*", "[path]", text))[:200]


async def write(e) -> str:
    c, stats = e.config, e.manifest.stats()
    out = [f"VaultMesh {__version__}", f"{platform.system()} {platform.release()} {platform.version()} {platform.machine()}",
           f"Python {platform.python_version()}{' (packaged)' if getattr(sys, 'frozen', False) else ''}"]
    for p in PACKAGES:
        try:
            out.append(f"{p} {version(p)}")
        except PackageNotFoundError:
            out.append(f"{p} missing")
    out += ["", f"status {e.status}, offline {e.offline}, vault {e.has_vault}, locked {e.locked}, on hold {len(e.frozen)}",
            f"files {stats['files']}, folders {stats['folders']}, bytes {stats['bytes']}, in trash {stats['trashed']}",
            f"drive mounted {bool(e.drive.mounted)}, driver {tools.winfsp_installed()}, transfers {len(e.transfers)}, "
            f"alerts {len(e.manifest.local('alerts', []))}, backups {len(c['backups'])}", ""]
    out += [f"{k} = {c[k]}" for k in SETTINGS]
    out += ["", "Recent messages"]
    out += [f"{time.strftime('%H:%M:%S', time.localtime(x['at']))} {'!' if x['error'] else ' '} {_line(x['text'])}" for x in list(e.lines)[-150:]]
    return "\n".join(out) + "\n"
