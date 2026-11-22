from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from app.services.attendance import AttendanceService
from app.services import scanner_simulator
from app.routers.admin import router as admin_router, verify_csrf
from app.db import connect, get_setting
from app.runtime import (
    DB_PATH,
    RESOURCE_DIR,
    backup_database,
    backup_loop,
    configure_logging,
)

logger = configure_logging()
SERVER_HOST = "127.0.0.1"

@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        path = backup_database(DB_PATH)
        logger.info("Backup saat aplikasi mulai dibuat: %s", path)
    except Exception:
        logger.exception("Backup saat aplikasi mulai gagal.")
    app.state.backup_task = asyncio.create_task(backup_loop(DB_PATH))

    yield

    task = app.state.backup_task
    if task:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    logger.info("Aplikasi dihentikan.")


app = FastAPI(title="Absensi TPA", lifespan=lifespan)
templates = Jinja2Templates(directory=str(RESOURCE_DIR / "app" / "templates"))


def terlambat_menit(waktu_pulang: str | None, paket: str = "A", batas_toleransi: str | None = None) -> int:
    if not waktu_pulang:
        return 0
    clean = str(waktu_pulang).strip().replace(".", ":")
    parts = clean.split(":")
    if len(parts) < 2:
        return 0
    try:
        wp_mins = int(parts[0]) * 60 + int(parts[1])
        if batas_toleransi:
            tol_parts = str(batas_toleransi).strip().replace(".", ":").split(":")
            tol_mins = int(tol_parts[0]) * 60 + int(tol_parts[1])
        else:
            with connect(DB_PATH) as conn:
                key = "jam_toleransi_paket_b" if (paket or "").upper() == "B" else "jam_toleransi_paket_a"
                def_val = "16:15" if (paket or "").upper() == "B" else "13:15"
                tol_str = get_setting(conn, key) or def_val
            tol_parts = tol_str.strip().replace(".", ":").split(":")
            tol_mins = int(tol_parts[0]) * 60 + int(tol_parts[1])
        return max(0, wp_mins - tol_mins)
    except Exception:
        tol_mins = (16 * 60 + 15) if (paket or "").upper() == "B" else (13 * 60 + 15)
        return max(0, wp_mins - tol_mins)


templates.env.filters["terlambat_menit"] = terlambat_menit
app.mount("/static", StaticFiles(directory=str(RESOURCE_DIR / "app" / "static")), name="static")
attendance = AttendanceService(DB_PATH)
app.state.templates = templates
app.state.simulator_enabled = scanner_simulator.is_simulation_enabled()
scanner_simulator.log_simulation_status()
app.include_router(admin_router)
app.state.backup_task = None


class TapRequest(BaseModel):
    uid: str
    client_id: str | None = None
    client_tap_id: str | None = None
    age_ms: int = Field(default=0, ge=0, le=120_000)


def local_time() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def client_address(request: Request) -> str:
    return request.client.host if request.client else ""


@app.get("/", include_in_schema=False)
async def root() -> RedirectResponse:
    return RedirectResponse(url="/admin", status_code=307)


@app.get("/scan", response_class=HTMLResponse)
async def scan_page(request: Request) -> HTMLResponse:
    with connect(DB_PATH) as connection:
        tol_a = get_setting(connection, "jam_toleransi_paket_a") or "13:15"
        tol_b = get_setting(connection, "jam_toleransi_paket_b") or "16:15"
    return templates.TemplateResponse(
        request=request,
        name="scan.html",
        context={
            "title": "Scanner Absensi TPA",
            "jam_toleransi_paket_a": tol_a.replace(":", "."),
            "jam_toleransi_paket_b": tol_b.replace(":", "."),
        },
    )


@app.get("/api/ping")
async def ping() -> dict[str, Any]:
    return {"ok": True, "server_time": local_time()}


@app.post("/api/tap")
async def tap(payload: TapRequest, request: Request) -> JSONResponse:
    verify_csrf(request)
    result = attendance.tap(
        payload.uid,
        payload.client_id or request.headers.get("X-Client-ID"),
        payload.client_tap_id,
        payload.age_ms,
    )
    logger.info("Tap %s dari %s", result["hasil"], client_address(request))
    return JSONResponse(result)


@app.exception_handler(403)
async def forbidden_handler(request: Request, exc: HTTPException) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="forbidden.html",
        context={"title": "Akses ditolak", "message": str(exc.detail)},
        status_code=403,
    )

if __name__ == "__main__":
    import os
    import uvicorn

    uvicorn.run(
        app,
        host=SERVER_HOST,
        port=int(os.environ.get("ABSENSI_PORT", "8000")),
    )
