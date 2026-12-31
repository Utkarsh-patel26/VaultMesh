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
| 6 | Health | Integrity checks, duplicates, biggest files |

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
| P | Privacy mode: blur names and previews while sharing your screen. Explorer is not affected. |
| ? | Show this list |

Ctrl-click and Shift-click select several items. Drop files or folders from Explorer to upload them; drag a
row onto a folder to move it. Uploading a name that exists keeps both.

### Search filters

Combine words with `kind:photos` (videos, music, documents, programs, archives), `ext:pdf,docx`, `size>10mb`,
`size<1gb`, `after:2026-01-31`, `before:2026-02-28`, `sealed:no` and `in:/Folder`.

### Earlier versions

Select a file to see its earlier versions in the preview pane. *Bring back* swaps one in; the current contents
become a version. Versions expire together with the trash.

## The drive

Needs WinFsp; Settings, Drive offers it when it is missing. Copying to disk first also needs rclone. You choose the letter and the
name shown in Explorer. If the letter is taken, another one is used that time.

Copy and paste between it and any other folder. Files appear whole and at their full size, however many pieces
Telegram holds. Explorer shows a size of 1 PB because Telegram states no limit.

**Send straight to Telegram** (default): files use no space on this computer, and the copy window shows the true
upload speed. A copy is finished only when Telegram has all of it, so moving a file deletes the original only then. Files up
to 64 MB can be edited in place; copy a larger one out, change it and copy it back. If a program saves a file while
Telegram is out of reach, a copy is kept in the `unsent` folder and Health shows a warning. **Copy to disk first**: copies finish quickly and upload in the background, and
programs such as Word can edit files in place, but files take up disk space until they are uploaded. Keep originals
until Transfers is empty. Queued uploads survive a restart.

The *preview cache on disk* is off by default. Turning it on makes icons and video starts faster.

Closing the window leaves VaultMesh in the tray and the drive mounted. Quit from the tray icon or Settings.

## Vault

Settings, Vault, *Create vault*. From then on uploads are sealed: Telegram stores scrambled bytes under random
names, sizes are rounded, and the saved file list is sealed too. Files uploaded earlier stay as they were.

- **Nobody can recover the passphrase.** Write it down.
- Another computer asks for it once, then remembers the key.
- Changing the passphrase does not re-upload anything.
- Sealed files do not open in the Telegram app.
- Channels created for folders get random names while a vault exists.

## Health and protection

- **Changes on hold.** If 12 files are scrambled or renamed to unknown extensions within 5 minutes, VaultMesh stops
  accepting changes and stops syncing. Check your computer, then undo the changes or allow them. This is a safety
  net, not an antivirus, and it does not recognise every kind of attack.
- **Credentials.** You get a warning when a private key, access token or `.env` file was stored unsealed.
- **Integrity.** Every upload gets a fingerprint. VaultMesh re-downloads a little each day to compare; *Verify* checks
  one file at once.
- **Duplicates.** Merging equal files frees space on Telegram. All files stay where they are.
- **Read-only** and **speed limits** are in Settings, Copying and cache.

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
