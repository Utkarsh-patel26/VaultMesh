# User guide

## Signing in

1. **App key.** Create one at <https://my.telegram.org/apps> under API development tools. Use your own; never
   the key of an official Telegram app. On Windows it is stored
   encrypted with your Windows account; on Linux and macOS in a file only your account can read.
2. **QR code or phone number.** If your account has two-step verification, VaultMesh asks for that password too.
3. VaultMesh creates a private channel named *VaultMesh* and keeps your files there. Do not delete messages in it.

The sign-in is remembered. Without internet, VaultMesh still opens, shows your files, and keeps trying to
connect. To sign out a lost computer, use Safety, Devices.

## Workspaces

Press the number to switch.

| Key | Workspace | What it is for |
|---|---|---|
| 1 | Files | Browse, preview, upload, download |
| 2 | Trash | Restore deleted files and replaced versions |
| 3 | Channels | Folders that are channels, and imports |
| 4 | Settings | Drive, copying, vault, colours, account |
| 5 | Log | What happened, newest first |
| 6 | Health | Traffic, integrity checks, use of space, duplicates, biggest files |
| 7 | Safety | Folder backup, how long things stay, earlier file lists, lost files, vault lock, devices, access log |
| 8 | Library | Photos, tags, saved searches, playlists, looking inside files |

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
| F | Full view of the selected file |
| ? | Show this list |

Change them in Settings, Shortcuts.

Ctrl-click and Shift-click select several items. Drop files or folders from Explorer to upload them; drag a
row onto a folder to move it. Uploading a name that exists keeps both.

### Search filters

Combine words with `kind:photos` (videos, music, documents, programs, archives), `ext:pdf,docx`, `size>10mb`,
`size<1gb`, `after:2026-01-31`, `before:2026-02-28`, `sealed:no` and `in:/Folder`.
`is:recent`, `is:frequent` and `is:forgotten` (over 50 MB, not opened here for 90 days) use what this computer remembers
about opened files. `tag:holiday` finds tags. After you switch on *Look inside files* in Library, `text:"rent contract"`,
`taken:2026-05` and `camera:pixel` work too. *Keep this search* saves one in Library.

### Films

The preview pane plays what the browser engine can play. Subtitles named like the film (`Film.srt`, `Film.en.srt`, `.vtt`) in
the same folder are offered. *Get subtitles from the film* takes out those inside it; for MKV files the whole film is read once.
*Play on a TV* finds DLNA players on your network. *Continue at* returns to where you stopped, also on another computer. *Small window* keeps
the picture above other programs. For other formats, open the film from the drive with a player such as VLC.

### Transfers

*Pause* holds one transfer, *Pause uploads* holds all uploads, also those of the drive. Each upload can go first, normal or last. If one
breaks off, send the same file again within a day: it continues after the last complete message. A
program that is copying to the drive waits as well, and may give up after a long pause.

### Earlier versions

Select a file to see its earlier versions in the preview pane. *Bring back* swaps one in; the current contents
become a version. Versions expire together with the trash.

## Safety

- **Back up folders.** New and changed files of chosen folders are copied to `/Backup/<computer>/<folder>`. Deleting the original
  never deletes the copy. Changes are copied within a minute or so, and earlier versions stay for a year, fewer of the older ones. A USB disk is copied when
  you plug it in. *Git repository* stores the whole history as one file that `git clone` opens; uncommitted changes are not in it. Build output, `node_modules`
  and temporary files are left out. A `.driveignore` file leaves out more, with the rules of `.gitignore`.
- **How long things stay.** One period for everything, and rules for folders: deleted files, earlier versions, how many of them.
- **Find lost files.** Reads every message and lists files that are in no list. Use it when the file list is damaged.
- **Who opened what.** Openings, deletions and vault use on this computer. Changing the log from outside is noticed.
- **Go back in time.** A copy of the file list is kept on this computer each day. Going back moves everything to where it was.
  Files added since go to the trash. Files that left Telegram cannot return; *Going back in time reaches* keeps them longer. A copy with a name
  stays until you remove it.
- **Copies on this computer.** *Save everything to a folder* writes ordinary files, for example to a USB disk. Running it
  again adds what is missing.
- **Vault lock.** After some time without use, or together with the screen. A locked drive looks empty. The **recovery key**
  opens the vault when the passphrase is forgotten; keep it on paper.
- **Devices** lists everything signed in to your Telegram account. Telegram allows signing others out only 24 hours after
  signing in here.

**Keep offline** in the preview pane stores a file or a whole folder on this computer. It opens without internet and uses disk
space. Other files, uploads and deletions wait until Telegram is reachable again.

## The drive

**Linux and macOS:** the drive is a folder, `Personal Storage` in your home folder unless you choose another in Settings, Drive.
Linux needs `fuse3`; macOS needs FUSE-T. "Start when I sign in" works on all three. Some Linux desktops show no tray icons; start
VaultMesh again to get its window back.

**Windows:** needs WinFsp; Settings, Drive offers it when it is missing. Copying to disk first also needs rclone. You choose the letter and the
name shown in Explorer. If the letter is taken, another one is used that time.

Copy and paste between it and any other folder. Files appear whole and at their full size, however many pieces
Telegram holds. Explorer shows a size of 1 PB because Telegram states no limit.

**Send straight to Telegram** (default): files take no lasting space on this computer, and the copy window shows the true
upload speed. A file above 4 MB is finished only when Telegram has all of it, so moving it deletes the original only then. Files up
to 64 MB can be edited in place; copy a larger one out, change it and copy it back.

