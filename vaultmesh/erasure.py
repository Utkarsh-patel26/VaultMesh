"""Systematic Cauchy Reed-Solomon stripes with externally trusted checksums."""

import hashlib
from functools import cache

import numpy as np


@cache
def _field():
    exp = []
    x = 1
    for _ in range(255):
        exp.append(x)
        x <<= 1
        if x >= 256:
            x ^= 0x11D
    log = np.zeros(256, dtype=np.int32)
    log[exp] = np.arange(255)
    powers = np.array(exp, dtype=np.uint8)
    mul = powers[(log[:, None] + log) % 255]
    mul[0, :] = mul[:, 0] = 0
    return mul, powers[-log]


def _matrix(k, m, block):
    if not (1 <= k and 1 <= m and k + m <= 256 and 1 <= block <= 1 << 20):
        raise ValueError("Invalid shard count or block size")
    _, inv = _field()
    parity = inv[np.arange(k, k + m)[:, None] ^ np.arange(k)]
    return np.vstack((np.eye(k, dtype=np.uint8), parity))


def _inverse(matrix):
    mul, inv = _field()
    n = len(matrix)
    a = np.hstack((matrix, np.eye(n, dtype=np.uint8)))
    for i in range(n):
        pivot = i + np.flatnonzero(a[i:, i])[0]
        a[[i, pivot]] = a[[pivot, i]]
        a[i] = mul[inv[a[i, i]], a[i]]
        factors = a[:, i].copy()
        factors[i] = 0
        a ^= mul[factors[:, None], a[i]]
    return a[:, n:]


def _combine(row, data):
    mul, _ = _field()
    out = np.zeros_like(data[0])
    for factor, piece in zip(row, data, strict=True):
        if factor:
            out ^= mul[factor, piece]
    return out.tobytes()


def _write(stream, data):
    if stream.write(data) != len(data):
        raise OSError("Short write")


def split(source, outputs, k, m, block=65536):
    matrix = _matrix(k, m, block)
    if len(outputs) != k + m:
        raise ValueError("Provide one empty output per shard")
    hashes = [hashlib.sha256() for _ in outputs]
    size = 0
    while True:
        raw = bytearray()
        while len(raw) < k * block:
            chunk = source.read(k * block - len(raw))
            if not chunk:
                break
            raw.extend(chunk)
        if not raw:
            break
        size += len(raw)
        raw.extend(bytes(k * block - len(raw)))
        data = np.frombuffer(raw, dtype=np.uint8).reshape(k, block)
        for i, output in enumerate(outputs):
            piece = data[i].tobytes() if i < k else _combine(matrix[i], data)
            _write(output, piece)
            hashes[i].update(piece)
    return dict(k=k, m=m, block=block, size=size, hashes=[h.hexdigest() for h in hashes])


def bad_shards(inputs, info):
    bad = []
    for i, digest in enumerate(info["hashes"]):
        stream = inputs.get(i)
        if stream is not None:
            try:
                stream.seek(0)
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
                stream.seek(0)
                if actual == digest:
                    continue
            except OSError:
                pass
        bad.append(i)
    return bad


def rebuild(inputs, output, info):
    k, m, block = info["k"], info["m"], info["block"]
    matrix = _matrix(k, m, block)
    bad = bad_shards(inputs, info)
    chosen = [i for i in range(k + m) if i not in bad][:k]
    if len(chosen) < k or len(info["hashes"]) != k + m:
        raise ValueError("Insufficient verified shards")
    decode = _inverse(matrix[chosen])
    left = info["size"]
    while left > 0:
        pieces = [np.frombuffer(inputs[i].read(block), dtype=np.uint8, count=block) for i in chosen]
        for row in decode:
            piece = _combine(row, pieces)[:left]
            _write(output, piece)
            left -= len(piece)
            if not left:
                break
    return bad
