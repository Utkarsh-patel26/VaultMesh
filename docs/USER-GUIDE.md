# User guide

## Signing in

1. **App key.** Create one at <https://my.telegram.org/apps> under API development tools. Use your own; never
   the key of an official Telegram app. It is stored encrypted with your Windows account.
2. **QR code or phone number.** If your account has two-step verification, VaultMesh asks for that password too.
3. VaultMesh creates a private channel named *VaultMesh* and keeps your files there. Do not delete messages in it.

The sign-in is remembered. Without internet, VaultMesh keeps trying and does not forget you. To revoke a
lost computer, open Telegram on your phone, then Settings, Devices.

## Workspaces

Press the number to switch.

| Key | Workspace | What it is for |
|---|---|---|
| 1 | Files | Browse, preview, upload, download |
| 2 | Trash | Restore deleted files and replaced versions |
| 3 | Channels | Folders that are channels, and imports |
| 4 | Settings | Drive, copying, vault, colours, account |
| 5 | Log | What happened, newest first |

In Files, the coloured blocks are the **stowage plan**: every item in the folder, bigger for bigger files,
coloured by kind. Click to select, double-click to open.

### Shortcuts

| Keys | Action |
|---|---|
| Ctrl K or / | Search files and run commands |
| Up, Down (or K, J), Home, End | Move |
| Enter | Open a folder or download a file |
| Backspace | Up one folder |
| U, N, F2, Delete | Upload, new folder, rename, move to trash |
| Ctrl X, C, V | Cut, copy, paste. Copies take no extra space. |
| Ctrl A, Esc | Select all, clear |
| ? | Show this list |

Ctrl-click and Shift-click select several items. Drop files or folders from Explorer to upload them; drag a
row onto a folder to move it. Uploading a name that exists keeps both.

## The drive

Needs rclone and WinFsp; Settings, Drive offers both when they are missing. You choose the letter and the
name shown in Explorer. If the letter is taken, another one is used that time.

**Send straight to Telegram** (default): the copy window shows the true upload speed and almost nothing is
written to your disk. **Copy to disk first**: copies finish quickly and upload in the background, and programs
such as Word can edit files in place. Keep originals until Transfers is empty. Queued uploads survive a restart.

Closing the window leaves VaultMesh in the tray and the drive mounted. Quit from the tray icon or Settings.

## Vault

Settings, Vault, *Create vault*. From then on uploads are sealed: Telegram stores scrambled bytes under random
names, sizes are rounded, and the saved file list is sealed too. Files uploaded earlier stay as they were.

- **Nobody can recover the passphrase.** Write it down.
- Another computer asks for it once, then remembers the key.
- Changing the passphrase does not re-upload anything.
- Sealed files do not open in the Telegram app.
- Channels created for folders get random names while a vault exists.

## Trash

Items stay for 7 days by default (Settings, 0 to 365). After that, or when you empty the trash, the messages
are deleted from Telegram for good, unless a copy still uses them. VaultMesh only ever deletes messages it sent.

## Several computers

Sign in to the same account. Changes appear within about a minute; *Sync now* is immediate. If two computers
make conflicting changes, both files are kept, one named `(conflict ...)`. If both replace the same file, the
newer one wins and the other is in the trash.

## Folders as channels

- *Give every top folder its own private channel* makes files browsable on your phone. Renaming either side
  renames the other. Off by default, because Telegram limits how many channels an account can create.
- *Make a folder* links an existing private channel. What you send there appears in the folder within two minutes.

## Import from chats

Pick chats and press *Save and import*. Files are listed under `Telegram\<chat>\<Photos, Videos, ...>`.
They point at the original messages, so they take no space. Deleting one here leaves the message alone.
Imports can repeat at an interval or once a day.

## Command line

```
vaultmesh                      open the window
vaultmesh --hidden             start in the tray
vaultmesh --browser            use your browser instead of a window
vaultmesh --demo               try it without an account
vaultmesh --data FOLDER        use another data folder
vaultmesh serve                run without a window, print the address
vaultmesh setup                download rclone
vaultmesh ls [PATH]            list a folder
vaultmesh put FILE PATH        upload
vaultmesh get PATH FILE        download
vaultmesh check                find files whose messages were deleted on Telegram
```

`ls`, `put`, `get` and `check` need the app to be closed. Prefix with `uv run` outside the virtual environment.

## Troubleshooting

| Problem | What to do |
|---|---|
| "WinFsp is missing" | Install it from Settings, Drive, or `winget install WinFsp.WinFsp` |
| Telegram asked to slow down | Normal under heavy use. VaultMesh waits and continues. |
| "Sync problem" in the bar | Settings, Account shows the reason. Your list is safe on this computer. |
| A file vanished from the drive | It may have been deleted in the Telegram channel. The log names it. |
| Messages "look missing" in the log | Most of a chat disappeared at once, so nothing was removed. Check the channel on Telegram. |

Data lives in `%LOCALAPPDATA%\VaultMesh`: `config.json`, `manifest.db`, `vaultmesh.log`, `cache\`, `bin\`.
