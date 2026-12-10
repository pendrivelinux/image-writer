# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Pendrive Linux. Developed with AI assistance (Claude); see README.md.
"""Render the "easy as 1, 2, 3" step badges into assets/ (normal and @2x for high-DPI screens).
    badgeN.png       the step you're on (amber)
    badgeN-dim.png   a step you haven't reached yet (grey)
    badge-done.png   a finished step (amber with a check mark)
python3 tools/make-art.py [FONT.ttf]   Needs Pillow. Default font: Archivo Black (SIL OFL); only the pictures ship."""
import os, sys
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(os.path.dirname(HERE), "assets")
FONT = sys.argv[1] if len(sys.argv) > 1 else "/usr/share/fonts/truetype/google-fonts/ofl/archivoblack/ArchivoBlack-Regular.ttf"
SIZE = 30                                  # badge diameter at normal size, in pixels
AMBER_TOP, AMBER_BOTTOM = (255, 194, 51), (247, 140, 0)
INK = (24, 24, 27)
GREY_RING, GREY_TEXT = (203, 207, 214), (156, 163, 175)
SS = 4                                     # draw 4x larger, then shrink: smooth edges


def disc(px, lit):
    big = px * SS
    img = Image.new("RGBA", (big, big))
    if lit:
        grad = Image.new("RGBA", (big, big))
        g = ImageDraw.Draw(grad)
        for y in range(big):
            t = y / (big - 1)
            g.line([(0, y), (big, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(AMBER_TOP, AMBER_BOTTOM)) + (255,))
        mask = Image.new("L", (big, big))
        ImageDraw.Draw(mask).ellipse([0, 0, big - 1, big - 1], fill=255)
        img.paste(grad, (0, 0), mask)
    else:
        ring = max(SS * 2, big // 14)
        ImageDraw.Draw(img).ellipse([ring // 2, ring // 2, big - 1 - ring // 2, big - 1 - ring // 2],
                                    outline=GREY_RING + (255,), width=ring)
    return img


def badge(n, px, lit):
    img = disc(px, lit)
    big = px * SS
    font = ImageFont.truetype(FONT, int(big * 0.56))
    ImageDraw.Draw(img).text((big / 2, big / 2 + big * 0.02), str(n), font=font, anchor="mm",
                             fill=(INK if lit else GREY_TEXT) + (255,))
    return img.resize((px, px), Image.LANCZOS)


def done(px):
    img = disc(px, True)
    big = px * SS
    w = int(big * 0.11)
    ImageDraw.Draw(img).line([(big * 0.29, big * 0.52), (big * 0.44, big * 0.67), (big * 0.72, big * 0.36)],
                             fill=INK + (255,), width=w, joint="curve")
    return img.resize((px, px), Image.LANCZOS)


if __name__ == "__main__":
    for scale, sfx in ((1, ""), (2, "@2x")):
        px = SIZE * scale
        for n in (1, 2, 3):
            badge(n, px, True).save(os.path.join(OUT, "badge%d%s.png" % (n, sfx)), optimize=True)
            badge(n, px, False).save(os.path.join(OUT, "badge%d-dim%s.png" % (n, sfx)), optimize=True)
        done(px).save(os.path.join(OUT, "badge-done%s.png" % sfx), optimize=True)
    print("badges written to", OUT)
