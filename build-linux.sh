#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Pendrive Linux. Developed with AI assistance (Claude); see README.md.
# Build dist/pendrivelinux-image-writer (one file) on Linux.
# Needs: python3 (3.9+), python3-tk, python3-venv.   Debian/Ubuntu: sudo apt install python3-tk python3-venv
# Tip: build on the OLDEST Linux you want to support (the file runs on that one and newer), e.g. Debian 11 / Ubuntu 22.04.
set -eu
cd "$(dirname "$0")"
python3 -c 'import tkinter' 2>/dev/null || { echo "Tkinter is missing: sudo apt install python3-tk"; exit 1; }
python3 -m venv .venv-build
. .venv-build/bin/activate
pip install --quiet --upgrade pip "pyinstaller>=6"
pyinstaller --noconfirm --clean --onefile --windowed \
  --name pendrivelinux-image-writer \
  --add-data "assets:assets" \
  plx_installer.py
VER=$(python3 -c 'import plxwriter; print(plxwriter.VERSION)')
ARCH=$(uname -m)
mkdir -p release
cp dist/pendrivelinux-image-writer "release/pendrivelinux-image-writer-$VER-linux-$ARCH"
chmod +x "release/pendrivelinux-image-writer-$VER-linux-$ARCH"
echo "Built release/pendrivelinux-image-writer-$VER-linux-$ARCH"
