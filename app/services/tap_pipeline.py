from __future__ import annotations

import logging
import time
from typing import Any

from app.services.attendance import AttendanceService
from app.services.event_stream import EventBroadcaster
from app.services.students import StudentService

logger = logging.getLogger("absensi_tpa")

SESSION_TIMEOUT_SECONDS = 600  # 10 menit


class TapPipelineService:
    """Pipeline terpadu untuk pemrosesan kartu RFID baik dari reader fisik USB maupun simulator.

    Mengarahkan kartu ke alur registrasi jika dialog pendaftaran kartu sedang terbuka,
    atau ke alur absensi normal jika dialog pendaftaran tertutup.
    """

    def __init__(
        self,
        attendance_service: AttendanceService,
        student_service: StudentService,
        broadcaster: EventBroadcaster,
    ) -> None:
        self.attendance = attendance_service
        self.students = student_service
        self.broadcaster = broadcaster
        self.session: dict[str, Any] = {
            "active": False,
            "student_id": None,
            "student_name": None,
            "slot": 1,
            "updated_at": 0.0,
        }

    def set_registration_session(
        self,
        active: bool,
        student_id: int | None = None,
        slot: int = 1,
        student_name: str | None = None,
    ) -> dict[str, Any]:
        """Perbarui status sesi pendaftaran kartu saat dialog dibuka atau ditutup."""
        slot = 2 if slot == 2 else 1
        self.session = {
            "active": bool(active),
            "student_id": int(student_id) if (active and student_id is not None) else None,
            "student_name": str(student_name) if (active and student_name) else None,
            "slot": slot if active else 1,
            "updated_at": time.time(),
        }
        # Siarkan status sesi ke seluruh subscriber SSE (Admin, TV, Simulator HP)
        self.broadcaster.broadcast("registration_session", self.session)
        logger.info(
            "Sesi pendaftaran kartu diperbarui: active=%s, student_id=%s, slot=%s",
            self.session["active"],
            self.session["student_id"],
            self.session["slot"],
        )
        return self.session

    def get_registration_session(self) -> dict[str, Any]:
        """Ambil status sesi pendaftaran dengan pemeriksaan batas kedaluwarsa (auto-timeout)."""
        if self.session.get("active"):
            elapsed = time.time() - self.session.get("updated_at", 0)
            if elapsed > SESSION_TIMEOUT_SECONDS:
                logger.warning("Sesi pendaftaran kartu kedaluwarsa setelah %.0f detik.", elapsed)
                self.session = {
                    "active": False,
                    "student_id": None,
                    "student_name": None,
                    "slot": 1,
                    "updated_at": 0.0,
                }
                self.broadcaster.broadcast("registration_session", self.session)
        return self.session

    def process_unified_tap(
        self,
        uid: str,
        client_id: str | None = None,
        client_tap_id: str | None = None,
        age_ms: int = 0,
    ) -> dict[str, Any]:
        """Titik masuk tunggal pemrosesan tap kartu RFID."""
        clean_uid = uid.strip().upper()
        if not clean_uid:
            return {"mode": "error", "success": False, "pesan": "UID kartu tidak boleh kosong."}

        session = self.get_registration_session()

        # 1. JALUR REGISTRASI KARTU (Jika pop up sedang terbuka)
        if session.get("active") and session.get("student_id"):
            student_id = session["student_id"]
            slot = session.get("slot", 1)
            try:
                reg_result = self.students.register_card(student_id, clean_uid, slot=slot)
                student_name = reg_result.get("nama") or session.get("student_name") or "Anak"
                result = {
                    "mode": "register",
                    "success": True,
                    "student_id": student_id,
                    "student_name": student_name,
                    "slot": slot,
                    "uid": clean_uid,
                    "pesan": f"Kartu {slot} ({clean_uid}) berhasil didaftarkan untuk {student_name}",
                }
                logger.info("Pipeline: Pendaftaran kartu sukses: %s", result["pesan"])
                self.broadcaster.broadcast("card_registered", result)
                return result
            except Exception as exc:
                result = {
                    "mode": "register",
                    "success": False,
                    "student_id": student_id,
                    "student_name": session.get("student_name") or "Anak",
                    "slot": slot,
                    "uid": clean_uid,
                    "pesan": str(exc),
                }
                logger.warning("Pipeline: Gagal mendaftarkan kartu: %s", result["pesan"])
                self.broadcaster.broadcast("card_registration_error", result)
                return result

        # 2. JALUR ABSENSI NORMAL (Jika pop up tertutup)
        att_result = self.attendance.tap(
            clean_uid,
            client_id=client_id,
            client_tap_id=client_tap_id,
            age_ms=age_ms,
        )
        att_result["tap_id"] = f"tap_{int(time.time() * 1000)}"
        logger.info("Pipeline: Absensi tap %s untuk %s", att_result.get("hasil"), clean_uid)
        self.broadcaster.broadcast("tap_result", att_result)
        return {
            "mode": "attendance",
            **att_result,
        }
