import asyncio
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock


async def exercise(core):
    from sdk import ApiError, Client
    from vaultmesh import access, engine
    from vaultmesh.server import Server

    assert Path(engine.__file__).resolve().is_relative_to(core)
    engine.Config.save = lambda self: None
    engine.Drive = Mock(return_value=Mock(extra={}, unmount=AsyncMock(), view=lambda: {}, queue_view=list))
    e = engine.Engine(Path.cwd() / "demo", demo=True)
    e.config.update(auto_mount=False, letter="Z")
    server = Server(e)
    await e.start()
    try:
        await server.start()
        rw, record = access.make("demo", True)
        ro, other = access.make("reader", False)
        e.config.update(api_keys=[record, other])
        writer = Client(server.port, lambda: rw)
        reader = Client(server.port, lambda: ro)
        assert (await reader.state())["status"] == "ready"
        await writer.action("mkdir", path="/test")
        path = "/test/a & b.csv"
        row = await writer.write(path, b"a,b")
        assert (await reader.list("/test"))[0]["name"] == "a & b.csv"
        assert await reader.read(path, "bytes=1-2") == b",b"
        assert await reader.read(path) == b"a,b"
        assert "tables" in await reader.document(path)
        assert await reader.versions(row["id"]) == []
        assert "biggest" in await reader.health()
        assert "vaultmesh" in await reader.metrics()
        try:
            await reader.write(path, b"bad")
        except ApiError as exc:
            assert exc.status == 403
        else:
            raise AssertionError("Read-only permission failed")
    finally:
        await server.stop()
        await e.stop()


def test_core(tmp_path):
    root = Path(__file__).resolve().parents[1]
    core = root
    spec = json.loads((root / "docs/openapi.json").read_text())
    assert len(spec["paths"]) == 18
    subprocess.run([sys.executable, "-I", "-B", __file__, str(core), str(root)], cwd=tmp_path,
                   timeout=40, check=True)


if __name__ == "__main__":
    sys.path[:0] = sys.argv[1:]
    asyncio.run(exercise(Path(sys.argv[1])))
