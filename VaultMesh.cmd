@echo off
rem Double-click to start VaultMesh without a console window.
cd /d "%~dp0"
set "PATH=%PATH%;%LOCALAPPDATA%\Microsoft\WinGet\Links;%USERPROFILE%\.local\bin"
if not exist .venv\Scripts\pythonw.exe where uv >nul 2>nul || winget install --id astral-sh.uv -e
if not exist .venv\Scripts\pythonw.exe uv sync --all-extras || (pause & exit /b 1)
start "" .venv\Scripts\pythonw.exe -m vaultmesh %*
