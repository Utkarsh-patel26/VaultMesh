"""Loads deploy/grafana.json into a running Grafana and asks every panel's question through it:
uv run python scripts/check_grafana.py http://127.0.0.1:3000 http://127.0.0.1:9090   (a throwaway Grafana with admin/admin)"""

import base64
import json
import sys
import time
import urllib.request
from pathlib import Path

grafana, prometheus = sys.argv[1:3]
HEAD = {"Content-Type": "application/json", "Authorization": "Basic " + base64.b64encode(b"admin:admin").decode()}


def ask(path, body=None):
    q = urllib.request.Request(grafana + path, json.dumps(body).encode() if body else None, HEAD)
    with urllib.request.urlopen(q, timeout=20) as r:
        return json.load(r)


for _ in range(60):
    try:
        ask("/api/health")
        break
    except OSError:
        time.sleep(1)
source = ask("/api/datasources", {"name": "Prometheus", "type": "prometheus", "url": prometheus, "access": "proxy"})["datasource"]["uid"]
board = json.loads((Path(__file__).resolve().parents[1] / "deploy" / "grafana.json").read_text("utf-8"))
uid = ask("/api/dashboards/db", {"dashboard": {**board, "id": None}, "overwrite": True})["uid"]
bad = 0
for panel in ask(f"/api/dashboards/uid/{uid}")["dashboard"]["panels"]:
    for target in panel["targets"]:
        value = None
        for _ in range(30):  # Prometheus asks the app only every few seconds
            out = ask("/api/ds/query", {"from": "now-5m", "to": "now", "queries": [
                {"refId": "A", "datasource": {"uid": source}, "expr": target["expr"], "instant": True}]})
            frames = out["results"]["A"].get("frames") or []
            if frames and frames[0]["data"]["values"]:
                value = frames[0]["data"]["values"][-1][-1]
                break
            time.sleep(1)
        print("ok    " if value is not None else "FAILED", panel["title"], target["expr"], value, flush=True)
        bad += value is None
sys.exit(bool(bad))
