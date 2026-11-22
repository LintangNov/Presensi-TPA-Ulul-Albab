from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.db import connect, get_setting, initialize, set_setting

RESULTS = {
    "berhasil",
    "pulang",
    "denda",
    "duplikat",
    "tidak_dikenal",
    "tidak_aktif",
    "registrasi",
    "uid_terpakai",
}
MAX_AGE_MS = 120_000  # Maksimal toleransi latensi tap adalah 2 menit (120.000 ms)


def normalize_uid(uid: str) -> str:
    value = uid.strip().upper()
    return re.sub(r"^[^A-Z0-9]+|[^A-Z0-9]+$", "", value)


def now_local() -> datetime:
    return datetime.now().astimezone()


def parse_time_minutes(time_str: str | None) -> int:
    if not time_str or not isinstance(time_str, str):
        return 0
    clean = time_str.strip().replace(".", ":")
    parts = clean.split(":")
    if len(parts) >= 2:
        try:
            return int(parts[0]) * 60 + int(parts[1])
        except (ValueError, TypeError):
            return 0
    return 0


class AttendanceService:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        initialize(db_path)

    def add_student(
        self,
        name: str,
        uid: str | None = None,
        active: bool = True,
        number: int | None = None,
        paket: str = "A",
    ) -> int:
        from app.services.students import StudentService

        student_service = StudentService(self.db_path)
        sid = student_service.save_student(None, name, number, {}, paket=paket)
        if not active:
            student_service.set_active(sid, False)
        if uid:
            student_service.register_card(sid, uid, slot=1)
        return sid

    def set_registration(self, student_id: int, minutes: int = 2) -> None:
        expires = now_local() + timedelta(minutes=minutes)
        with connect(self.db_path) as connection:
            if connection.execute(
                "SELECT 1 FROM santri WHERE id = ?", (student_id,)
            ).fetchone() is None:
                raise ValueError("Anak tidak ditemukan.")
            set_setting(connection, "registrasi_santri_id", str(student_id))
            set_setting(connection, "registrasi_expires", expires.isoformat())

    def tap(
        self,
        uid: str,
        client_id: str | None = None,
        client_tap_id: str | None = None,
        age_ms: int = 0,
        current_time: datetime | None = None,
    ) -> dict[str, Any]:
        normalized = normalize_uid(uid)
        if age_ms < 0:
            age_ms = 0
        elif age_ms > MAX_AGE_MS:
            age_ms = MAX_AGE_MS
        tap_time = (current_time or now_local()) - timedelta(milliseconds=age_ms)
        tap_timestamp = tap_time.isoformat(timespec="seconds")
        date = tap_time.date().isoformat()
        time = tap_time.time().replace(microsecond=0).isoformat()

        with connect(self.db_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = None
            if client_id and client_tap_id:
                existing = connection.execute(
                    "SELECT * FROM tap_log WHERE client_id = ? AND client_tap_id = ?",
                    (client_id, client_tap_id),
                ).fetchone()
            if existing:
                return self._response_for_log(connection, existing)

            registration_id = get_setting(connection, "registrasi_santri_id")
            registration_expires = get_setting(connection, "registrasi_expires")
            registration_active = False
            if registration_id and registration_expires:
                try:
                    registration_active = now_local() < datetime.fromisoformat(
                        registration_expires
                    )
                except ValueError:
                    registration_active = False

            card = connection.execute(
                "SELECT k.rfid_uid AS card_uid, k.nomor_kartu_custom, k.slot, k.label AS card_label, s.* "
                "FROM kartu_santri k JOIN santri s ON k.santri_id = s.id WHERE k.rfid_uid = ?",
                (normalized,),
            ).fetchone()
            if card:
                student = card
            else:
                student = connection.execute(
                    "SELECT * FROM santri WHERE rfid_uid = ?", (normalized,)
                ).fetchone()

            result = "tidak_dikenal"
            student_id = None
            waktu = None
            tipe_tap = None
            denda_menit = 0
            custom_message = None

            if registration_active:
                target_id = int(registration_id)
                if student and student["id"] != target_id:
                    result = "uid_terpakai"
                    student_id = None
                elif student is None:
                    target_row = connection.execute(
                        "SELECT * FROM santri WHERE id = ?", (target_id,)
                    ).fetchone()
                    if target_row:
                        nomor_kartu = str(target_row["nomor_urut"]) if target_row["nomor_urut"] is not None else ""
                        has_slot1 = connection.execute(
                            "SELECT 1 FROM kartu_santri WHERE santri_id = ? AND slot = 1", (target_id,)
                        ).fetchone()
                        slot = 2 if has_slot1 else 1
                        label = "Kartu 2" if slot == 2 else "Kartu 1"
                        now_str = now_local().isoformat(timespec="seconds")
                        connection.execute(
                            "INSERT INTO kartu_santri (santri_id, rfid_uid, nomor_kartu_custom, slot, label, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            (target_id, normalized, nomor_kartu, slot, label, now_str),
                        )
                        if slot == 1 or not target_row["rfid_uid"]:
                            connection.execute(
                                "UPDATE santri SET rfid_uid = ? WHERE id = ?",
                                (normalized, target_id),
                            )
                    set_setting(connection, "registrasi_santri_id", None)
                    set_setting(connection, "registrasi_expires", None)
                    student = connection.execute(
                        "SELECT * FROM santri WHERE id = ?", (target_id,)
                    ).fetchone()
                    result = "registrasi"
                    student_id = target_id
                else:
                    result = "registrasi"
                    student_id = target_id
            elif student is None:
                result = "tidak_dikenal"
            elif not student["aktif"]:
                result = "tidak_aktif"
                student_id = student["id"]
            else:
                student_id = student["id"]
                attendance = connection.execute(
                    "SELECT * FROM absensi WHERE santri_id = ? AND tanggal = ?",
                    (student_id, date),
                ).fetchone()

                if not attendance:
                    # Tap pertama hari ini -> Absen Masuk
                    tipe_tap = "masuk"
                    result = "berhasil"
                    waktu = time
                    catatan = "Masuk sebelum jam operasional" if time < "06:30:00" else None
                    connection.execute(
                        "INSERT INTO absensi "
                        "(santri_id, tanggal, waktu, status, sumber, catatan) "
                        "VALUES (?, ?, ?, 'Hadir', 'kartu', ?)",
                        (student_id, date, time, catatan),
                    )
                else:
                    # Sudah ada absensi hari ini
                    waktu_masuk = attendance["waktu"]
                    waktu_pulang_existing = attendance["waktu_pulang"]

                    masuk_mins = parse_time_minutes(waktu_masuk) if waktu_masuk else 0
                    current_mins = parse_time_minutes(time)
                    diff_mins = current_mins - masuk_mins

                    student_keys = student.keys() if hasattr(student, "keys") else []
                    paket = student["paket"] if "paket" in student_keys else "A"

                    # Ambil setting jeda tap pulang (default: 60 menit)
                    jeda_setting = get_setting(connection, "jeda_tap_pulang_menit")
                    try:
                        jeda_menit = int(jeda_setting) if jeda_setting else 60
                    except (ValueError, TypeError):
                        jeda_menit = 60

                    # Jam keluar normal per paket:
                    # Paket A (Half Day): 13:00 (780 menit)
                    # Paket B (Full Day): 16:00 (960 menit)
                    jam_pulang_mins = (16 * 60) if paket == "B" else (13 * 60)
                    jam_pulang_str = "16:00" if paket == "B" else "13:00"

                    # Tap keluar hanya bisa dilakukan x menit setelah tap masuk
                    # ATAU jam keluar masing-masing paket sudah tiba
                    boleh_pulang = (diff_mins >= jeda_menit) or (current_mins >= jam_pulang_mins)

                    if not waktu_pulang_existing:
                        if diff_mins < 1:
                            # Tap dalam selisih kurang dari 1 menit setelah masuk -> duplikat masuk instan
                            result = "duplikat"
                            waktu = waktu_masuk
                            tipe_tap = "masuk"
                            custom_message = f"Absensi masuk baru saja dicatat pada pukul {waktu_masuk}."
                        elif not boleh_pulang:
                            # Belum boleh tap pulang (mencegah kartu tidak sengaja ter-tap 2 kali di pagi hari)
                            result = "duplikat"
                            waktu = waktu_masuk
                            tipe_tap = "masuk"
                            custom_message = (
                                f"Absensi masuk baru saja dicatat pada pukul {waktu_masuk}. "
                                f"Tap pulang baru dapat dilakukan setelah jeda {jeda_menit} menit "
                                f"atau mulai pukul {jam_pulang_str}."
                            )
                        else:
                            # Tap kedua -> Penjemputan / Pulang
                            tipe_tap = "pulang"
                            waktu = time

                            # Batas penjemputan dan toleransi (dinamis dari pengaturan)
                            tol_key = "jam_toleransi_paket_b" if paket == "B" else "jam_toleransi_paket_a"
                            def_limit = "16:15" if paket == "B" else "13:15"
                            tol_setting = get_setting(connection, tol_key) or def_limit
                            tol_clean = tol_setting.strip().replace(".", ":")
                            try:
                                tol_parts = tol_clean.split(":")
                                toleransi_mins = int(tol_parts[0]) * 60 + int(tol_parts[1])
                            except Exception:
                                toleransi_mins = (16 * 60 + 15) if paket == "B" else (13 * 60 + 15)
                                tol_clean = def_limit

                            batas_teks = tol_clean.replace(":", ".")

                            if current_mins > toleransi_mins:
                                denda_menit = current_mins - toleransi_mins
                                status_pulang = "Denda Keterlambatan"
                                result = "denda"
                                custom_message = (
                                    f"Penjemputan lewat batas toleransi ({batas_teks}). "
                                    f"Terlambat {denda_menit} menit. Dikenakan denda."
                                )
                            else:
                                status_pulang = "Tepat Waktu"
                                result = "pulang"
                                custom_message = f"Penjemputan tepat waktu ({time}). Sampai jumpa!"

                            connection.execute(
                                "UPDATE absensi SET waktu_pulang = ?, status_pulang = ? "
                                "WHERE santri_id = ? AND tanggal = ?",
                                (time, status_pulang, student_id, date),
                            )
                    else:
                        # Sudah absen pulang sebelumnya
                        result = "duplikat"
                        waktu = waktu_pulang_existing
                        tipe_tap = "pulang"
                        custom_message = f"Anak sudah dijemput hari ini pada pukul {waktu_pulang_existing}."

            connection.execute(
                "INSERT INTO tap_log "
                "(rfid_uid, waktu_tap, hasil, santri_id, client_id, client_tap_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (normalized, tap_timestamp, result, student_id, client_id, client_tap_id),
            )
            public_student = None if result == "uid_terpakai" else student
            return self._response(
                result=result,
                student=public_student,
                waktu=waktu,
                tipe_tap=tipe_tap,
                denda_menit=denda_menit,
                custom_message=custom_message,
            )

    @staticmethod
    def _response(
        result: str,
        student: sqlite3.Row | None,
        waktu: str | None,
        tipe_tap: str | None = None,
        denda_menit: int = 0,
        custom_message: str | None = None,
    ) -> dict[str, Any]:
        default_messages = {
            "berhasil": "Absensi masuk berhasil dicatat.",
            "pulang": "Penjemputan tepat waktu berhasil dicatat.",
            "denda": "Penjemputan melewati batas waktu toleransi. Dikenakan denda.",
            "duplikat": "Anak sudah memiliki catatan absensi hari ini.",
            "tidak_dikenal": "Kartu belum terdaftar.",
            "tidak_aktif": "Data anak ini sedang tidak aktif.",
            "registrasi": "Kartu berhasil didaftarkan.",
            "uid_terpakai": "Kartu sudah dipakai anak lain.",
        }
        response: dict[str, Any] = {
            "hasil": result,
            "pesan": custom_message or default_messages.get(result, "Tap diproses."),
        }
        if result != "tidak_dikenal" and student:
            student_keys = student.keys() if hasattr(student, "keys") else []
            paket = student["paket"] if "paket" in student_keys else "A"
            nomor_custom = (
                student["nomor_kartu_custom"]
                if "nomor_kartu_custom" in student_keys and student["nomor_kartu_custom"]
                else (str(student["nomor_urut"]) if student["nomor_urut"] is not None else "")
            )
            card_label = student["card_label"] if "card_label" in student_keys else None
            response.update({
                "nama": student["nama"],
                "nomor_urut": student["nomor_urut"],
                "nomor_kartu_custom": nomor_custom,
                "card_label": card_label,
                "paket": paket,
                "paket_label": "Paket A (Half Day)" if paket == "A" else "Paket B (Full Day)",
            })
        if waktu:
            response["waktu"] = waktu
        if tipe_tap:
            response["tipe_tap"] = tipe_tap
        if denda_menit > 0:
            response["denda_menit"] = denda_menit
        return response

    def _response_for_log(
        self, connection: sqlite3.Connection, log: sqlite3.Row
    ) -> dict[str, Any]:
        student = (
            connection.execute(
                "SELECT k.rfid_uid AS card_uid, k.nomor_kartu_custom, k.slot, k.label AS card_label, s.* "
                "FROM santri s LEFT JOIN kartu_santri k ON k.santri_id = s.id AND k.rfid_uid = ? "
                "WHERE s.id = ?",
                (log["rfid_uid"], log["santri_id"]),
            ).fetchone()
            if log["santri_id"]
            else None
        )
        waktu = None
        tipe_tap = None
        denda_menit = 0
        if student and log["hasil"] in {"berhasil", "pulang", "denda", "duplikat"}:
            row = connection.execute(
                "SELECT * FROM absensi WHERE santri_id = ? ORDER BY id DESC LIMIT 1",
                (student["id"],),
            ).fetchone()
            if row:
                if log["hasil"] in {"pulang", "denda"}:
                    waktu = row["waktu_pulang"] or row["waktu"]
                    tipe_tap = "pulang"
                    if log["hasil"] == "denda" and waktu:
                        parts = waktu.split(":")
                        if len(parts) >= 2:
                            try:
                                w_mins = int(parts[0]) * 60 + int(parts[1])
                                t_mins = (16 * 60 + 15) if student.get("paket") == "B" else (13 * 60 + 15)
                                denda_menit = max(0, w_mins - t_mins)
                            except (ValueError, IndexError):
                                denda_menit = 0
                else:
                    waktu = row["waktu"]
                    tipe_tap = "masuk"
        return self._response(
            result=log["hasil"],
            student=student,
            waktu=waktu,
            tipe_tap=tipe_tap,
            denda_menit=denda_menit,
        )
