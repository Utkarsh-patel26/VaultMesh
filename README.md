<p align="center"><img src="vaultmesh/web/icon.png" width="112" alt=""></p>

# VaultMesh

VaultMesh keeps your files in your own Telegram account and shows them as a drive (a letter in File
Explorer, a folder on Linux and macOS) and as a fast, keyboard-friendly file browser. The engine is Python; the interface is plain HTML, CSS and
JavaScript with no build step.

> Keep a second copy of anything you cannot replace. Telegram is not a backup service.

## Start

You need Windows 10 or 11, Linux or macOS, and [uv](https://docs.astral.sh/uv/).

```powershell
uv sync --all-extras
uv run vaultmesh setup                 # optional: rclone, only for "Copy to disk first"
winget install WinFsp.WinFsp          # the driver behind the drive letter; asks for permission
.\VaultMesh.cmd                        # or: uv run vaultmesh
```

On Linux and macOS:

```sh
sudo apt install fuse3                # Linux: the driver behind the drive (Fedora: dnf, Arch: pacman -S fuse3)
brew install --cask macos-fuse-t/homebrew-cask/fuse-t   # macOS: FUSE-T; macFUSE should work too but was not tried
./vaultmesh.sh                         # macOS: or double-click VaultMesh.command
```

The first start downloads what it needs. The drive is then the folder `Personal Storage` in your home folder.

The first time, VaultMesh asks for a Telegram app key. Sign in at <https://my.telegram.org/apps>, create an
app, and paste its `api_id` and `api_hash`. Then scan the QR code with your phone, or use your phone number.

To look around without an account: `uv run vaultmesh --demo`

## What it does

| | |
|---|---|
| Drive | Any program can open, copy, rename and delete files. Files of any size; big ones are split automatically. |
| File browser | Stowage plan, previews (pictures, video, audio, PDF, text), drag and drop, search, command palette, five colour themes. |
| Trash and versions | Deleted files and replaced versions stay restorable for 7 days (adjustable). |
| Vault | Optional. Files are encrypted before leaving the computer, and tampering is detected. |
| Safety | Back up chosen folders by themselves, return to an earlier file list, save everything to a disk, lock the vault when you leave. |
| Offline | Files and folders you choose stay on this computer and open without internet. |
| Protection | Holds changes when files are altered the way ransomware does it, warns about stored credentials, checks files for damage. |
| Several computers | Sign in to the same account elsewhere and see the same files. Edits merge; nothing is overwritten. |
| Folders as channels | Optional. Each top folder gets its own private channel, or an existing channel becomes a folder. |
| Import | Lists files from Saved Messages, groups and channels, sorted by kind, without copying them. |

## Documentation

- [User guide](docs/USER-GUIDE.md): every feature, setting, shortcut and command
- [Architecture](docs/ARCHITECTURE.md): how it works, data formats, design decisions
- [Progress](PROGRESS.md): what is done, what is verified, what is next
- [Features](docs/FEATURES.md): all 160 planned features and their state
- [AGENTS.md](AGENTS.md): instructions for a coding assistant picking up the work
