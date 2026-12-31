@echo off
rem Needs the C++ build tools of Visual Studio 2022 or later. Writes build\VaultMeshIcons.dll. Registers nothing.
rem "build trial" writes build\Trial.dll, which asks on other names and is used by the tests.
setlocal
cd /d "%~dp0"
if not defined VCINSTALLDIR for /f "usebackq delims=" %%i in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do call "%%i\VC\Auxiliary\Build\vcvars64.bat" >nul
if not exist build mkdir build
set name=VaultMeshIcons
set more=
if "%1"=="trial" set name=Trial
if "%1"=="trial" set more=/DTRIAL
rc /nologo /fo build\overlay.res overlay.rc || exit /b 1
cl /nologo /std:c++17 /W4 /WX /O1 /MT /GS /guard:cf /EHs-c- /GR- /DUNICODE /D_UNICODE %more% /Fobuild\%name%.obj /LD overlay.cpp build\overlay.res /Febuild\%name%.dll /link /DEF:overlay.def /guard:cf /DYNAMICBASE /NXCOMPAT /Brepro advapi32.lib ole32.lib shell32.lib user32.lib uuid.lib || exit /b 1
