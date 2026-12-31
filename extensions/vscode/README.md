# VaultMesh for VS Code

Open this directory in an Extension Development Host. Run **VaultMesh: Connect** with the port of your trusted local instance. The connection uses VS Code SecretStorage. Write access is required to save. Use **VaultMesh: Browse files** to reopen the virtual folder or **VaultMesh: Forget connection** to disconnect.

Files up to 32 MiB are buffered. Refresh Explorer to see external changes. Save checks the current directory first. Concurrent changes between that check and upload can still replace a file. Only open trusted workspaces.
