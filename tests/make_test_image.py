# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Pendrive Linux. Developed with AI assistance (Claude); see README.md.
"""make_test_image.py OUT.img.xz [MB]: a small test image (for the end-to-end checks in CI)."""
import lzma, os, sys
mb = int(sys.argv[2]) if len(sys.argv) > 2 else 8
data = b"".join(os.urandom(256 * 1024) + b"\0" * (768 * 1024) for _ in range(mb)) + b"tail"
with open(sys.argv[1], "wb") as f:
    f.write(lzma.compress(data, format=lzma.FORMAT_XZ, preset=1))
print(sys.argv[1], len(data))
