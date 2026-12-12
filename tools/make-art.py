# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Pendrive Linux. Developed with AI assistance (Claude); see README.md.
"""Render the "easy as 1, 2, 3" step badges into assets/ (normal and @2x for high-DPI screens).
    badgeN.png       the step you're on (amber)
    badgeN-dim.png   a step you haven't reached yet (grey)
    badge-done.png   a finished step (amber with a check mark)
    ...-dark.png     the same three for the dark theme: PendriveLinux gold (#efbd39) on navy (#071d39)
python3 tools/make-art.py [FONT.ttf]   Needs Pillow. Default font: Archivo Black (SIL OFL); only the pictures ship."""
import os, sys
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(os.path.dirname(HERE), "assets")
FONT = sys.argv[1] if len(sys.argv) > 1 else "/usr/share/fonts/truetype/google-fonts/ofl/archivoblack/ArchivoBlack-Regular.ttf"
SIZE = 30                                  # badge diameter at normal size, in pixels
LIGHT = {"top": (255, 194, 51), "bottom": (247, 140, 0), "ink": (24, 24, 27),
         "ring": (203, 207, 214), "dim": (156, 163, 175)}
DARK = {"top": (245, 202, 82), "bottom": (233, 177, 44), "ink": (7, 29, 57),          # gold, navy ink
        "ring": (61, 90, 128), "dim": (143, 165, 192)}
SS = 4                                     # draw 4x larger, then shrink: smooth edges


def disc(px, lit, P):
    big = px * SS
    img = Image.new("RGBA", (big, big))
    if lit:
        grad = Image.new("RGBA", (big, big))
        g = ImageDraw.Draw(grad)
        for y in range(big):
            t = y / (big - 1)
            g.line([(0, y), (big, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(P["top"], P["bottom"])) + (255,))
        mask = Image.new("L", (big, big))
        ImageDraw.Draw(mask).ellipse([0, 0, big - 1, big - 1], fill=255)
        img.paste(grad, (0, 0), mask)
    else:
        ring = max(SS * 2, big // 14)
        ImageDraw.Draw(img).ellipse([ring // 2, ring // 2, big - 1 - ring // 2, big - 1 - ring // 2],
                                    outline=P["ring"] + (255,), width=ring)
    return img


def badge(n, px, lit, P):
    img = disc(px, lit, P)
    big = px * SS
    font = ImageFont.truetype(FONT, int(big * 0.56))
    ImageDraw.Draw(img).text((big / 2, big / 2 + big * 0.02), str(n), font=font, anchor="mm",
                             fill=(P["ink"] if lit else P["dim"]) + (255,))
    return img.resize((px, px), Image.LANCZOS)


def done(px, P):
    img = disc(px, True, P)
    big = px * SS
    w = int(big * 0.11)
    ImageDraw.Draw(img).line([(big * 0.29, big * 0.52), (big * 0.44, big * 0.67), (big * 0.72, big * 0.36)],
                             fill=P["ink"] + (255,), width=w, joint="curve")
    return img.resize((px, px), Image.LANCZOS)


if __name__ == "__main__":
    for P, theme in ((LIGHT, ""), (DARK, "-dark")):
        for scale, sfx in ((1, ""), (2, "@2x")):
            px = SIZE * scale
            for n in (1, 2, 3):
                badge(n, px, True, P).save(os.path.join(OUT, "badge%d%s%s.png" % (n, theme, sfx)), optimize=True)
                badge(n, px, False, P).save(os.path.join(OUT, "badge%d-dim%s%s.png" % (n, theme, sfx)), optimize=True)
            done(px, P).save(os.path.join(OUT, "badge-done%s%s.png" % (theme, sfx)), optimize=True)
    print("badges written to", OUT)
