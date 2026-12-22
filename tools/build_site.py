"""Puts the website together in _site/, the way GitHub Pages serves it.

    /            first page, English          site/index.html
    /ar/         first page, Arabic           the same file
    /try/        try the scale                site/try.html   (/ar/try/ in Arabic)
    /app/        the shop app as a demo       web/            (the same files that the server serves)

A text is written once in both languages: [[English||Arabic]]. {root}, {lang} and {dir} are filled in for each page.

    python tools/build_site.py            build
    python tools/build_site.py --serve    build, then show it on http://localhost:8090
"""
import functools
import http.server
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "_site"
DEVICE = ["device-top", "device-front", "device-side"]                                   # photos shared with the README

if OUT.exists():
    shutil.rmtree(OUT)
shutil.copytree(ROOT / "web", OUT / "app")
for folder in ("css", "js", "img"):
    shutil.copytree(ROOT / "site" / folder, OUT / folder)
for name in DEVICE:
    shutil.copy(ROOT / "docs" / "images" / f"{name}.webp", OUT / "img")

for source, place in (("index.html", ""), ("try.html", "try/")):
    text = (ROOT / "site" / source).read_text(encoding="utf-8")
    for lang, folder in (("en", ""), ("ar", "ar/")):
        path = folder + place
        page = re.sub(r"\[\[(.*?)\|\|(.*?)\]\]", lambda m: m[1 if lang == "en" else 2], text, flags=re.S)
        (OUT / path).mkdir(parents=True, exist_ok=True)
        page = page.replace("{root}", "../" * path.count("/")).replace("{lang}", lang).replace("{dir}", "ltr" if lang == "en" else "rtl")
        if left := re.search(r"\[\[|\|\||\]\]|\{\w+\}", page):
            sys.exit(f"{source}: '{left[0]}' was not filled in")
        for link in re.findall(r'(?:src|href)="(?!https?:|#|data:)([^"?#]+)', page):    # a wrong path should stop here, not on the website
            if not link.endswith("/") and not (OUT / path / link).exists():
                sys.exit(f"{source} ({lang}): {link} does not exist")
        (OUT / path / "index.html").write_text(page, encoding="utf-8", newline="\n")
print("Built", OUT)

if "--serve" in sys.argv:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(OUT))
    http.server.ThreadingHTTPServer.request_queue_size = 128                              # a browser asks for many files at once
    print("http://localhost:8090")
    http.server.ThreadingHTTPServer(("127.0.0.1", 8090), handler).serve_forever()
