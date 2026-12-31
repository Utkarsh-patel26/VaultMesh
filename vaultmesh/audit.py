"""One writer per private directory. Preserve a trusted head outside the log."""

import hashlib
import json
import os
from collections import deque

_START = "0" * 64


def _lines(folder):
    head = _START
    count = 0
    for index, file in enumerate(sorted(folder.glob("audit-*.jsonl"))):
        if file.name != f"audit-{index:012}.jsonl":
            raise ValueError("Missing log segment")
        with file.open("rb") as stream:
            for raw in stream:
                record = json.loads(raw)
                count += 1
                if record["previous"] != head or record["number"] != count or not raw.endswith(b"\n"):
                    raise ValueError("Broken log chain")
                head = hashlib.sha256(raw).hexdigest()
                yield record, head


def verify(folder, expected=None):
    head = _START
    for _, digest in _lines(folder):
        head = digest
    if expected is not None and expected != head:
        raise ValueError("Log head has changed")
    return head


def last(folder, count=20):
    return list(deque((row for row, _ in _lines(folder)), maxlen=count))


class Audit:
    def __init__(self, folder, rotate_bytes=4 << 20):
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.folder = folder
        self.rotate_bytes = rotate_bytes
        self.number, self.head = 0, _START
        for record, self.head in _lines(folder):
            self.number = record["number"]
        self.index = max(0, len(list(folder.glob("audit-*.jsonl"))) - 1)

    def append(self, action, outcome, at):
        if not all(isinstance(s, str) and 0 < len(s) <= 64 for s in (action, outcome)):
            raise ValueError("Supply short event codes")
        row = dict(number=self.number + 1, previous=self.head, action=action, outcome=outcome, at=float(at))
        raw = (json.dumps(row, allow_nan=False, separators=(",", ":")) + "\n").encode()
        while True:
            path = self.folder / f"audit-{self.index:012}.jsonl"
            if not path.exists() or path.stat().st_size + len(raw) <= self.rotate_bytes:
                break
            self.index += 1
        with path.open("ab") as file:
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
        self.head = hashlib.sha256(raw).hexdigest()
        self.number += 1
        return self.head
