"""Puts the website together in _site/: plain files, for any web host.

    /            first page, English          site/index.html
    /ar/         first page, Arabic           the same file
    /try/        try the scale                site/try.html   (/ar/try/ in Arabic)
    /app/        the shop app as a demo       web/            (the same files that the server serves)

Every page starts with site/header.html, the same bar as in the app.
A text is written once in both languages: [[English||Arabic]]. {root}, {base}, {other}, {lang} and {dir} are filled in for each page.

Browsers keep files for ten minutes. So every page asks for its files with their version, css/site.css?v=1a2b3c4d:
after an update nobody gets the new page with the old styles.

    python tools/build_site.py            build
    python tools/build_site.py --serve    build, then show it on http://localhost:8090
    python tools/build_site.py --firmware-from https://example.com/firmware/      leave the firmware files out: the Install page gets them from there

SITE_URL is the address that search engines and link previews get. Set it when you put the website on your own address.
"""
import functools
import hashlib
import http.server
import os
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "_site"
SITE = os.environ.get("SITE_URL", "https://massvision.abdullatifkh.com").rstrip("/") + "/"
FIRMWARE = sys.argv[sys.argv.index("--firmware-from") + 1] if "--firmware-from" in sys.argv else ""
DEVICE = ["device-top", "device-front", "device-side"]                                   # photos shared with the README

if OUT.exists():
    shutil.rmtree(OUT)
shutil.copytree(ROOT / "web", OUT / "app")
if FIRMWARE:
    shutil.rmtree(OUT / "app/firmware")
app = (OUT / "app/index.html").read_text(encoding="utf-8")
marked = app.replace("<html ", "<html data-demo " + (f'data-firmware="{FIRMWARE}" ' if FIRMWARE else ""), 1).replace('content="assets/cover.jpg"', f'content="{SITE}app/assets/cover.jpg"')
if marked.count("data-demo") != 1 or marked.count(SITE) != 1:
    sys.exit("web/index.html: the <html> tag or the og:image line has changed")
(OUT / "app/index.html").write_text(marked, encoding="utf-8", newline="\n")
for folder in ("css", "js", "img"):
    shutil.copytree(ROOT / "site" / folder, OUT / folder)
for name in DEVICE:
    shutil.copy(ROOT / "docs" / "images" / f"{name}.webp", OUT / "img")

header = (ROOT / "site" / "header.html").read_text(encoding="utf-8")
for source, place, name in (("index.html", "", "home"), ("try.html", "try/", "try")):
    text = (ROOT / "site" / source).read_text(encoding="utf-8").replace("{header}", header.replace(f'data-page="{name}"', 'aria-current="page"'))
    text = re.sub(r' data-page="\w+"', "", text)
    for lang, folder in (("en", ""), ("ar", "ar/")):
        path = folder + place
        page = re.sub(r"\[\[(.*?)\|\|(.*?)\]\]", lambda m: m[1 if lang == "en" else 2], text, flags=re.S)
        (OUT / path).mkdir(parents=True, exist_ok=True)
        root = "../" * path.count("/")
        page = page.replace("{base}", root + folder or "./").replace("{other}", root + ("ar/" if lang == "en" else "") + place)      # the same language, the other language
        page = page.replace("{root}", root).replace("{lang}", lang).replace("{dir}", "ltr" if lang == "en" else "rtl").replace("{site}", SITE).replace("{path}", path)
        if left := re.search(r"\[\[|\|\||\]\]|\{\w+\}", page):
            sys.exit(f"{source}: '{left[0]}' was not filled in")
        for link in re.findall(r'(?:src|href)="(?!https?:|#|data:)([^"?#]+)', page):    # a wrong path should stop here, not on the website
            if not link.endswith("/") and not (OUT / path / link).exists():
                sys.exit(f"{source} ({lang}): {link} does not exist")
        (OUT / path / "index.html").write_text(page, encoding="utf-8", newline="\n")


def digest(files):
    total = hashlib.sha256()
    for file in files:
        total.update(file.read_bytes())
    return total.hexdigest()[:8]


# one version for all styles, scripts and data: a script imported under two addresses would run twice
scripts = sorted(file for file in OUT.rglob("*.js") if file.parent.name == "js")
code = digest(sorted(file for file in OUT.rglob("*") if file.suffix in (".css", ".js", ".json", ".bin") and "firmware" not in file.parts) + [OUT / "app/assets/tft.png"])
for file in scripts:
    text = file.read_text(encoding="utf-8")
    text = re.sub(r"""(\b(?:from|import)\s*\(?\s*"\.[^"?]+\.js)(?=")""", rf"\1?v={code}", text)
    text = re.sub(r"""(\b(?:fetch|new URL)\([^()"]*"[^"?]+\.(?:json|bin|png))(?=")""", rf"\1?v={code}", text)
    file.write_text(text, encoding="utf-8", newline="\n")
for file in OUT.rglob("*.html"):
    def stamp(found):
        target = (file.parent / found[2]).resolve()
        return f'{found[1]}{found[2]}?v={code if target.suffix in (".css", ".js") else digest([target])}"'
    text = file.read_text(encoding="utf-8")
    text = re.sub(r'((?:src|href|srcset)=")(?!https?:|data:)([^"?#]+\.(?:css|js|webp|png|jpg|svg|webmanifest))"', stamp, text)
    file.write_text(text, encoding="utf-8", newline="\n")
print("Built", OUT)

if "--serve" in sys.argv:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(OUT))
    http.server.ThreadingHTTPServer.request_queue_size = 128                              # a browser asks for many files at once
    print("http://localhost:8090")
    http.server.ThreadingHTTPServer(("127.0.0.1", 8090), handler).serve_forever()
