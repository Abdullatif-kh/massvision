"""One version number for everything: the server, the app and the firmware of both boards.

    python tools/version.py           check that every file agrees (CI runs this)
    python tools/version.py 2.2.0     write a new version everywhere, before building the firmware
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NUMBER = r"\d+\.\d+\.\d+"
PLACES = {
    "backend/app/main.py": rf'(version=")({NUMBER})(")',
    "firmware/massvision_scale/massvision_scale.ino": rf'(#define FW_VERSION ")({NUMBER})(")',
    "firmware/camera/main/main.cpp": rf'(#define FW_VERSION ")({NUMBER})(")',
}
BUILT = {"web/firmware/scale-app.bin": "massvision-scale ", "web/firmware/camera-app.bin": "massvision-camera "}


def main() -> int:
    if len(sys.argv) > 1:
        new = sys.argv[1]
        if not re.fullmatch(NUMBER, new):
            sys.exit("A version looks like 2.1.0")
        (ROOT / "VERSION").write_text(new + "\n", newline="\n")
        for name, pattern in PLACES.items():
            text, n = re.subn(pattern, rf"\g<1>{new}\g<3>", (ROOT / name).read_text(encoding="utf-8"))
            assert n == 1, f"{name}: no version found"
            (ROOT / name).write_text(text, encoding="utf-8", newline="\n")
        print(f"Set {new}. Now build the firmware, copy it to web/firmware/ and describe the changes in CHANGELOG.md.")
        return 0
    want = (ROOT / "VERSION").read_text().strip()
    wrong = [name for name, pattern in PLACES.items() if re.search(pattern, (ROOT / name).read_text(encoding="utf-8")).group(2) != want]
    wrong += [name for name, text in BUILT.items() if (text + want).encode() not in (ROOT / name).read_bytes()]
    if f"## [{want}]" not in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"):
        wrong.append("CHANGELOG.md")
    if (ROOT / "firmware/massvision_scale/secure_link.h").read_bytes() != (ROOT / "firmware/camera/main/secure_link.h").read_bytes():
        wrong.append("secure_link.h (the two copies differ)")
    print(f"Version {want}: " + ("everything agrees" if not wrong else "not updated in " + ", ".join(wrong)))
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main())
