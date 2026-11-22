import asyncio
from datetime import datetime

import pytest

from app.db import connect
from app.services.attendance import AttendanceService
from app.services.students import StudentService


def test_student_and_custom_field_crud(tmp_path):
    db_path = tmp_path / "admin.db"
    students = StudentService(db_path)
    field_id = students.add_field("Nama Orang Tua", 2)
    assert students.fields()[0]["field_key"] == "nama_orang_tua"

    student_id = students.save_student(
        None, "Alya", 7, {"nama_orang_tua": "Ibu Alya"}
    )
    assert students.get_student(student_id)["extra_data"]["nama_orang_tua"] == "Ibu Alya"
    students.save_student(student_id, "Alya Baru", 8, {"nama_orang_tua": "Ayah Alya"})
    assert students.get_student(student_id)["nama"] == "Alya Baru"
    students.update_field(field_id, "Wali", 1)
    students.set_field_active(field_id, False)
    assert students.fields()[0]["aktif"] == 0
    students.set_field_active(field_id, True)
    assert students.fields()[0]["aktif"] == 1


def test_direct_card_registration_normalizes_and_rejects_duplicate(tmp_path):
    students = StudentService(tmp_path / "register.db")
    first = students.save_student(None, "Alya", 1, {})
    second = students.save_student(None, "Bima", 2, {})

    result = students.register_card(first, "  card-01\r\n")

    assert result["uid"] == "CARD-01"
    assert students.get_student(first)["rfid_uid"] == "CARD-01"
    with pytest.raises(ValueError, match="sudah dipakai"):
        students.register_card(second, "CARD-01")


def test_end_to_end_registration_tap_and_today_data(tmp_path):
    db_path = tmp_path / "e2e.db"
    students = StudentService(db_path)
    attendance = AttendanceService(db_path)
    student_id = students.save_student(None, "Bima", 4, {})
    attendance.set_registration(student_id)

    registration = attendance.tap("CARD-E2E", "hp", "register")
    present = attendance.tap("CARD-E2E", "hp", "attendance")

    assert registration["hasil"] == "registrasi"
    assert present["hasil"] == "berhasil"
    with connect(db_path) as connection:
        row = connection.execute(
            "SELECT s.nama, a.status FROM santri s JOIN absensi a ON a.santri_id = s.id "
            "WHERE s.id = ?",
            (student_id,),
        ).fetchone()
        assert tuple(row) == ("Bima", "Hadir")


def _run_asgi(app, path, client, method="GET", headers=None, body=b""):
    messages = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": headers or [],
        "client": (client, 1234),
        "server": ("127.0.0.1", 8000),
    }
    asyncio.run(app(scope, receive, send))
    return messages[0]["status"]


def test_admin_routes_are_localhost_only():
    from app.main import SERVER_HOST, app

    assert SERVER_HOST == "127.0.0.1"
    assert _run_asgi(app, "/admin", "192.168.1.50") == 403
    assert _run_asgi(app, "/api/admin/status", "192.168.1.50") == 403
    assert _run_asgi(app, "/admin", "127.0.0.1") == 200


def test_settings_route_is_localhost_only():
    from app.main import app

    assert _run_asgi(app, "/admin/fields", "192.168.1.50") == 403
    assert _run_asgi(app, "/admin/fields", "127.0.0.1") == 200


def test_delete_student_and_reset_data(tmp_path):
    from app.db import reset_all_data
    db_path = tmp_path / "test_ops.db"
    students = StudentService(db_path)
    attendance = AttendanceService(db_path)

    sid1 = students.save_student(None, "Satu", 1, {}, paket="A")
    sid2 = students.save_student(None, "Dua", 2, {}, paket="B")
    assert len(students.list_students()) == 2

    # Delete student
    students.delete_student(sid1)
    remaining = students.list_students()
    assert len(remaining) == 1
    assert remaining[0]["id"] == sid2

    # Reset all data
    reset_all_data(db_path)
    assert len(students.list_students()) == 0


def test_csrf_cross_site_rejected():
    from app.main import app

    headers = [
        (b"sec-fetch-site", b"cross-site"),
        (b"origin", b"http://evil-website.com"),
    ]
    status = _run_asgi(app, "/admin/reset-data", "127.0.0.1", method="POST", headers=headers)
    assert status == 403


