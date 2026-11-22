"""Absensi TPA - Desktop Application Entry Point

Menjalankan server internal FastAPI di background thread dan membuka
dua jendela aplikasi desktop asli (Edge Chromium WebView2):
1. Jendela Admin (/admin)
2. Jendela Scanner TV (/scan)
"""

from __future__ import annotations

import multiprocessing
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

# Multiprocessing freeze support untuk executable PyInstaller di Windows
multiprocessing.freeze_support()

import uvicorn
import webview

from app.main import app
from app.runtime import RESOURCE_DIR, configure_logging

logger = configure_logging()


def is_server_ready(port: int) -> bool:
    url = f"http://127.0.0.1:{port}/api/ping"
    try:
        with urllib.request.urlopen(url, timeout=1) as response:
            return response.status == 200
    except Exception:
        return False


def find_available_port(start_port: int = 8000, max_attempts: int = 10) -> int:
    env_port = os.environ.get("ABSENSI_PORT")
    if env_port:
        try:
            return int(env_port)
        except ValueError:
            pass

    # Jika Absensi TPA sudah berjalan di port 8000, gunakan port tersebut
    if is_server_ready(start_port):
        return start_port

    for port in range(start_port, start_port + max_attempts):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("0.0.0.0", port))
                return port
            except OSError:
                continue
    return start_port


def run_desktop() -> None:
    port = find_available_port(8000)
    server = None
    server_thread = None

    if not is_server_ready(port):
        logger.info("Memulai server internal Absensi TPA pada port %s...", port)
        config = uvicorn.Config(
            app=app,
            host="0.0.0.0",
            port=port,
            log_level="warning",
            access_log=False,
        )
        server = uvicorn.Server(config)
        server_thread = threading.Thread(target=server.run, daemon=True)
        server_thread.start()

        # Tunggu hingga server siap merespons ping
        max_wait = 15
        started = False
        start_time = time.time()
        while time.time() - start_time < max_wait:
            if is_server_ready(port):
                started = True
                break
            time.sleep(0.3)

        if not started:
            logger.error("Gagal memulai server internal dalam batas waktu.")
            sys.exit(1)
        logger.info("Server internal siap pada http://127.0.0.1:%s", port)
    else:
        logger.info("Server Absensi TPA sudah aktif pada port %s", port)

    # Ikon aplikasi
    icon_path = RESOURCE_DIR / "app.ico"
    if not icon_path.exists():
        icon_path = Path(__file__).resolve().parent / "app.ico"
    icon_str = str(icon_path) if icon_path.exists() else None

    # Deteksi jumlah layar
    screens = webview.screens
    admin_url = f"http://127.0.0.1:{port}/admin"
    scan_url = f"http://127.0.0.1:{port}/scan"

    scan_window = None
    admin_window = None

    if len(screens) > 1:
        # Multi-monitor: Monitor 1 untuk Admin, Monitor 2 (TV/Proyektor) Fullscreen untuk Scan
        admin_window = webview.create_window(
            title="Absensi TPA - Panel Admin",
            url=admin_url,
            width=1280,
            height=800,
            screen=screens[0],
            text_select=True,
            zoomable=True,
            confirm_close=False,
        )
        scan_window = webview.create_window(
            title="Scanner Absensi TPA (Layar TV)",
            url=scan_url,
            screen=screens[1],
            fullscreen=True,
            text_select=False,
            zoomable=True,
        )
    else:
        # Single monitor: Buka Admin dan Scanner berdampingan / offset
        admin_window = webview.create_window(
            title="Absensi TPA - Panel Admin",
            url=admin_url,
            width=1150,
            height=750,
            x=50,
            y=30,
            text_select=True,
            zoomable=True,
            confirm_close=False,
        )
        scan_window = webview.create_window(
            title="Scanner Absensi TPA (Layar TV)",
            url=scan_url,
            width=960,
            height=660,
            x=180,
            y=90,
            text_select=False,
            zoomable=True,
        )

    # Saat jendela Admin ditutup, tutup juga jendela scanner dan akhiri aplikasi
    def on_admin_closed():
        if scan_window:
            try:
                scan_window.destroy()
            except Exception:
                pass

    admin_window.events.closed += on_admin_closed

    # Jalankan loop pywebview
    try:
        webview.start(
            gui="edgechromium",
            icon=icon_str,
            private_mode=False,
            debug=False,
        )
    finally:
        if server is not None:
            logger.info("Menghentikan server internal...")
            server.should_exit = True
            if server_thread and server_thread.is_alive():
                server_thread.join(timeout=3)
        logger.info("Aplikasi desktop ditutup.")


if __name__ == "__main__":
    run_desktop()
