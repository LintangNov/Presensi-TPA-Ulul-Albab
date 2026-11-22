@echo off
setlocal
cd /d "%~dp0"

echo [1/3] Menyiapkan environment...
if not exist ".venv\Scripts\python.exe" (
  echo Virtual environment tidak ditemukan. Jalankan setup terlebih dahulu.
  exit /b 1
)

echo [2/3] Membangun bundle aplikasi desktop Absensi TPA...
".venv\Scripts\python.exe" -m PyInstaller --clean --noconfirm AbsensiTPA.spec
if errorlevel 1 (
  echo Build PyInstaller gagal. Periksa log kesalahan di atas.
  exit /b 1
)

echo [3/3] Memeriksa compiler installer (Inno Setup)...
set "ISCC="
if exist "C:\Program Files (x86)\Inno Setup 6\iscc.exe" (
  set "ISCC=C:\Program Files (x86)\Inno Setup 6\iscc.exe"
) else if exist "C:\Program Files\Inno Setup 6\iscc.exe" (
  set "ISCC=C:\Program Files\Inno Setup 6\iscc.exe"
) else (
  where iscc >nul 2>&1
  if not errorlevel 1 set "ISCC=iscc"
)

if defined ISCC (
  echo Mengompilasi installer Setup-AbsensiTPA.exe...
  "%ISCC%" installer.iss
  if not errorlevel 1 (
    echo ========================================================
    echo SUKSES: Installer dibuat -^> Setup-AbsensiTPA.exe
    echo ========================================================
    exit /b 0
  )
)

echo ========================================================
echo SUKSES: Folder aplikasi berhasil dibuat di: dist\AbsensiTPA
echo Untuk membuat installer Setup-AbsensiTPA.exe:
echo 1. Unduh ^& instal Inno Setup 6 (gratis): https://jrsoftware.org/isdl.php
echo 2. Klik kanan file 'installer.iss' -^> Compile
echo ========================================================
