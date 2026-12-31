import json
from pathlib import Path

from scripts.benchmark import benchmark
from vaultmesh.metrics import GAUGES, prometheus


def test_privacy():
    values = {"secret.txt": 5, "untrusted": 1, "files": 12, "folders": True, "bytes": "private",
              "transfers": float("nan"), "cache_bytes": float("inf")}
    assert prometheus(values) == ("# HELP vaultmesh_files Live files\n"
                                  "# TYPE vaultmesh_files gauge\nvaultmesh_files 12\n")
    assert prometheus({}) == ""


def test_dashboard():
    dashboard = json.loads((Path(__file__).parents[1] / "deploy/grafana.json").read_text())
    series = {p["targets"][0]["expr"] for p in dashboard["panels"]}
    assert series == {"vaultmesh_" + name for name in GAUGES}
    assert all(f"{name} 1.5\n" in prometheus(dict.fromkeys(GAUGES, 1.5)) for name in series)


async def test_benchmark():
    result = await benchmark(seconds=0)
    assert result["samples"] == 1
    assert all(value > 0 for value in result.values())
