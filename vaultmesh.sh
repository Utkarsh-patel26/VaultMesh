#!/bin/sh
# Starts VaultMesh on Linux and macOS. The first start downloads what it needs.
cd "$(dirname "$0")" || exit 1
PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if [ ! -x .venv/bin/python ]; then
    command -v uv >/dev/null || { echo "Install uv first: https://docs.astral.sh/uv/"; exit 1; }
    uv sync --all-extras || exit 1
fi
if [ $# -gt 0 ]; then
    exec .venv/bin/python -m vaultmesh "$@"
fi
nohup .venv/bin/python -m vaultmesh >/dev/null 2>&1 &