def test_csrf_evil_origin_and_referer_rejected():
    from app.main import app

    # Evil origin
    headers = [(b"origin", b"https://attacker.org")]
    status = _run_asgi(app, "/admin/backup", "127.0.0.1", method="POST", headers=headers)
    assert status == 403

    # Evil referer
    headers = [(b"referer", b"https://attacker.org/phishing")]
    status = _run_asgi(app, "/admin/backup", "127.0.0.1", method="POST", headers=headers)
    assert status == 403


def test_csrf_local_origin_allowed(monkeypatch):
    from app.main import app
    import app.routers.admin as admin_module

    # Hindari eksekusi backup database fisik saat pengujian routing
    monkeypatch.setattr(admin_module, "backup_database", lambda path: None)

    headers = [
        (b"origin", b"http://127.0.0.1:8000"),
        (b"sec-fetch-site", b"same-origin"),
    ]
    status = _run_asgi(app, "/admin/backup", "127.0.0.1", method="POST", headers=headers)
    # Lolos CSRF: response 303 Redirect ke /admin/fields
    assert status == 303


def test_tap_age_ms_bounds():
    import json
    from app.main import app

    headers = [
        (b"content-type", b"application/json"),
        (b"origin", b"http://127.0.0.1:8000"),
    ]
    # age_ms > 120_000 harus ditolak dengan status 422 Unprocessable Entity
    body_invalid = json.dumps({"uid": "CARD01", "age_ms": 999_999}).encode()
    status = _run_asgi(app, "/api/tap", "127.0.0.1", method="POST", headers=headers, body=body_invalid)
    assert status == 422

    # age_ms < 0 harus ditolak dengan status 422
    body_negative = json.dumps({"uid": "CARD01", "age_ms": -100}).encode()
    status = _run_asgi(app, "/api/tap", "127.0.0.1", method="POST", headers=headers, body=body_negative)
    assert status == 422

    # age_ms valid (dalam batas 120_000 ms) diizinkan
    body_valid = json.dumps({"uid": "CARD01", "age_ms": 5000}).encode()
    status = _run_asgi(app, "/api/tap", "127.0.0.1", method="POST", headers=headers, body=body_valid)
    assert status == 200


def test_import_previews_ttl_and_lru():
    import time
    from app.routers.admin import (
        cleanup_import_previews,
        import_previews,
        IMPORT_PREVIEW_TTL_SECONDS,
        MAX_IMPORT_PREVIEWS,
    )

    import_previews.clear()

    # 1. Uji TTL: token lama harus dibersihkan
    import_previews["expired_token"] = {
        "_created_at": time.time() - IMPORT_PREVIEW_TTL_SECONDS - 5,
        "rows": [],
    }
    import_previews["fresh_token"] = {
        "_created_at": time.time(),
        "rows": [],
    }
    cleanup_import_previews()
    assert "expired_token" not in import_previews
    assert "fresh_token" in import_previews

    # 2. Uji LRU: jika entri melebihi kapasitas MAX_IMPORT_PREVIEWS, entri tertua dibuang
    import_previews.clear()
    for i in range(MAX_IMPORT_PREVIEWS + 5):
        import_previews[f"token_{i}"] = {
            "_created_at": time.time() + i,
            "rows": [],
        }
    assert len(import_previews) == MAX_IMPORT_PREVIEWS + 5
    cleanup_import_previews()
    assert len(import_previews) < MAX_IMPORT_PREVIEWS + 5
    assert len(import_previews) <= MAX_IMPORT_PREVIEWS
    assert "token_0" not in import_previews  # token paling tua terbuang
    import_previews.clear()


def test_scan_page_renders_focus_guard():
    from app.main import app

    messages = []
    body = bytearray()

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)
        if message["type"] == "http.response.body":
            body.extend(message.get("body", b""))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/scan",
        "raw_path": b"/scan",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 1234),
        "server": ("127.0.0.1", 8000),
    }
    asyncio.run(app(scope, receive, send))
    assert messages[0]["status"] == 200
    html = body.decode("utf-8")
    assert "tv-focus-warning" in html
    assert "scanner tidak aktif" in html.lower()
    assert "btn-activate-scanner" in html


def test_route_alias_admin_murid_and_santri():
    from app.main import app

    assert _run_asgi(app, "/admin/murid", "127.0.0.1") == 200
    assert _run_asgi(app, "/admin/santri", "127.0.0.1") == 200
    assert _run_asgi(app, "/admin/murid", "192.168.1.100") == 403