Smaller files are finished at once: an encrypted copy waits on this computer until Telegram has the file, usually a few seconds, and is
then removed. At most 64 MB wait this way. They stay visible on the drive, survive a crash or a restart, and are tried again for an hour while
Telegram is out of reach. If one still cannot be sent, a copy is kept in the `unsent` folder and Health shows a warning.

**Copy to disk first**: copies finish quickly and upload in the background, and
programs such as Word can edit files in place, but files take up disk space until they are uploaded. Keep originals
until Transfers is empty. Queued uploads survive a restart.

The *preview cache on disk* is off by default. Turning it on makes icons and video starts faster.

Closing the window leaves VaultMesh in the tray and the drive mounted. Quit from the tray icon or Settings. The VaultMesh icon on the desktop or in the
Start menu opens the window again, and starts VaultMesh if it was quit.

After the first sign-in to Telegram, VaultMesh sets itself to start when you sign in to the computer, without a window, and on Windows makes those two
icons. It does this once: turn off *Start with Windows* or delete the icons, and they stay gone. Portable copies and other data folders do neither.

### Marks on icons

In Settings, *Drive*, *Show marks on icons in File Explorer*: a green tick for files kept on this computer, a blue arrow while a file is sent, red for a
conflict. Windows asks for permission once, and shows them after you sign in again.

### New versions

Only in the packaged app, in Settings, *Updates*. Enter the folder or https address where you put new versions; `packaging/README.md` says how to
make them. The version before stays, so you can go back.

### Drives for single folders

In Settings, *Drive*, *Add one*: a folder gets a letter of its own. It follows the folder when you rename it. Removing the drive keeps the files.

## Vault

Settings, Vault, *Create vault*. From then on uploads are sealed: Telegram stores scrambled bytes under random
names, sizes are rounded, and the saved file list is sealed too. Files uploaded earlier stay as they were.

- **Nobody can recover the passphrase.** Write it down, or make a recovery key in Safety.
- Another computer asks for it once, then remembers the key.
- Changing the passphrase does not re-upload anything.
- Sealed files do not open in the Telegram app.
- Channels created for folders get random names while a vault exists.

### Quicker ways in

In Safety, *Vault lock*: Windows Hello opens the vault on this computer, a security key such as a YubiKey on every computer. Keep the passphrase.
After *Replace the vault key* both have to be set up again.

### A passphrase for one folder

Select a folder and choose *Give it a passphrase*. Its files are sealed with a key of their own in the background and open only after the
passphrase. Write down the recovery key. The folder locks when VaultMesh closes, with *Lock it*, together with the vault, or after 30 minutes unused.
Names and sizes stay visible. Copies made of the files before are not changed.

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

### Synced folders

In Safety, *Sync folders*: a folder here and one on the drive stay the same in both directions. *Folders* chooses what this computer takes part in.
If a file changed on both sides, both versions are shown and you choose. Removed files stay in the hidden folder `.vaultmesh-removed` for 30 days.

### Near you

In Settings, on every computer: *Work with my other computers on this network*. Then they fetch files from each other when one has them offline, and you
can send text and files directly. *Watch together* in a film lets another computer join; it follows play, pause and position.

### Your Android phone

The app is in `mobile/android/`; its README says how to build and install it. In Settings, *Near you*: switch on *Let my phone connect on this
network*, choose *Connect a phone* and scan the code. The phone then shows your files, plays films, and takes files from the share menu of other apps.
It reaches the computer only on the same network, while VaultMesh runs.

*Camera backup*, behind the gear in the app, copies new photos and videos into `/Phone/<model>/Camera/`, by default on Wi-Fi while charging. Allow
access to all photos, otherwise only the ones you pick are copied. Nothing is deleted on the phone.

If you lose the phone, choose *Remove* next to it under *Near you*. Its key stops working at once.

## Several storages

In Settings, *Storages*: add a disk, a network folder or a cloud set up in rclone next to Telegram. New files of a folder can go there, everything can be
kept twice, or spread in pieces so that one lost storage does no harm. *Repair* puts back what is missing.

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
vaultmesh quit                 end the one that is running
vaultmesh --browser            use your browser instead of a window
vaultmesh --demo               try it without an account
vaultmesh --data FOLDER        use another data folder
vaultmesh serve                run without a window, print the address
vaultmesh login                sign in from a terminal, with a QR code or phone number
vaultmesh setup                download rclone
vaultmesh ls [PATH]            list a folder
vaultmesh put FILE PATH        upload
vaultmesh get PATH FILE        download
vaultmesh check                find files whose messages were deleted on Telegram
```

`put` hands the file to the app when it is running. `ls`, `get` and `check` need it to be closed. Prefix with `uv run` outside the virtual environment.

## Troubleshooting

*Save a report for troubleshooting* in the command palette (Ctrl K) writes a text without file names, keys or personal
details.

| Problem | What to do |
|---|---|
| "WinFsp is missing" | Install it from Settings, Drive, or `winget install WinFsp.WinFsp` |
| Telegram asked to slow down | Normal under heavy use. VaultMesh waits and continues. |
| "Sync problem" in the bar | Settings, Account shows the reason. Your list is safe on this computer. |
| A file vanished from the drive | It may have been deleted in the Telegram channel. The log names it. |
| Messages "look missing" in the log | Most of a chat disappeared at once, so nothing was removed. Check the channel on Telegram. |

Data lives in `%LOCALAPPDATA%\VaultMesh` (Linux: `~/.local/share/vaultmesh`, macOS: `~/Library/Application Support/VaultMesh`):
`config.json`, `manifest.db`, `vaultmesh.log`, `lists`, `cache` with the offline files, `bin`.
