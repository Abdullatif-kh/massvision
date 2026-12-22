"""One version number for everything: the server, the app and the firmware of both boards.

    python tools/version.py           check that every file agrees (CI runs this)
    python tools/version.py minor     next version (patch, minor or major), written everywhere, before building the firmware
    python tools/version.py 2.2.0-rc.1     a test version, or your own edition: 2.2.0-yourname.1

Which one is right: VERSIONING.md
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PART = r"(?:0|[1-9]\d*)"
NUMBER = rf"{PART}\.{PART}\.{PART}(?:-[a-zA-Z][a-zA-Z0-9]*\.{PART})?"
PLACES = {
    "backend/app/config.py": rf'(VERSION = ")({NUMBER})(")',
    "web/js/demo.js": rf'(const VERSION = ")({NUMBER})(")',
    "firmware/massvision_scale/massvision_scale.ino": rf'(#define FW_VERSION ")({NUMBER})(")',
    "firmware/camera/main/main.cpp": rf'(#define FW_VERSION ")({NUMBER})(")',
}
BUILT = {"web/firmware/scale-app.bin": "massvision-scale ", "web/firmware/camera-app.bin": "massvision-camera "}


def next_version(now: str, wanted: str) -> str:
    """The version to write, or ValueError if `wanted` may not follow `now`."""
    core, _, test = now.partition("-")
    a, b, c = map(int, core.split("."))
    steps = {"major": f"{a + 1}.0.0", "minor": f"{a}.{b + 1}.0", "patch": f"{a}.{b}.{c + 1}"}
    if wanted in steps:
        if test:
            raise ValueError(f"{now} is a test version. Finish it with {core}, or name the next one in full")
        return steps[wanted]
    if not re.fullmatch(NUMBER, wanted):
        raise ValueError("Write patch, minor or major, or a version such as 2.2.0 or 2.2.0-rc.1")
    new_core, _, new_test = wanted.partition("-")
    if test and new_core == core:       # 2.2.0-rc.1 -> 2.2.0-rc.2 or 2.2.0
        name, n = test.split(".")
        new_name, new_n = new_test.split(".") if new_test else ("", 0)
        if new_test and new_name == name and int(new_n) != int(n) + 1:
            raise ValueError(f"After {now} comes {core}-{name}.{int(n) + 1} or {core}")
        return wanted
    if new_core not in steps.values():
        raise ValueError(f"After {now} comes " + ", ".join(sorted(steps.values())) + ". See VERSIONING.md")
    return wanted


def main() -> int:
    if len(sys.argv) > 1:
        try:
            new = next_version((ROOT / "VERSION").read_text().strip(), sys.argv[1])
        except ValueError as e:
            sys.exit(str(e))
        (ROOT / "VERSION").write_text(new + "\n", newline="\n")
        for name, pattern in PLACES.items():
            text, n = re.subn(pattern, rf"\g<1>{new}\g<3>", (ROOT / name).read_text(encoding="utf-8"))
            assert n == 1, f"{name}: no version found"
            (ROOT / name).write_text(text, encoding="utf-8", newline="\n")
        print(f"Set {new}. Now build the firmware, copy it to web/firmware/ and describe the changes in CHANGELOG.md.")
        return 0
    want = (ROOT / "VERSION").read_text().strip()
    wrong = [name for name, pattern in PLACES.items() if re.search(pattern, (ROOT / name).read_text(encoding="utf-8")).group(2) != want]
    wrong += [name for name, text in BUILT.items() if not re.search(re.escape(text + want).encode() + rb"(?![-.\w])", (ROOT / name).read_bytes())]
    if f"## [{want}]" not in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"):
        wrong.append("CHANGELOG.md")
    if (ROOT / "firmware/massvision_scale/secure_link.h").read_bytes() != (ROOT / "firmware/camera/main/secure_link.h").read_bytes():
        wrong.append("secure_link.h (the two copies differ)")
    print(f"Version {want}: " + ("everything agrees" if not wrong else "not updated in " + ", ".join(wrong)))
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main())
