"""Turns the pictures in the scale firmware (icons.h) and its text font into files the browser can draw with (web/assets/tft.png and tft.json).
The page then shows exactly what the 128 x 160 screen on the scale shows.

    python scripts/export_screen_assets.py path/to/Adafruit_GFX_Library/glcdfont.c
"""
import json
import re
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
text = (ROOT / "firmware/massvision_scale/icons.h").read_text(encoding="utf-8")
pictures = {}
for name, body in re.findall(r"static const uint16_t (\w+)\[[^\]]*\]\s*(?:PROGMEM)?\s*=\s*\{([^}]*)\}", text):
    values = [int(v, 0) for v in body.replace("\n", "").split(",") if v.strip()]
    size = {3136: (56, 56), 20480: (128, 160), 560: (56, 10), 1976: (104, 19)}[len(values)]
    image = Image.new("RGB", size)
    image.putdata([((v >> 11) * 255 // 31, (v >> 5 & 63) * 255 // 63, (v & 31) * 255 // 31) for v in values])
    pictures[name.removeprefix("ICON_").removesuffix("_IMG")] = image

sheet, places, x, y, row = Image.new("RGB", (512, 400)), {}, 0, 0, 0
for name, image in sorted(pictures.items(), key=lambda p: -p[1].height):
    if x + image.width > sheet.width:
        x, y, row = 0, y + row, 0
    sheet.paste(image, (x, y))
    places[name] = [x, y, *image.size]
    x, row = x + image.width, max(row, image.height)
sheet.crop((0, 0, sheet.width, y + row)).save(ROOT / "web/assets/tft.png", optimize=True)

font = re.sub(r"//.*|/\*.*?\*/", "", Path(sys.argv[1]).read_text(encoding="latin-1"))
glyphs = [int(v, 16) for v in re.findall(r"0x([0-9A-Fa-f]{2})\b", font[font.index("{"):])]
assert len(glyphs) == 1280, len(glyphs)
(ROOT / "web/assets/tft.json").write_text(json.dumps({"places": places, "font": bytes(glyphs[32 * 5:127 * 5]).hex()}), encoding="utf-8")
print(places)
