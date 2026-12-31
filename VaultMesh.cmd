@echo off
rem Double-click to start VaultMesh without a console window.
cd /d "%~dp0"
if not exist .venv\Scripts\pythonw.exe uv sync --all-extras || (pause & exit /b 1)
start "" .venv\Scripts\pythonw.exe -m vaultmesh %*
