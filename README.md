<p align="center"><img src="vaultmesh/web/icon.png" width="112" alt=""></p>

# VaultMesh

**Your own storage drive, kept in your own Telegram account.**

VaultMesh adds a drive to your computer, like C: or D:. Whatever you copy to it is stored in a private channel in your Telegram
account. You open, copy, rename and delete files as on any other drive. They take no lasting space on your computer.

![The VaultMesh window with a few example files](docs/images/files.png)

> **Keep a second copy of anything you cannot replace.** Telegram is not a backup service, and if you lose your Telegram account you
> lose these files too.

## Good to know first

- **The app is still called "VaultMesh" on screen** and in its commands. VaultMesh is the project's new name. They are the same program.
- **Speed depends on your internet.** Copying to the drive is an upload, and copying from it is a download.
- **You need internet** to open files, except those you marked *Keep offline*.
- **Encryption is your choice.** Files are private to your Telegram account. Turn on the *vault* in Settings if Telegram itself must not
  be able to read them. Write down the recovery key: without it and the passphrase, nobody can open the files.

## What you can do with it

| | |
|---|---|
| **Use it as a drive** | Copy and paste in File Explorer, Finder or any program. Very large files work too. |
| **Watch and look** | Play films and music, and open pictures, PDFs and documents without downloading them first. |
| **Find things** | Search by name, kind, size or date. Add tags. |
| **Undo mistakes** | Deleted files and older versions can be brought back for 7 days. You can change how long. |
| **Encrypt** | The vault locks files before they leave your computer. |
| **Back up by itself** | Choose folders, and new or changed files are copied for you. |
| **Work offline** | Keep chosen files on this computer, so they open without internet. |
| **Use several computers** | Sign in with the same Telegram account and see the same files. |
| **Use your phone** | The Android app shows your files and backs up your camera over your home Wi-Fi, while your computer is on. |

## Install it on Windows

You need Windows 10 or 11, a Telegram account and about ten minutes.

1. **Get VaultMesh.** On the GitHub page click *Code*, then *Download ZIP*. Right-click the file and choose *Extract All*.
2. **Start it.** Open the extracted folder and double-click `VaultMesh.cmd`. The first start downloads what it needs, so give it a few minutes.
3. **Connect Telegram**, as described below.
4. **Your drive appears by itself.** The first time, Windows asks for permission to install WinFsp, the free driver that makes the drive possible.
   Choose *Yes*. A drive named **Personal Storage** then shows up in File Explorer as **S:**, or another letter if S: is taken. From then on
   it is there whenever VaultMesh runs.

If it says that `winget` is missing, install *App Installer* from the Microsoft Store and start again.

## Install it on Linux or macOS

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then the driver for the drive:

```sh
sudo apt install fuse3                                  # Ubuntu and Debian. Fedora: dnf, Arch: pacman -S fuse3
brew install --cask macos-fuse-t/homebrew-cask/fuse-t   # macOS
```

Download VaultMesh, open its folder and run `./vaultmesh.sh`. On macOS you can double-click `VaultMesh.command` instead. After you connect Telegram, the
drive appears by itself as a folder called `Personal Storage` in your home folder.

## Connect Telegram, once

1. Sign in at <https://my.telegram.org/apps> with your phone number and create an app. Any name will do.
2. Telegram shows an **api_id** and an **api_hash**. Copy both into VaultMesh. Treat them like a password and never share them.
3. On your phone open Telegram, *Settings*, *Devices*, *Link Desktop Device*, and scan the code on the screen.

That is all. VaultMesh makes a private channel named *VaultMesh* for your files. **Do not delete that channel or its messages: they are your files.**

Want to look around first? Open a terminal in the VaultMesh folder and run `uv run vaultmesh --demo`. It needs no account.

## Common questions

**Can I delete the original after copying a file to the drive?**
Yes, once the copy window has closed. Files up to 4 MB may still be on their way for a few seconds. They wait safely on your computer, even if it
restarts. Keep a second copy of anything important.

**Why is copying slow?**
It is as fast as your internet upload, which is often much slower than your download. A cable or 5 GHz Wi-Fi helps.

**Does it use space on my computer?**
Not for storage. Small files wait there encrypted for a moment, 64 MB at most. Files you choose to keep offline do use space.

**I closed the window. Is the drive gone?**
No. VaultMesh keeps running next to the clock. Right-click its icon and choose *Quit* to stop it.

**Can I run games from it?**
Better not. Games read many small pieces all the time, and every piece has to come over the internet.

**What if I delete a file by mistake?**
Open *Trash* in the app and restore it.

## More

- [User guide](docs/USER-GUIDE.md): every feature, setting and shortcut
- [Android app](mobile/android/README.md): how to build and connect it
- [Run it on a server](deploy/README.md): for a home server or Raspberry Pi
- [All features](docs/FEATURES.md) and their state

For developers: [Architecture](docs/ARCHITECTURE.md), [API](docs/API.md), [Progress](PROGRESS.md) and [AGENTS.md](AGENTS.md).

## Owner

Made by Utkarsh Patel. This is private software, all rights reserved. See [LICENSE](LICENSE). VaultMesh is not made or endorsed by Telegram.