def test_reports_parameter_student_id_and_legacy_santri_id(tmp_path, monkeypatch):
    from app.main import app
    from app.routers import admin as admin_module
    from app.services.reports import ReportService
    from app.services.students import StudentService

    db_path = tmp_path / "test_reports_param.db"
    students = StudentService(db_path)
    reports = ReportService(db_path)
    monkeypatch.setattr(admin_module, "students", students)
    monkeypatch.setattr(admin_module, "reports", reports)

    sid = students.save_student(None, "Fulan", 1, {})
    reports.save_manual(sid, "2026-11-15", "Hadir", "07:00", "")

    # Menggunakan student_id
    code1, html1 = _run_asgi_full(app, f"/admin/rekap?student_id={sid}")
    assert code1 == 200
    assert "Fulan" in html1

    # Menggunakan legacy santri_id
    code2, html2 = _run_asgi_full(app, f"/admin/rekap?santri_id={sid}")
    assert code2 == 200
    assert "Fulan" in html2


def _run_asgi_full(app, path):
    messages = []
    body = bytearray()

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)
        if message["type"] == "http.response.body":
            body.extend(message.get("body", b""))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path.split("?")[0],
        "raw_path": path.split("?")[0].encode(),
        "query_string": path.split("?")[1].encode() if "?" in path else b"",
        "headers": [],
        "client": ("127.0.0.1", 1234),
        "server": ("127.0.0.1", 8000),
    }
    asyncio.run(app(scope, receive, send))
    status = next((m["status"] for m in messages if m["type"] == "http.response.start"), 500)
    return status, body.decode("utf-8", errors="replace")


def test_manual_attendance_modal_rendered_in_dashboard():
    from app.main import app

    code, html = _run_asgi_full(app, "/admin")
    assert code == 200
    assert "btn-open-manual-modal" in html
    assert "manual-attendance-dialog" in html
    assert "Catat Presensi Manual" in html


def test_manual_attendance_removed_from_today_page():
    from app.main import app

    code, html = _run_asgi_full(app, "/admin/hari-ini")
    assert code == 200
    assert "form-catat-manual" not in html
    assert "manual-attendance-dialog" not in html
    assert "edit-attendance-dialog" in html
    assert "<details" not in html


def test_manual_attendance_redirect_to_dashboard(tmp_path, monkeypatch):
    import urllib.parse
    from app.main import app
    from app.routers import admin as admin_module
    from app.services.reports import ReportService
    from app.services.students import StudentService

    db_path = tmp_path / "test_manual_redirect.db"
    students = StudentService(db_path)
    reports = ReportService(db_path)
    monkeypatch.setattr(admin_module, "students", students)
    monkeypatch.setattr(admin_module, "reports", reports)

    sid = students.save_student(None, "Rizky", 1, {})

    payload = urllib.parse.urlencode({
        "student_id": sid,
        "tanggal": "15/11/2026",
        "status": "Hadir",
        "waktu": "07.00",
        "return_to": "dashboard",
    }).encode("utf-8")

    status, location = _post_form(app, "/admin/absensi-manual", payload)
    assert status == 303
    assert location == "/admin"


def test_manual_attendance_redirect_default(tmp_path, monkeypatch):
    import urllib.parse
    from app.main import app
    from app.routers import admin as admin_module
    from app.services.reports import ReportService
    from app.services.students import StudentService

    db_path = tmp_path / "test_manual_default.db"
    students = StudentService(db_path)
    reports = ReportService(db_path)
    monkeypatch.setattr(admin_module, "students", students)
    monkeypatch.setattr(admin_module, "reports", reports)

    sid = students.save_student(None, "Zahra", 2, {})

    payload = urllib.parse.urlencode({
        "student_id": sid,
        "tanggal": "15/11/2026",
        "status": "Hadir",
        "waktu": "07.00",
        "return_to": "",
    }).encode("utf-8")

    status, location = _post_form(app, "/admin/absensi-manual", payload)
    assert status == 303
    assert location == "/admin/hari-ini"


