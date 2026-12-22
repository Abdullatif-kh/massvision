"""MassVision server. The scale recognises and weighs; everything else happens here: prices, sales, statistics, receipts and accounts.

    uvicorn app.main:app                      a laptop, with SQLite in ../data
    DATABASE_URL=postgres://… uvicorn …       the cloud
    MASSVISION_UPSTREAM_URL=https://… …       a gateway in the shop (see gateway.py)
"""
from __future__ import annotations

import threading
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import config, db, devices, gateway, live, logbus, shop


def watch(stop: threading.Event):
    """Notes in the log when a scale goes quiet or its camera board gets hot."""
    online, hot = {}, {}
    while not stop.wait(2):
        for scale in list(live.SCALES.values()):
            now_online, now_hot = scale.online(), (scale.cam.get("temp") or 0) >= 65
            if online.get(scale.id) and not now_online:
                logbus.add("scale", "warn", f"{scale.name} went offline: check its power and Wi-Fi")
            if now_hot and not hot.get(scale.id):
                logbus.add("camera", "warn", f"{scale.name}: the camera board is hot ({scale.cam['temp']:.0f} °C)")
            online[scale.id], hot[scale.id] = now_online, now_hot


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.initialize()
    logbus.setup(config.DATA_DIR)
    stop = threading.Event()
    workers = [threading.Thread(target=watch, args=(stop,), daemon=True)]
    if config.UPSTREAM_URL:
        workers.append(threading.Thread(target=gateway.uplink, args=(stop,), daemon=True))
    for w in workers:
        w.start()
    logbus.add("server", "info", "MassVision started" + (" as a gateway" if config.UPSTREAM_URL else ""))
    yield
    stop.set()
    for w in workers:
        w.join(timeout=3)
    db.close()


app = FastAPI(title="MassVision", version="2.1.0", lifespan=lifespan, docs_url="/api/docs", redoc_url=None, openapi_url="/api/openapi.json")
app.include_router(shop.router)
app.include_router(devices.router)
app.include_router(gateway.router)


@app.get("/api/health")
def health():
    db.one("SELECT 1 AS x")
    return {"status": "ok", "version": app.version}


@app.middleware("http")
async def guard(request: Request, call_next):
    started = time.time()
    try:
        response = await call_next(request)
    except Exception as e:
        logbus.add("server", "error", f"{request.method} {request.url.path} crashed: {e!r}")
        return JSONResponse({"detail": "Something went wrong on the server. The log has the details."}, 500)
    if response.status_code >= 400 and response.status_code not in (401, 404, 409):
        logbus.add("server", "warn", f"{request.method} {request.url.path} -> {response.status_code} ({(time.time() - started) * 1000:.0f} ms)")
    response.headers.update({"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"})
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


app.mount("/", StaticFiles(directory=config.WEB_DIR, html=True), name="web")
