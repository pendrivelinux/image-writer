# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Pendrive Linux. Developed with AI assistance (Claude); see README.md.
"""verify_device.py DEVICE IMAGE.img.xz: check that DEVICE starts with the image (zero-padded to 4096). For CI."""
import lzma, sys
dev, img = sys.argv[1], sys.argv[2]
with lzma.open(img) as f:
    want = f.read()
want += b"\0" * ((-len(want)) % 4096)
got = bytearray()
with open(dev, "rb", buffering=0) as d:
    while len(got) < len(want):
        chunk = d.read(min(1 << 20, len(want) - len(got)))
        if not chunk:
            break
        got += chunk
if bytes(got) != want:
    sys.exit("MISMATCH: %s does not hold the image (%d of %d bytes read)" % (dev, len(got), len(want)))
print("OK: %s holds the image (%d bytes)" % (dev, len(want)))