def _post_form(app, path, body_bytes):
    messages = []

    async def receive():
        return {"type": "http.request", "body": body_bytes, "more_body": False}

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [
            (b"content-type", b"application/x-www-form-urlencoded"),
            (b"content-length", str(len(body_bytes)).encode()),
            (b"origin", b"http://127.0.0.1:8000"),
            (b"host", b"127.0.0.1:8000"),
        ],
        "client": ("127.0.0.1", 1234),
        "server": ("127.0.0.1", 8000),
    }
    asyncio.run(app(scope, receive, send))
    status = next((m["status"] for m in messages if m["type"] == "http.response.start"), 500)
    headers = next((m["headers"] for m in messages if m["type"] == "http.response.start"), [])
    location = next((v.decode("utf-8") for k, v in headers if k.lower() == b"location"), "")
    return status, location


def test_edit_attendance_row_button_and_update(tmp_path, monkeypatch):
    import urllib.parse
    from app.main import app
    from app.routers import admin as admin_module
    from app.services.reports import ReportService
    from app.services.students import StudentService

    db_path = tmp_path / "test_edit_modal.db"
    students = StudentService(db_path)
    reports = ReportService(db_path)
    monkeypatch.setattr(admin_module, "students", students)
    monkeypatch.setattr(admin_module, "reports", reports)
    monkeypatch.setattr(admin_module, "DB_PATH", db_path)

    from datetime import datetime
    today = datetime.now().astimezone().date().isoformat()
    parts = today.split("-")
    today_formatted = f"{parts[2]}/{parts[1]}/{parts[0]}"

    sid = students.save_student(None, "Jamal", 1, {})
    reports.save_manual(
        student_id=sid,
        tanggal=today,
        status="Hadir",
        waktu="07:00",
        catatan="Catatan awal",
    )

    code, html = _run_asgi_full(app, "/admin/hari-ini")
    assert code == 200
    assert "btn-open-edit-modal" in html
    assert 'data-student-name="Jamal"' in html
    assert "edit-attendance-dialog" in html
    assert "<details" not in html

    # Lakukan update melalui endpoint absensi-manual
    payload = urllib.parse.urlencode({
        "student_id": sid,
        "tanggal": today_formatted,
        "status": "Hadir",
        "waktu": "07.15",
        "waktu_pulang": "13.00",
        "status_pulang": "Tepat Waktu",
        "nama_pengantar": "Ayah",
        "return_to": "/admin/hari-ini",
    }).encode("utf-8")

    status, location = _post_form(app, "/admin/absensi-manual", payload)
    assert status == 303
    assert location == "/admin/hari-ini"

    # Periksa perubahan tersimpan di database
    rows = reports.attendance_rows(today, today)
    assert len(rows) == 1
    assert rows[0]["waktu"] == "07:15"
    assert rows[0]["waktu_pulang"] == "13:00"
    assert rows[0]["status_pulang"] == "Tepat Waktu"
    assert rows[0]["nama_pengantar"] == "Ayah"


def test_register_rfid_dialog_layout_and_slots():
    from app.main import app

    code, html = _run_asgi_full(app, "/admin/murid")
    assert code == 200
    assert 'id="register-dialog"' in html
    assert 'class="register-modal-body"' in html
    assert 'class="card-slot-box' in html
    assert 'name="card_slot"' in html
    assert "btn-cancel-register" in html


def test_import_page_and_template_download():
    from app.main import app

    code, html = _run_asgi_full(app, "/admin/import")
    assert code == 200
    assert "Impor Data Anak" in html
    assert "Unduh Template Berpanduan" in html
    assert "/admin/import/template.xlsx" in html

    # Unduh template
    messages = []
    body = bytearray()

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)
        if message["type"] == "http.response.body":
            body.extend(message.get("body", b""))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/admin/import/template.xlsx",
        "raw_path": b"/admin/import/template.xlsx",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 1234),
        "server": ("127.0.0.1", 8000),
    }
    asyncio.run(app(scope, receive, send))
    assert messages[0]["status"] == 200

    from io import BytesIO
    from openpyxl import load_workbook
    wb = load_workbook(BytesIO(body), data_only=True)
    assert "Data Anak" in wb.sheetnames
    assert "Panduan Pengisian" in wb.sheetnames


