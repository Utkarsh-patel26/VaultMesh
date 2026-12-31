# Using your files from other programs

Make a key in Settings, Other programs. It is shown once; only its hash is kept. Send it with every request:

```sh
curl -H "Authorization: Bearer $VAULTMESH_KEY" "http://127.0.0.1:8765/api/list?path=/"
```

The address works on this computer only. The port changes at every start unless you set one in the same place.

| Request | Answer |
|---|---|
| `GET /api/list?path=/Folder` or `?q=kind:photos` or `?trash` | `{"rows": [...]}` |
| `GET /api/file?path=/a.txt` | the bytes; `Range` works |
| `PUT /api/file?path=/a.txt&mtime=...` | stores the body, answers with the file's row |
| `GET /api/versions?id=...`, `/api/document?path=...` | earlier versions; text or tables of a document |
| `GET /api/state`, `/api/health`, `/api/metrics` | everything the window shows; Prometheus text |
| `POST /api/do/<action>` with a JSON body | `mkdir {path}`, `move {src,dst}`, `copy {src,dst}`, `delete {paths}`, `restore {id}`, `revert {id,version}`, `sync {}`, `backup-now {}`, `verify {paths}`, `pause {on}`, `priority {id,level}` |

A key that may only read cannot use `PUT` or `POST`. Errors look like `{"error": "..."}`. The full description is
[openapi.json](openapi.json). `sdk/` holds a small Python client, `extensions/vscode/` an extension for VS Code, and
`deploy/grafana.json` a dashboard for the metrics.

## Notices

Under *Tell another program* you can add an address that hears when an upload ends. Each notice is a JSON body with the header
`X-VaultMesh-Signature: sha256=<hex>`, the HMAC-SHA256 of the raw body with the secret shown when you add the address. Names are left
out unless you allow them. The answer must come within four seconds; two more tries follow.

## Your own storage

A plugin stores files somewhere else. Put a file `plugins/mine.py` in the data folder, or publish a package with an entry point in the
group `vaultmesh.carriers`:

```python
def make(root, options):      # plain or async
    return MyCarrier(options)  # see vaultmesh/carrier/__init__.py for the methods
```

It then appears under *Store files somewhere else* on the sign-in screen. A plugin runs with every right the program has.
