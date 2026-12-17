@echo off
rem SPDX-License-Identifier: GPL-2.0-or-later
rem Copyright (C) 2026 Pendrive Linux. Developed with AI assistance (Claude); see README.md.
rem Build release\pendrivelinux-image-writer-VERSION-windows.exe
rem Needs Python 3.12 from python.org (tick "tcl/tk and IDLE", it's on by default).
cd /d "%~dp0"
py -3.12 -c "import tkinter" || (echo Python 3.12 with Tkinter not found: install 3.12 from python.org with tcl/tk & exit /b 1)
py -3.12 -m venv --clear .venv-build || exit /b 1
call .venv-build\Scripts\activate.bat
python -m pip install --quiet --upgrade pip "pyinstaller>=6" || exit /b 1
pyinstaller --noconfirm --clean --onefile --windowed --uac-admin ^
  --name pendrivelinux-image-writer ^
  --icon assets\icon.ico ^
  --version-file version-windows.txt ^
  --add-data "assets;assets" ^
  plx_installer.py || exit /b 1
for /f %%v in ('python -c "import plxwriter; print(plxwriter.VERSION)"') do set VER=%%v
if not exist release mkdir release
copy /y dist\pendrivelinux-image-writer.exe release\pendrivelinux-image-writer-%VER%-windows.exe >nul
echo Built release\pendrivelinux-image-writer-%VER%-windows.exe