def test_confirm_import_preserves_paket(tmp_path, monkeypatch):
    import time
    import urllib.parse
    from app.main import app
    from app.routers import admin as admin_module
    from app.services.students import StudentService

    db_path = tmp_path / "test_import_paket.db"
    students = StudentService(db_path)
    monkeypatch.setattr(admin_module, "students", students)
    monkeypatch.setattr(admin_module, "DB_PATH", db_path)

    # Simulasikan pratinjau dengan satu murid Paket B
    token = "test-token-123"
    admin_module.import_previews[token] = {
        "_created_at": time.time(),
        "rows": [
            {
                "nama": "Farhan Paket B",
                "nomor_urut": 15,
                "paket": "B",
                "extra_data": {},
            }
        ],
        "problems": [],
    }

    payload = urllib.parse.urlencode({"token": token}).encode()
    headers = [
        (b"content-type", b"application/x-www-form-urlencoded"),
        (b"content-length", str(len(payload)).encode()),
        (b"origin", b"http://127.0.0.1:8000"),
        (b"sec-fetch-site", b"same-origin"),
    ]

    status = _run_asgi(
        app,
        "/admin/import/konfirmasi",
        "127.0.0.1",
        method="POST",
        headers=headers,
        body=payload,
    )
    assert status == 303

    # Verifikasi data tersimpan di database dengan paket B
    saved = students.list_students()
    assert len(saved) == 1
    assert saved[0]["nama"] == "Farhan Paket B"
    assert saved[0]["nomor_urut"] == 15
    assert saved[0]["paket"] == "B"


def test_enable_and_disable_field_routes(tmp_path, monkeypatch):
    from app.main import app
    from app.routers import admin as admin_module

    db_path = tmp_path / "fields_test.db"
    test_students = StudentService(db_path)
    monkeypatch.setattr(admin_module, "students", test_students)
    monkeypatch.setattr(admin_module, "DB_PATH", db_path)

    fid = test_students.add_field("Kontak Wali", 1)
    assert test_students.fields()[0]["aktif"] == 1

    headers = [
        (b"origin", b"http://127.0.0.1:8000"),
        (b"sec-fetch-site", b"same-origin"),
    ]

    # Nonaktifkan field
    status = _run_asgi(app, f"/admin/fields/{fid}/nonaktif", "127.0.0.1", method="POST", headers=headers)
    assert status == 303
    assert test_students.fields()[0]["aktif"] == 0

    # Aktifkan kembali field
    status = _run_asgi(app, f"/admin/fields/{fid}/aktif", "127.0.0.1", method="POST", headers=headers)
    assert status == 303
    assert test_students.fields()[0]["aktif"] == 1


def test_rfid_attendance_can_be_edited_and_deleted_buntu_3(tmp_path, monkeypatch):
    import urllib.parse
    from datetime import datetime
    from app.services.students import StudentService
    from app.services.attendance import AttendanceService
    from app.services.reports import ReportService
    import app.routers.admin as admin_module
    from app.main import app

    db_path = tmp_path / "test_buntu3.db"
    students = StudentService(db_path)
    attendance_svc = AttendanceService(db_path)
    reports = ReportService(db_path)

    monkeypatch.setattr(admin_module, "students", students)
    monkeypatch.setattr(admin_module, "reports", reports)
    monkeypatch.setattr(admin_module, "DB_PATH", db_path)

    today = datetime.now().astimezone().date().isoformat()
    parts = today.split("-")
    today_formatted = f"{parts[2]}/{parts[1]}/{parts[0]}"

    # Tambah murid dan kartu RFID
    sid = students.save_student(None, "Rian", 1, {}, paket="A")
    students.register_card(sid, "CARD-123456", slot=1)

    # Tap kartu -> tercatat absensi dengan sumber = 'kartu'
    result = attendance_svc.tap("CARD-123456")
    assert result["hasil"] == "berhasil"

    from app.db import connect
    with connect(db_path) as conn:
        att_row = conn.execute("SELECT id, sumber FROM absensi WHERE santri_id = ? AND tanggal = ?", (sid, today)).fetchone()
        assert att_row is not None
        assert att_row["sumber"] == "kartu"
        att_id = att_row["id"]

    # 1. Pastikan di halaman Hari Ini tombol Ubah dan Hapus muncul meskipun sumber == 'kartu'
    code, html = _run_asgi_full(app, "/admin/hari-ini")
    assert code == 200
    assert "btn-open-edit-modal" in html
    assert f"/admin/absensi-manual/{att_id}/hapus" in html
    assert 'data-student-name="Rian"' in html

    # 2. Edit absensi via form absensi-manual
    payload = urllib.parse.urlencode({
        "student_id": sid,
        "tanggal": today_formatted,
        "status": "Hadir",
        "waktu": "07.20",
        "waktu_pulang": "13.00",
        "status_pulang": "Tepat Waktu",
        "catatan": "Koreksi absensi kartu",
        "return_to": "/admin/hari-ini",
    }).encode("utf-8")

    status, location = _post_form(app, "/admin/absensi-manual", payload)
    assert status == 303
    assert location == "/admin/hari-ini"

    # Periksa data terupdate di database dan sumber tercatat menjadi 'manual'
    rows = reports.attendance_rows(today, today)
    assert len(rows) == 1
    assert rows[0]["waktu"] == "07:20"
    assert rows[0]["waktu_pulang"] == "13:00"
    assert rows[0]["catatan"] == "Koreksi absensi kartu"
    assert rows[0]["sumber"] == "manual"

    # 3. Hapus absensi via POST /admin/absensi-manual/{att_id}/hapus
    headers = [
        (b"origin", b"http://127.0.0.1:8000"),
        (b"sec-fetch-site", b"same-origin"),
    ]
    status = _run_asgi(app, f"/admin/absensi-manual/{att_id}/hapus", "127.0.0.1", method="POST", headers=headers)
    assert status == 303

    # Periksa record absensi benar-benar terhapus dari database
    rows_after = reports.attendance_rows(today, today)
    assert len(rows_after) == 0


