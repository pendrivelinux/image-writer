#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Pendrive Linux. Developed with AI assistance (Claude); see README.md.
# Build "PendriveLinux Image Writer.app" on a Mac (Apple silicon builds an arm64 app, Intel an x86_64 app).
# Needs Python 3.9+ from python.org (it includes Tk). Homebrew Python needs: brew install python-tk
# The app is not signed: the first time, right-click it and choose Open (see README).
set -eu
cd "$(dirname "$0")"
python3 -c 'import tkinter' 2>/dev/null || { echo "Tkinter is missing (use Python from python.org, or brew install python-tk)"; exit 1; }
python3 -m venv .venv-build
. .venv-build/bin/activate
pip install --quiet --upgrade pip "pyinstaller>=6"
pyinstaller --noconfirm --clean --windowed \
  --name "PendriveLinux Image Writer" \
  --osx-bundle-identifier com.pendrivelinux.imagewriter \
  --icon assets/icon.icns \
  --add-data "assets:assets" \
  plx_installer.py
VER=$(python3 -c 'import plxwriter; print(plxwriter.VERSION)')
ARCH=$(uname -m)
mkdir -p release
OUT="release/pendrivelinux-image-writer-$VER-macos-$ARCH.zip"
rm -f "$OUT"
ditto -c -k --sequesterRsrc --keepParent "dist/PendriveLinux Image Writer.app" "$OUT"
echo "Built $OUT"
