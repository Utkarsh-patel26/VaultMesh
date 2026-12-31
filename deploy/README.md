# VaultMesh on Raspberry Pi

Use 64-bit Raspberry Pi OS or Linux, a dedicated unprivileged account and persistent storage. Enable SSH on a trusted network. Run one of the following from a private checkout at ~/VaultMesh. Use a fresh data directory. These instructions serve the browser interface. Leave automatic drive mounting disabled in settings. No FUSE devices are passed into Docker.

## User service

Install uv and a Python 3.12 or newer runtime on the Pi. From the checkout run

```sh
uv sync --no-dev
install -d -m 700 ~/.local/share/vaultmesh ~/.config/systemd/user
install -m 644 deploy/vaultmesh.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now vaultmesh.service
```

For startup before login an administrator can enable lingering for the service user with `loginctl enable-linger USER`. Stop with `systemctl --user stop vaultmesh`.

## Docker Compose

Use Docker Engine and Compose v2 on Linux. Run `docker compose -f deploy/compose.yaml up -d --build`. Host networking lets SSH reach the app's loopback listener. There is no published port. Host networking also gives the container access to other host listeners. Keep the named state volume private. Stop with `docker compose -f deploy/compose.yaml stop`. Preserve the volume across upgrades. Back up state while stopped.

## Private browser access

On the workstation keep this SSH tunnel running, replacing operator and pi-host with your own SSH destination.

```sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8765:127.0.0.1:8765 operator@pi-host
```

Both ports must match because the application checks Host. If the local port is occupied, stop here. Never expose the listener on the LAN. The bare address returns 401 before browser authorization.

The app already maintains a private running.json in its state directory. The service suppresses the startup URL to keep it out of logs. In a private SSH session use a read-only editor with backups, history and swap disabled to view the current launch information in ~/.local/share/vaultmesh/running.json. For Docker the file is /state/running.json inside the container, available to a host administrator through the state volume. In a private browser window on the workstation open `http://127.0.0.1:8765/?ticket=<current launch value>` using the ticket field from that file. Treat the entire address as a credential. Never share it or save it in history. The app redirects to / and sets its own cookie. Close the private window and tunnel when done. Repeat after a server restart.