def test_root_redirects_to_admin():
    from app.main import app

    messages = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 1234),
        "server": ("127.0.0.1", 8000),
    }
    asyncio.run(app(scope, receive, send))
    assert messages[0]["status"] == 307
    headers = dict(messages[0]["headers"])
    assert headers.get(b"location") == b"/admin"


def test_manual_status_pulang_sync_and_display(tmp_path, monkeypatch):
    import urllib.parse
    from app.main import app
    from app.routers import admin as admin_module
    from app.services.reports import ReportService
    from app.services.students import StudentService

    db_path = tmp_path / "test_status_pulang.db"
    students = StudentService(db_path)
    reports = ReportService(db_path)
    monkeypatch.setattr(admin_module, "students", students)
    monkeypatch.setattr(admin_module, "reports", reports)
    monkeypatch.setattr(admin_module, "DB_PATH", db_path)

    from datetime import datetime
    today = datetime.now().astimezone().date().isoformat()
    parts = today.split("-")
    today_formatted = f"{parts[2]}/{parts[1]}/{parts[0]}"

    sid = students.save_student(None, "Fathir", 1, {}, paket="A")

    # 1. Input manual dengan status_pulang = 'Denda Keterlambatan' dan denda_menit = 20
    payload = urllib.parse.urlencode({
        "student_id": sid,
        "tanggal": today_formatted,
        "status": "Hadir",
        "waktu": "07.00",
        "waktu_pulang": "13.35",
        "status_pulang": "Denda Keterlambatan",
        "denda_menit": "20",
        "return_to": "/admin/hari-ini",
    }).encode("utf-8")

    status, location = _post_form(app, "/admin/absensi-manual", payload)
    assert status == 303

    # Cek database (hanya status_pulang yang disimpan, tanpa kolom denda_menit)
    rows = reports.attendance_rows(today, today)
    assert len(rows) == 1
    assert rows[0]["status_pulang"] == "Denda Keterlambatan"

    # Cek di today.html: badge error muncul dengan '20 mnt', tidak ada 'Belum pulang'
    code, html = _run_asgi_full(app, "/admin/hari-ini")
    assert code == 200
    assert "Denda Keterlambatan" in html
    assert "20 mnt" in html
    assert "Belum pulang" not in html

    # Cek di reports.html: badge error muncul
    code_rep, html_rep = _run_asgi_full(app, f"/admin/rekap?start={today}&end={today}")
    assert code_rep == 200
    assert "Denda Keterlambatan" in html_rep
    assert "20 mnt" in html_rep

    # 2. Update status_pulang menjadi 'Tepat Waktu'
    payload2 = urllib.parse.urlencode({
        "student_id": sid,
        "tanggal": today_formatted,
        "status": "Hadir",
        "waktu": "07.00",
        "waktu_pulang": "13.00",
        "status_pulang": "Tepat Waktu",
        "return_to": "/admin/hari-ini",
    }).encode("utf-8")

    status2, _ = _post_form(app, "/admin/absensi-manual", payload2)
    assert status2 == 303

    rows2 = reports.attendance_rows(today, today)
    assert rows2[0]["status_pulang"] == "Tepat Waktu"

    code2, html2 = _run_asgi_full(app, "/admin/hari-ini")
    assert code2 == 200
    assert "Tepat Waktu" in html2
    assert "Belum pulang" not in html2

    # 3. Input manual waktu_pulang terisi tapi status_pulang kosong -> default otomatis ke 'Tepat Waktu'
    payload3 = urllib.parse.urlencode({
        "student_id": sid,
        "tanggal": today_formatted,
        "status": "Hadir",
        "waktu": "07.00",
        "waktu_pulang": "13.10",
        "status_pulang": "",
        "return_to": "/admin/hari-ini",
    }).encode("utf-8")

    status3, _ = _post_form(app, "/admin/absensi-manual", payload3)
    assert status3 == 303

    rows3 = reports.attendance_rows(today, today)
    assert rows3[0]["status_pulang"] == "Tepat Waktu"


