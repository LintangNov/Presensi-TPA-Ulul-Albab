# Sistem Presensi TPA Ulul Albab - Catatan Pengembang USB-only

## Arsitektur

Aplikasi berjalan sepenuhnya di PC Windows:

- Server lokal: Backend FastAPI mendengarkan pada port 8000 (dapat diakses lokal PC maupun perangkat HP pada jaringan Wi-Fi lokal untuk pengujian).
- Admin dibuka di browser pada `/admin` (hanya dapat dibuka dari PC lokal `127.0.0.1`).
- Scanner dibuka sebagai jendela Edge app pada `/scan`.
- Simulator RFID dibuka melalui browser HP/PC pada `/sim`.
- Sinkronisasi real-time lintas-perangkat menggunakan Server-Sent Events (SSE) pada `/api/stream`.

`/api/ping` dipertahankan sebagai health-check lokal untuk script Windows.
Port utama adalah 8000; `Start-Absensi.bat` memakai port 8001 sampai 8010
bila port sebelumnya sedang dipakai.

## Menjalankan dari source

Jalankan langsung mode aplikasi desktop asli (native dual-window):
```text
.venv\Scripts\python.exe desktop_app.py
```

Atau jalankan server FastAPI manual dengan uvicorn untuk debugging API:
```text
.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Script/server menjalankan aplikasi pada port 8000, membuka halaman admin di browser, dan membuka
jendela scanner terpisah dengan `msedge.exe --app`.
- Admin lokal: `http://127.0.0.1:8000/admin`
- Scanner TV: `http://127.0.0.1:8000/scan`
- Simulator RFID di HP/PC: `http://<IP_PC>:8000/sim` (gunakan IP Wi-Fi PC, bukan 127.0.0.1 bila dibuka dari HP)

Gunakan `Matikan-Absensi.bat` untuk menghentikan aplikasi secara bersih.

## Cara kerja scanner

Reader mengirim karakter UID seperti keyboard dan mengakhiri UID dengan Enter.
Halaman scanner menangkap `keydown` di level `document`, bukan melalui input
field. Ketika jendela kehilangan fokus, scanner menampilkan:

> SCANNER TIDAK AKTIF - klik jendela ini

Tap tidak diantrikan ke jaringan karena server dan reader berada pada PC yang
sama. Hasil tap tetap memakai logika absensi lama: berhasil, duplikat, kartu
belum terdaftar, dan murid tidak aktif.

## Daftarkan Kartu

Pada halaman Data Murid, klik **Daftarkan Kartu**. Dialog akan memfokuskan
input, lalu reader mengirim UID dan Enter. Endpoint admin lokal menormalisasi
UID dan menolak kartu yang sudah dipakai murid lain. Setelah berhasil, dialog
tetap terbuka, input dikosongkan, dan fokus dikembalikan agar kartu berikutnya
dapat didaftarkan.

## Tes dan build

Jalankan tes:

```text
.venv\Scripts\python.exe -m pytest -q
```

Buat paket aplikasi desktop & installer:

```text
Build-Absensi.bat
```

Script di atas akan:
1. Membangun bundle folder aplikasi desktop di `dist\AbsensiTPA\`.
2. Mengecek compiler Inno Setup 6 (`iscc.exe`). Jika terpasang, akan langsung menghasilkan file `Setup-AbsensiTPA.exe` yang siap dibagikan ke klien.

Distribusi ke klien:
- **Opsi Installer (Rekomendasi)**: Cukup berikan file `Setup-AbsensiTPA.exe`. Klien tinggal klik ganda untuk instalasi otomatis (membuat shortcut di Desktop & Start Menu).
- **Opsi Portabel**: Berikan seluruh folder `dist\AbsensiTPA`. Klien cukup menjalankan `AbsensiTPA.exe` secara langsung tanpa perlu skrip `.bat` atau instalasi Python.

## Uji manual dengan reader asli

1. Jalankan Start dan pastikan admin serta scanner terbuka sebagai jendela
   terpisah.
2. Tambah murid tanpa UID, buka Daftarkan Kartu, tempel kartu, dan pastikan
   UID tampil setelah sukses.
3. Daftarkan kartu kedua tanpa menutup dialog.
4. Coba kartu yang sama pada murid lain dan pastikan pesan penolakan muncul.
5. Tap kartu terdaftar dan pastikan absensi berhasil.
6. Tap kartu yang sama sekali lagi dan pastikan hanya feedback “Sudah absen”.
7. Tap kartu yang belum terdaftar dan pastikan feedback yang benar.
8. Klik jendela admin saat scanner terbuka; pastikan peringatan scanner tidak
   aktif muncul dan karakter tidak diproses.
9. Klik kembali jendela scanner dan pastikan reader dapat dipakai lagi.
10. Pastikan data muncul di Absensi Hari Ini, rekap, dan export Excel.
11. Jalankan Matikan lalu Start kembali dan pastikan tidak ada instance ganda.
