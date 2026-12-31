# VaultMesh for Android

Files, search, films, uploads, the share menu and camera backup, over the local network. Android 8 or newer. The phone talks only to the
owner's computer, through the door in `vaultmesh/phone.py`; it has no Telegram account and no vault key.

## Install

1. Build it, with JDK 21 and the Android SDK (platform 36). `ANDROID_HOME` says where the SDK is, or `local.properties` does.

   ```powershell
   cd mobile\android
   .\gradlew assembleDebug
   ```

2. Copy `app/build/outputs/apk/debug/app-debug.apk` to the phone and open it. Android asks whether it may install apps from there.
3. On the computer: *Near you*, *Let my phone connect on this network*, *Connect a phone*. Scan the code in the app.

The first build makes a signing key in `~/.android/debug.keystore`. Keep that file: Android installs an update over the app only when the
same key signed it. With another key, uninstall first and pair again; camera files already on the drive are recognised and not sent twice.

## How it works

| File | What |
|---|---|
| `Door.kt` | The connection. Accepts one certificate, the one named in the QR code. Uploads in pieces of 1 MiB |
| `PairStore.kt` | The pairing, sealed with a key in the Android Keystore, outside phone backups |
| `Browser.kt`, `Files.kt` | The list, search, viewer and player |
| `Transfers.kt` | Uploads from the picker and the share menu, through WorkManager |
| `Backup.kt` | Camera backup of `DCIM/Camera` into `/Phone/<model>/Camera/<year-month>/` |

Rules worth keeping:

- A photo counts as saved only when the computer has a file with its name, size and date, or this phone wrote down that name before sending.
- A connection that breaks is tried again. Only a refused certificate or key ends an upload. Android reports both kinds as `SSLException`.
- One file that cannot be read never holds up the others.
- Photos go up with their location. Android removes it unless the app holds `ACCESS_MEDIA_LOCATION`.
- Nothing is ever deleted on the phone.

## Check

```powershell
.\gradlew testDebugUnitTest lintDebug
uv run python mobile/android/demo.py      # from the top folder: a throwaway computer for the emulator, prints the pairing link
```

`demo.py` also takes `--film FILE`, `--locked`, `--read-only` and `--slow-camera SECONDS`. `DemoTest` runs against it when
`VAULTMESH_DEMO_LOG` names a file with its output.

## Limits

- Only on the same network, or through the owner's own VPN. If the computer gets another address, pair again.
- An upload that breaks starts again from the beginning of that file.
- Shared files are copied inside the app until they are sent, so a large film needs that much free space.
- Android decides when background work runs. *Check now* does not wait for it, but still keeps to Wi-Fi and charging.
- Not tried on a real phone yet, nor the QR scanner with a real camera.