def test_manual_attendance_automatic_late_penalty_ambigu_3(tmp_path, monkeypatch):
    import urllib.parse
    from app.main import app
    from app.routers import admin as admin_module
    from app.services.reports import ReportService
    from app.services.students import StudentService

    db_path = tmp_path / "test_denda_manual.db"
    students = StudentService(db_path)
    reports = ReportService(db_path)
    monkeypatch.setattr(admin_module, "students", students)
    monkeypatch.setattr(admin_module, "reports", reports)
    monkeypatch.setattr(admin_module, "DB_PATH", db_path)

    from datetime import datetime
    today = datetime.now().astimezone().date().isoformat()
    parts = today.split("-")
    today_formatted = f"{parts[2]}/{parts[1]}/{parts[0]}"

    # Siswa Paket A (batas default 13:15)
    sid_a = students.save_student(None, "Santri Paket A", 1, {}, paket="A")
    # Siswa Paket B (batas default 16:15)
    sid_b = students.save_student(None, "Santri Paket B", 2, {}, paket="B")

    # 1. Siswa Paket A pulang pukul 13.35 (terlambat 20 menit) tanpa isi status_pulang atau denda_menit
    payload_a_late = urllib.parse.urlencode({
        "student_id": sid_a,
        "tanggal": today_formatted,
        "status": "Hadir",
        "waktu": "07.00",
        "waktu_pulang": "13.35",
        "status_pulang": "",
        "denda_menit": 0,
        "return_to": "/admin/hari-ini",
    }).encode("utf-8")
    status, _ = _post_form(app, "/admin/absensi-manual", payload_a_late)
    assert status == 303

    rows_a = reports.attendance_rows(today, today, student_id=sid_a)
    assert len(rows_a) == 1
    assert rows_a[0]["status_pulang"] == "Denda Keterlambatan"
    # UI menampilkan terlambat 20 menit secara dinamis
    code, html = _run_asgi_full(app, "/admin/hari-ini")
    assert "Denda Keterlambatan" in html
    assert "20 mnt" in html

    # 2. Siswa Paket A pulang pukul 13.10 (tepat waktu)
    payload_a_ontime = urllib.parse.urlencode({
        "student_id": sid_a,
        "tanggal": today_formatted,
        "status": "Hadir",
        "waktu": "07.00",
        "waktu_pulang": "13.10",
        "status_pulang": "",
        "return_to": "/admin/hari-ini",
    }).encode("utf-8")
    status, _ = _post_form(app, "/admin/absensi-manual", payload_a_ontime)
    assert status == 303

    rows_a2 = reports.attendance_rows(today, today, student_id=sid_a)
    assert rows_a2[0]["status_pulang"] == "Tepat Waktu"

    # 3. Siswa Paket B pulang pukul 16.45 (terlambat 30 menit)
    payload_b_late = urllib.parse.urlencode({
        "student_id": sid_b,
        "tanggal": today_formatted,
        "status": "Hadir",
        "waktu": "07.00",
        "waktu_pulang": "16.45",
        "status_pulang": "",
        "return_to": "/admin/hari-ini",
    }).encode("utf-8")
    status, _ = _post_form(app, "/admin/absensi-manual", payload_b_late)
    assert status == 303

    rows_b = reports.attendance_rows(today, today, student_id=sid_b)
    assert len(rows_b) == 1
    assert rows_b[0]["status_pulang"] == "Denda Keterlambatan"
    # UI menampilkan terlambat 30 menit secara dinamis
    code_b, html_b = _run_asgi_full(app, "/admin/hari-ini")
    assert "30 mnt" in html_b

    # 4. Siswa Paket B pulang pukul 16.00 (tepat waktu)
    payload_b_ontime = urllib.parse.urlencode({
        "student_id": sid_b,
        "tanggal": today_formatted,
        "status": "Hadir",
        "waktu": "07.00",
        "waktu_pulang": "16.00",
        "status_pulang": "",
        "return_to": "/admin/hari-ini",
    }).encode("utf-8")
    status, _ = _post_form(app, "/admin/absensi-manual", payload_b_ontime)
    assert status == 303

    rows_b2 = reports.attendance_rows(today, today, student_id=sid_b)
    assert rows_b2[0]["status_pulang"] == "Tepat Waktu"


