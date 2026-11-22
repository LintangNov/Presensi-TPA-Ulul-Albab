from __future__ import annotations

import asyncio
import json
import pytest

from app.main import app
from app.services.attendance import AttendanceService
from app.services.event_stream import EventBroadcaster
from app.services.students import StudentService
from app.services.tap_pipeline import TapPipelineService


def _asgi_call(
    target_app,
    method: str,
    path: str,
    json_data: dict | None = None,
    client_ip: str = "127.0.0.1",
) -> tuple[int, str]:
    body_bytes = json.dumps(json_data).encode("utf-8") if json_data is not None else b""
    resp_body = bytearray()
    status_box = []

    async def receive():
        return {"type": "http.request", "body": body_bytes, "more_body": False}

    async def send(message):
        if message["type"] == "http.response.start":
            status_box.append(message["status"])
        elif message["type"] == "http.response.body":
            resp_body.extend(message.get("body", b""))

    headers = [(b"host", b"127.0.0.1:8000")]
    if json_data is not None:
        headers.append((b"content-type", b"application/json"))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path.split("?")[0],
        "raw_path": path.split("?")[0].encode(),
        "query_string": path.split("?")[1].encode() if "?" in path else b"",
        "headers": headers,
        "client": (client_ip, 54321),
        "server": ("127.0.0.1", 8000),
    }

    asyncio.run(target_app(scope, receive, send))
    status = status_box[0] if status_box else 500
    text = bytes(resp_body).decode("utf-8", errors="replace")
    return status, text


def test_tap_pipeline_service_unit(tmp_path):
    """Test unit TapPipelineService untuk peralihan mode registrasi vs absensi."""
    db_path = tmp_path / "pipeline_test.db"
    students = StudentService(db_path)
    attendance = AttendanceService(db_path)
    broadcaster = EventBroadcaster()
    pipeline = TapPipelineService(attendance, students, broadcaster)

    sid = students.save_student(None, "Jamal Uji", 1, {}, paket="A")

    # 1. Mode Normal (Dialog Tertutup) -> Masuk ke Absensi
    res1 = pipeline.process_unified_tap("CARD-01")
    assert res1["mode"] == "attendance"
    assert res1["hasil"] == "tidak_dikenal"  # Belum terdaftar

    # 2. Buka Dialog Registrasi untuk Jamal
    pipeline.set_registration_session(active=True, student_id=sid, slot=1, student_name="Jamal Uji")
    session = pipeline.get_registration_session()
    assert session["active"] is True
    assert session["student_id"] == sid
    assert session["slot"] == 1

    # 3. Tap Kartu saat Dialog Terbuka -> Masuk ke Registrasi Kartu
    res2 = pipeline.process_unified_tap("CARD-01")
    assert res2["mode"] == "register"
    assert res2["success"] is True
    assert res2["student_id"] == sid
    assert res2["slot"] == 1

    # Verifikasi kartu 1 Jamal telah tersimpan di database
    student_data = students.get_student(sid)
    assert student_data["card_1"]["rfid_uid"] == "CARD-01"

    # Verifikasi kehadiran Jamal TIDAK tercatat masuk saat registrasi kartu
    from app.db import connect
    with connect(db_path) as conn:
        count_att = conn.execute("SELECT COUNT(*) FROM absensi").fetchone()[0]
    assert count_att == 0

    # 4. Tutup Dialog Registrasi
    pipeline.set_registration_session(active=False)
    assert pipeline.get_registration_session()["active"] is False

    # 5. Tap Kembali setelah Dialog Tertutup -> Masuk ke Absensi Berhasil
    res3 = pipeline.process_unified_tap("CARD-01")
    assert res3["mode"] == "attendance"
    assert res3["hasil"] == "berhasil"
    assert res3["nama"] == "Jamal Uji"
    with connect(db_path) as conn:
        count_att_after = conn.execute("SELECT COUNT(*) FROM absensi").fetchone()[0]
    assert count_att_after == 1


def test_api_registration_session_endpoints():
    """Test endpoint /api/admin/registration-session untuk mengontrol mode pipeline."""
    # Set aktif
    status, body = _asgi_call(
        app,
        "POST",
        "/api/admin/registration-session",
        json_data={"active": True, "student_id": 999, "student_name": "Test Anak", "slot": 2},
    )
    assert status == 200
    data = json.loads(body)
    assert data["active"] is True
    assert data["student_id"] == 999
    assert data["slot"] == 2

    # Get status
    status2, body2 = _asgi_call(app, "GET", "/api/admin/registration-session")
    assert status2 == 200
    data2 = json.loads(body2)
    assert data2["active"] is True
    assert data2["student_id"] == 999

    # Set nonaktif
    status3, body3 = _asgi_call(
        app,
        "POST",
        "/api/admin/registration-session",
        json_data={"active": False},
    )
    assert status3 == 200
    assert json.loads(body3)["active"] is False


def test_mobile_simulator_tap_routes_to_active_registration(tmp_path, monkeypatch):
    """Test tap dari simulator HP (/api/sim/tap) otomatis masuk ke registrasi saat pop up aktif."""
    db_path = tmp_path / "sim_pipeline.db"
    test_students = StudentService(db_path)
    test_attendance = AttendanceService(db_path)
    broadcaster = EventBroadcaster()
    test_pipeline = TapPipelineService(test_attendance, test_students, broadcaster)

    sid = test_students.save_student(None, "Budi Simulator", 2, {}, paket="B")

    # Monkeypatch pipeline di app.state
    monkeypatch.setattr(app.state, "tap_pipeline", test_pipeline)
    import app.main as main_mod
    monkeypatch.setattr(main_mod, "tap_pipeline", test_pipeline)

    # Aktifkan sesi pendaftaran untuk Budi Slot 1
    test_pipeline.set_registration_session(active=True, student_id=sid, slot=1, student_name="Budi Simulator")

    # Tap dari HP via /api/sim/tap
    status, body = _asgi_call(
        app,
        "POST",
        "/api/sim/tap",
        json_data={"uid": "SIM-CARD-88"},
        client_ip="192.168.18.55",
    )
    assert status == 200
    resp = json.loads(body)
    assert resp["mode"] == "register"
    assert resp["success"] is True
    assert resp["uid"] == "SIM-CARD-88"

    # Verifikasi kartu terpasang ke Budi
    budi = test_students.get_student(sid)
    assert budi["card_1"]["rfid_uid"] == "SIM-CARD-88"

    # Tutup sesi pendaftaran
    test_pipeline.set_registration_session(active=False)

    # Tap lagi dari HP -> Sekarang harus masuk absensi
    status_att, body_att = _asgi_call(
        app,
        "POST",
        "/api/sim/tap",
        json_data={"uid": "SIM-CARD-88"},
        client_ip="192.168.18.55",
    )
    assert status_att == 200
    resp_att = json.loads(body_att)
    assert resp_att["mode"] == "attendance"
    assert resp_att["hasil"] == "berhasil"
    assert resp_att["nama"] == "Budi Simulator"
