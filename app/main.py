from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from app.services.attendance import AttendanceService
from app.services.students import StudentService
from app.services.event_stream import event_broadcaster
from app.services.tap_pipeline import TapPipelineService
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

    # Tutup seluruh koneksi SSE aktif agar uvicorn reload langsung restart tanpa tertahan
    event_broadcaster.close_all()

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
students = StudentService(DB_PATH)
tap_pipeline = TapPipelineService(attendance, students, event_broadcaster)
app.state.templates = templates
app.state.tap_pipeline = tap_pipeline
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
    result = tap_pipeline.process_unified_tap(
        payload.uid,
        payload.client_id or request.headers.get("X-Client-ID"),
        payload.client_tap_id,
        payload.age_ms,
    )
    logger.info("Pipeline tap %s dari %s (mode=%s)", result.get("hasil") or result.get("pesan"), client_address(request), result.get("mode"))
    return JSONResponse(result)


class SimTapRequest(BaseModel):
    uid: str


class RegistrationSessionPayload(BaseModel):
    active: bool
    student_id: int | None = None
    student_name: str | None = None
    slot: int = 1


@app.post("/api/admin/registration-session")
async def set_registration_session(payload: RegistrationSessionPayload, request: Request) -> JSONResponse:
    verify_csrf(request)
    session = tap_pipeline.set_registration_session(
        active=payload.active,
        student_id=payload.student_id,
        slot=payload.slot,
        student_name=payload.student_name,
    )
    return JSONResponse(session)


@app.get("/api/admin/registration-session")
async def get_registration_session(request: Request) -> JSONResponse:
    return JSONResponse(tap_pipeline.get_registration_session())


@app.get("/sim", response_class=HTMLResponse)
async def simulator_page(request: Request) -> HTMLResponse:
    host = request.headers.get("host") or "127.0.0.1:8000"
    return templates.TemplateResponse(
        request=request,
        name="simulator_mobile.html",
        context={"title": "Simulator RFID", "host": host},
    )


@app.post("/api/sim/tap")
async def sim_tap(payload: SimTapRequest, request: Request) -> JSONResponse:
    clean_uid = payload.uid.strip().upper()
    if not clean_uid:
        raise HTTPException(400, "UID kartu tidak boleh kosong.")
    result = tap_pipeline.process_unified_tap(clean_uid, client_id="mobile_simulator")
    logger.info("Pipeline tap simulator %s (%s) dari %s (mode=%s)", result.get("hasil") or result.get("pesan"), clean_uid, client_address(request), result.get("mode"))
    return JSONResponse(result)


@app.get("/api/stream")
async def event_stream(request: Request) -> StreamingResponse:
    async def stream():
        async for message in event_broadcaster.subscribe():
            if await request.is_disconnected():
                break
            yield message

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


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