def test_custom_tolerance_settings_ambigu_4(tmp_path, monkeypatch):
    import urllib.parse
    from app.main import app
    from app.routers import admin as admin_module
    from app.services.attendance import AttendanceService
    from app.services.reports import ReportService
    from app.services.students import StudentService
    from app.db import connect, get_setting

    db_path = tmp_path / "test_custom_tolerance.db"
    students = StudentService(db_path)
    reports = ReportService(db_path)
    attendance = AttendanceService(db_path)
    monkeypatch.setattr(admin_module, "students", students)
    monkeypatch.setattr(admin_module, "reports", reports)
    monkeypatch.setattr(admin_module, "DB_PATH", db_path)

    # 1. Cek default di fields_page: 13.15 dan 16.15
    code, html = _run_asgi_full(app, "/admin/fields")
    assert code == 200
    assert 'name="jam_toleransi_paket_a"' in html
    assert 'name="jam_toleransi_paket_b"' in html
    assert 'value="13.15"' in html
    assert 'value="16.15"' in html

    # 2. Simpan jam toleransi custom: Paket A = 13.30, Paket B = 16.45
    payload_save = urllib.parse.urlencode({
        "jeda_tap_pulang_menit": 45,
        "jam_toleransi_paket_a": "13.30",
        "jam_toleransi_paket_b": "16.45",
    }).encode("utf-8")
    status, _ = _post_form(app, "/admin/settings/presensi", payload_save)
    assert status == 303

    with connect(db_path) as conn:
        assert get_setting(conn, "jeda_tap_pulang_menit") == "45"
        assert get_setting(conn, "jam_toleransi_paket_a") == "13:30"
        assert get_setting(conn, "jam_toleransi_paket_b") == "16:45"

    # Cek nilai terbaru di-render di fields_page
    code2, html2 = _run_asgi_full(app, "/admin/fields")
    assert 'value="13.30"' in html2
    assert 'value="16.45"' in html2

    # 3. Uji absensi manual dengan batas toleransi baru (13:30 untuk Paket A)
    from datetime import datetime
    today = datetime.now().astimezone().date().isoformat()
    parts = today.split("-")
    today_formatted = f"{parts[2]}/{parts[1]}/{parts[0]}"

    sid_a = students.save_student(None, "Anak Paket A Toleransi", 1, {}, paket="A")

    # Pulang pukul 13.25: sebelumnya denda (> 13:15), sekarang TEPAT WAKTU (<= 13:30)
    payload_ontime = urllib.parse.urlencode({
        "student_id": sid_a,
        "tanggal": today_formatted,
        "status": "Hadir",
        "waktu": "07.00",
        "waktu_pulang": "13.25",
        "status_pulang": "",
        "return_to": "/admin/hari-ini",
    }).encode("utf-8")
    st, _ = _post_form(app, "/admin/absensi-manual", payload_ontime)
    assert st == 303
    rows = reports.attendance_rows(today, today, student_id=sid_a)
    assert rows[0]["status_pulang"] == "Tepat Waktu"

    # Pulang pukul 13.40: lewat batas 13:30 -> DENDA KETERLAMBATAN (terlambat 10 mnt)
    payload_late = urllib.parse.urlencode({
        "student_id": sid_a,
        "tanggal": today_formatted,
        "status": "Hadir",
        "waktu": "07.00",
        "waktu_pulang": "13.40",
        "status_pulang": "",
        "return_to": "/admin/hari-ini",
    }).encode("utf-8")
    st2, _ = _post_form(app, "/admin/absensi-manual", payload_late)
    assert st2 == 303
    rows2 = reports.attendance_rows(today, today, student_id=sid_a)
    assert rows2[0]["status_pulang"] == "Denda Keterlambatan"











