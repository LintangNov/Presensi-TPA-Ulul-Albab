from __future__ import annotations

from pathlib import Path
from typing import Any

from app.db import connect, get_setting


class ReportService:
    def __init__(self, db_path: Path):
        self.db_path = db_path

    def attendance_rows(
        self,
        start: str,
        end: str,
        student_id: int | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["a.tanggal BETWEEN ? AND ?"]
        params: list[Any] = [start, end]
        if student_id:
            clauses.append("s.id = ?")
            params.append(student_id)
        if status:
            clauses.append("a.status = ?")
            params.append(status)
        with connect(self.db_path) as connection:
            rows = connection.execute(
                "SELECT a.tanggal, s.nomor_urut, s.nama, s.paket, a.waktu, a.waktu_pulang, a.status_pulang, "
                "a.status, a.sumber, a.catatan, a.nama_pengantar, a.nama_penjemput, a.alasan_tanpa_kartu, a.alasan_penjemputan_tanpa_kartu, s.id AS santri_id, s.extra_data "
                "FROM absensi a JOIN santri s ON s.id = a.santri_id "
                f"WHERE {' AND '.join(clauses)} ORDER BY a.tanggal, s.nomor_urut, s.nama",
                params,
            ).fetchall()
            tpa_dates = {
                row["tanggal"]
                for row in connection.execute(
                    "SELECT DISTINCT tanggal FROM absensi WHERE tanggal BETWEEN ? AND ?",
                    (start, end),
                ).fetchall()
            }
            active_students = connection.execute(
                "SELECT id, nomor_urut, nama, paket, extra_data FROM santri WHERE aktif = 1"
                + (" AND id = ?" if student_id else ""),
                (student_id,) if student_id else (),
            ).fetchall()
            recorded = {
                (row["santri_id"], row["tanggal"])
                for row in connection.execute(
                    "SELECT santri_id, tanggal FROM absensi WHERE tanggal BETWEEN ? AND ?",
                    (start, end),
                ).fetchall()
            }
        result = [dict(row) for row in rows]
        if not status or status == "Alpha":
            for student in active_students:
                student_keys = student.keys() if hasattr(student, "keys") else []
                paket_val = student["paket"] if "paket" in student_keys else "A"
                for day in sorted(tpa_dates):
                    if (student["id"], day) not in recorded:
                        result.append(
                            {
                                "tanggal": day,
                                "nomor_urut": student["nomor_urut"],
                                "nama": student["nama"],
                                "paket": paket_val,
                                "waktu": None,
                                "waktu_pulang": None,
                                "status_pulang": None,
                                "status": "Alpha",
                                "sumber": "otomatis",
                                "catatan": None,
                                "nama_pengantar": None,
                                "nama_penjemput": None,
                                "alasan_tanpa_kartu": None,
                                "alasan_penjemputan_tanpa_kartu": None,
                                "santri_id": student["id"],
                                "extra_data": student["extra_data"],
                            }
                        )
        return sorted(result, key=lambda row: (row["tanggal"], row["nomor_urut"] or 0, row["nama"]))

    def summary(
        self, start: str, end: str, student_id: int | None = None
    ) -> list[dict[str, Any]]:
        with connect(self.db_path) as connection:
            students = connection.execute(
                "SELECT id, nomor_urut, nama FROM santri WHERE aktif = 1 "
                + ("AND id = ?" if student_id else "")
                + " ORDER BY nomor_urut, nama",
                (student_id,) if student_id else (),
            ).fetchall()
            attendance = connection.execute(
                "SELECT santri_id, tanggal, status FROM absensi WHERE tanggal BETWEEN ? AND ?",
                (start, end),
            ).fetchall()
            tpa_dates = {
                row["tanggal"]
                for row in attendance
            }
        by_student: dict[int, dict[str, int]] = {}
        for row in attendance:
            counts = by_student.setdefault(
                row["santri_id"], {"Hadir": 0, "Izin": 0, "Sakit": 0, "Alpha": 0}
            )
            if row["status"] in counts:
                counts[row["status"]] += 1
        result = []
        for student in students:
            counts = by_student.setdefault(
                student["id"], {"Hadir": 0, "Izin": 0, "Sakit": 0, "Alpha": 0}
            )
            recorded_dates = {
                row["tanggal"]
                for row in attendance
                if row["santri_id"] == student["id"]
            }
            counts["Alpha"] += len(tpa_dates - recorded_dates)
            result.append(
                {
                    "nomor_urut": student["nomor_urut"],
                    "nama": student["nama"],
                    **counts,
                }
            )
        return result

    def save_manual(
        self,
        student_id: int,
        tanggal: str,
        status: str,
        waktu: str | None,
        catatan: str | None,
        waktu_pulang: str | None = None,
        status_pulang: str | None = None,
        denda_menit: int = 0,
        nama_pengantar: str | None = None,
        nama_penjemput: str | None = None,
        alasan_tanpa_kartu: str | None = None,
        alasan_penjemputan_tanpa_kartu: str | None = None,
    ) -> None:
        if status not in {"Hadir", "Izin", "Sakit", "Alpha"}:
            raise ValueError("Status absensi tidak valid.")
        with connect(self.db_path) as connection:
            s_row = connection.execute(
                "SELECT paket FROM santri WHERE id = ?", (student_id,)
            ).fetchone()
            paket = s_row["paket"] if s_row and s_row["paket"] else "A"

            clean_waktu = waktu.strip().replace(".", ":") if waktu else None
            clean_wp = waktu_pulang.strip().replace(".", ":") if waktu_pulang else None
            clean_sp = status_pulang.strip() if status_pulang else None

            if clean_wp:
                tol_key = "jam_toleransi_paket_b" if paket == "B" else "jam_toleransi_paket_a"
                def_limit = "16:15" if paket == "B" else "13:15"
                tol_setting = get_setting(connection, tol_key) or def_limit

                wp_parts = clean_wp.split(":")
                tol_parts = tol_setting.split(":")
                try:
                    wp_mins = int(wp_parts[0]) * 60 + int(wp_parts[1])
                    tol_mins = int(tol_parts[0]) * 60 + int(tol_parts[1])
                    if wp_mins > tol_mins:
                        if not clean_sp or clean_sp == "Tepat Waktu":
                            clean_sp = "Denda Keterlambatan"
                    else:
                        if not clean_sp or clean_sp == "Denda Keterlambatan":
                            clean_sp = "Tepat Waktu"
                except (ValueError, IndexError):
                    if not clean_sp:
                        clean_sp = "Tepat Waktu"
            else:
                clean_wp = None
                clean_sp = None if not clean_sp else clean_sp

            connection.execute(
                "INSERT INTO absensi (santri_id, tanggal, waktu, waktu_pulang, status_pulang, status, sumber, catatan, nama_pengantar, nama_penjemput, alasan_tanpa_kartu, alasan_penjemputan_tanpa_kartu) "
                "VALUES (?, ?, ?, ?, ?, ?, 'manual', ?, ?, ?, ?, ?) "
                "ON CONFLICT(santri_id, tanggal) DO UPDATE SET waktu=excluded.waktu, "
                "waktu_pulang=excluded.waktu_pulang, status_pulang=excluded.status_pulang, "
                "status=excluded.status, sumber='manual', catatan=excluded.catatan, "
                "nama_pengantar=excluded.nama_pengantar, nama_penjemput=excluded.nama_penjemput, "
                "alasan_tanpa_kartu=excluded.alasan_tanpa_kartu, alasan_penjemputan_tanpa_kartu=excluded.alasan_penjemputan_tanpa_kartu",
                (
                    student_id,
                    tanggal,
                    clean_waktu or None,
                    clean_wp or None,
                    clean_sp or None,
                    status,
                    catatan or None,
                    nama_pengantar,
                    nama_penjemput,
                    alasan_tanpa_kartu or None,
                    alasan_penjemputan_tanpa_kartu or None,
                ),
            )

    def delete_manual(self, attendance_id: int) -> None:
        with connect(self.db_path) as connection:
            connection.execute(
                "DELETE FROM absensi WHERE id = ?",
                (attendance_id,),
            )
