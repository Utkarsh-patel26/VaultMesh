"""Disposable local phone door for the Android emulator. uv run python mobile/android/demo.py"""

import argparse
import asyncio
import hashlib
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, Mock

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True


async def run(args):
    with tempfile.TemporaryDirectory(prefix="android-demo-", dir=Path(__file__).parent / "build") as tmp:
        os.environ["VAULTMESH_HOME"] = tmp
        sys.path.insert(0, str(ROOT))
        from vaultmesh import access, engine
        from vaultmesh.server import Server

        engine.Config.save = lambda self: None
        engine.Drive = Mock(return_value=Mock(unmount=AsyncMock(), view=lambda: {}, queue_view=list, unsaved=list, extra={}))
        app = engine.Engine(Path(tmp), demo=True)
        app.config.update(auto_mount=False, letter="Z", read_only=args.read_only)
        server = Server(app)

        async def observe(request, response):
            if request.path == "/api/file":
                if request.method == "GET":
                    print("GET", response.status, request.headers.get("Range", "start"), flush=True)
                elif request.method == "PUT":
                    kind = "camera" if request.query.get("path", "").startswith("/Phone/") else "manual"
                    print("PUT", kind, response.status, request.query.get("at", "0"), flush=True)
                    if kind == "camera" and args.slow_camera:
                        await asyncio.sleep(args.slow_camera)

        async def source(data):
            yield data

        await app.start()
        try:
            await server.start()
            port = await server.phone.start("127.0.0.1", 0)
            # This fixed public dummy value is usable only with a disposable loopback demo.
            dummy = "fake_android_pairing_only"
            _, row = access.make("Emulator", True)
            row.update(phone=True, hash=hashlib.sha256(dummy.encode()).hexdigest())
            app.config.update(api_keys=[row], phone=True)
            if server.phone._runner:
                # The application is already frozen. Attach diagnostics to the handler instead.
                original = server._answer

                async def answer(req, handler):
                    response = await original(req, handler)
                    await observe(req, response)
                    return response

                server._answer = answer
            app.manifest.mkdir("/Documents")
            welcome = b"Hello from the VaultMesh demo."
            await app.receive("/Welcome.txt", source(welcome), len(welcome))
            if args.film:
                data = args.film.read_bytes()
                await app.receive("/Test film.mp4", source(data), len(data))
            if args.locked:
                await app.vault_create("only for this demo")
                await app.vault_lock()
            print(f"vaultmesh://pair?host=10.0.2.2&port={port}&pin={server.phone.pin}&key={dummy}", flush=True)
            while not (args.stop and args.stop.exists()):
                await asyncio.sleep(1)
                if args.stats:
                    photos = [n for n in app.manifest.files() if app.manifest.path_of(n).startswith("/Phone/")]
                    versions = sum(len(list(app.manifest.versions(n.id))) for n in photos)
                    args.stats.write_text(f"{len(photos)} camera files, {versions} older versions", "utf8")
        finally:
            app.config.update(phone=False)
            await server.stop()
            await app.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--film", type=Path)
    parser.add_argument("--slow-camera", type=float, default=0)
    parser.add_argument("--locked", action="store_true")
    parser.add_argument("--read-only", action="store_true")
    parser.add_argument("--stop", type=Path)
    parser.add_argument("--stats", type=Path)
    (Path(__file__).parent / "build").mkdir(exist_ok=True)
    try:
        asyncio.run(run(parser.parse_args()))
    except KeyboardInterrupt:
        pass
