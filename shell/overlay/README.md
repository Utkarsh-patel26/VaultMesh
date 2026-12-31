# Marks on icons in File Explorer

`VaultMeshIcons.dll` tells Explorer which files on the drive are kept on this computer (green tick), being sent (blue arrow) or in conflict (red).
Build it with `build.cmd`; that needs the C++ build tools of Visual Studio. Building registers nothing.

Switch it on in Settings, Drive, *Show marks on icons in File Explorer*. Windows asks for permission, because it reads the list of such extensions
for all users. The file is then copied to `C:\Program Files\VaultMesh Icons`, where only administrators can change it. Explorer reads the list when
it starts, so sign out and in again. Switching it off removes everything; the file itself goes at the next restart if Explorer still uses it.
By hand, as administrator: `regsvr32 /u "C:\Program Files\VaultMesh Icons\VaultMeshIcons.dll"`.

Windows uses only the first 15 such marks in alphabetical order. OneDrive takes 7; with several more programs of that kind some get none.

The extension asks only about letters the app has written to `HKCU\Software\VaultMesh\Icons`, waits 40 ms at most, and leaves the app alone for 5
seconds when it did not answer. `scripts/check_icons.py` registers it for real; use it only on throwaway computers.
