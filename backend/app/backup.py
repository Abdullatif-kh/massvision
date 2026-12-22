"""Backup and restore. One ZIP holds the whole shop: products, sales, receipts, staff, scales, connections, settings and your own model.

Restored on another server, everything goes on where it stopped: staff keep their passwords, and the scales need no new pairing. That also means
the file must be kept private, like the key of the shop. A copy is made by itself every day, and before every restore."""
from __future__ import annotations

import io
import json
import re
import threading
import time
import zipfile
from pathlib import Path

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import FileResponse

from . import auth, config, live, logbus
from .auth import fail, owner
from .db import columns, db, get_setting, one, put_setting

router = APIRouter(prefix="/api")
Owner = Depends(owner)
FORMAT, NAME = 1, "massvision-backup.json"
TABLES = ("users", "settings", "devices", "products", "sales", "receipts", "connections")
COPIES, MOST = 7, 300_000_000


def folder() -> Path:
    path = config.DATA_DIR / "backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def make(version: str, photos: bool = False) -> bytes:
    out = io.BytesIO()
    with db() as c, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        tables = {t: [dict(r) for r in c.execute(f"SELECT * FROM {t}").fetchall()] for t in TABLES}
        files = [dict(r) for r in c.execute("SELECT * FROM files").fetchall()]
        for f in files:
            z.writestr("files/" + f["name"], bytes(f["data"]), zipfile.ZIP_STORED)
        pictures = [dict(r) for r in c.execute("SELECT * FROM photos WHERE kind<>'shot'").fetchall()] if photos else []
        for p in pictures:
            z.writestr(f"photos/{p['id']}.jpg", bytes(p.pop("jpeg")), zipfile.ZIP_STORED)
        z.writestr(NAME, json.dumps({"format": FORMAT, "version": version, "created": time.time(), "tables": tables, "photos": pictures,
                                     "files": [{"name": f["name"], "created": f["created"]} for f in files]}, ensure_ascii=False))
    return out.getvalue()


def read(data: bytes) -> tuple[dict, zipfile.ZipFile]:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        if sum(i.file_size for i in z.infolist()) > 2 * MOST:
            fail(413, "This backup is too large")
        content = json.loads(z.read(NAME))
        tables = content["tables"]
        assert all(isinstance(tables[t], list) for t in TABLES)
    except (zipfile.BadZipFile, KeyError, ValueError, AssertionError, TypeError):
        fail(422, "This is not a MassVision backup file")
    if content["format"] > FORMAT:
        fail(422, f"This backup was made by a newer version ({content.get('version')}). Update this server first.")
    return content, z


def summary(content: dict) -> dict:
    t, settings = content["tables"], {s["key"]: s["value"] for s in content["tables"]["settings"]}
    return {"shop": settings.get("shop_name", ""), "created": content["created"], "version": content["version"], "products": len(t["products"]), "sales": len(t["sales"]),
            "receipts": len(t["receipts"]), "staff": len(t["users"]), "scales": sum(d["type"] == "scale" and not d["gateway"] for d in t["devices"]), "photos": len(content["photos"]),
            "last_sale": max((s["created"] for s in t["sales"]), default=None)}


def apply(content: dict, z: zipfile.ZipFile, user: dict):
    t = content["tables"]
    with live.LOCK, db() as c:
        def fill(table: str, lines: list[dict]):
            known = [k for k in columns(c, table) if lines and k in lines[0]]            # an older backup may lack newer columns
            if lines:
                c.executemany(f"INSERT INTO {table}({','.join(known)}) VALUES({','.join('?' * len(known))})", [tuple(line[k] for k in known) for line in lines])
        me = dict(c.execute("SELECT * FROM users WHERE username=?", (user["username"],)).fetchone())
        for table in (*TABLES, "events", "outbox", "files"):
            c.execute(f"DELETE FROM {table}")
        fill("users", [u for u in t["users"] if u["username"] != me["username"]] + [me])           # whoever restores stays signed in, with today's password
        seq = next((int(s["value"]) for s in t["settings"] if s["key"] == "event_seq"), 0)
        fill("connections", [{**x, "hook_seq": seq} for x in t["connections"]])
        for table in ("settings", "devices", "products", "sales", "receipts"):
            fill(table, t[table])
        fill("files", [{**f, "data": z.read("files/" + f["name"])} for f in content["files"]])
        for p in content["photos"]:
            c.execute("DELETE FROM photos WHERE id=?", (p["id"],))
        fill("photos", [{**p, "jpeg": z.read(f"photos/{p['id']}.jpg")} for p in content["photos"]])
        c.execute("DELETE FROM sessions WHERE username NOT IN (SELECT username FROM users)")
        live.SCALES.clear()
    live.catalog_changed()
    auth.forget_devices()


# ================================================================ endpoints
@router.get("/backup")
def backup(photos: bool = False, _: dict = Owner):
    name = time.strftime("massvision-backup-%Y-%m-%d.zip")
    data = make(config.VERSION, photos)
    put_setting("backup_at", str(time.time()))
    return Response(data, media_type="application/zip", headers={"Content-Disposition": f"attachment; filename={name}"})


@router.post("/restore")
async def restore(request: Request, apply_now: bool = False, user: dict = Owner):
    """Without `apply_now` it only tells what is in the file and what is here now, so nobody replaces a full shop by accident."""
    if int(request.headers.get("content-length") or 0) > MOST:
        fail(413, "This backup is too large")
    content, z = read(await request.body())
    here = {k: one(f"SELECT count(*) AS n FROM {k}")["n"] for k in ("products", "sales", "receipts")}
    if apply_now:
        (folder() / time.strftime("before-restore-%Y%m%d-%H%M%S.zip")).write_bytes(make(config.VERSION, photos=True))
        try:
            apply(content, z, user)
        except auth.HTTPException:
            raise
        except Exception as e:                                                # nothing was changed: it is one transaction
            logbus.add("server", "error", f"Restore failed: {e!r}")
            fail(422, "This backup is damaged. Nothing was changed.")
        logbus.add("server", "warn", f"{user['username']} restored the backup of {time.strftime('%Y-%m-%d %H:%M', time.gmtime(content['created']))} UTC")
    return {"done": apply_now, "backup": summary(content), "now": here}


@router.get("/backups")
def copies(_: dict = Owner):
    found = sorted(folder().glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    return {"last": float(get_setting("backup_at", "0")) or None, "copies": [{"name": p.name, "size": p.stat().st_size, "created": p.stat().st_mtime} for p in found]}


@router.get("/backups/{name}")
def copy(name: str, _: dict = Owner):
    if not re.fullmatch(r"[\w-]+\.zip", name) or not (folder() / name).exists():
        fail(404, "No such backup")
    return FileResponse(folder() / name, media_type="application/zip", filename=name)


def keep_copies(stop: threading.Event):
    """One copy a day in data/backups, the newest seven stay. They protect against mistakes; download one now and then against a broken disk."""
    wait = 60
    while not stop.wait(wait):
        wait = 3600
        try:
            daily = sorted(folder().glob("daily-*.zip"))
            if (not daily or time.time() - daily[-1].stat().st_mtime > 86_000) and one("SELECT 1 AS x FROM sales LIMIT 1"):
                (folder() / time.strftime("daily-%Y%m%d-%H%M%S.zip")).write_bytes(make(config.VERSION))
            for group, most in (("daily-*.zip", COPIES), ("before-restore-*.zip", 3)):
                for old in sorted(folder().glob(group))[:-most]:
                    old.unlink()
        except Exception as e:
            logbus.add("server", "error", f"The daily backup failed: {e!r}")
