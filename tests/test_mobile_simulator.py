from __future__ import annotations

import asyncio
import json
import pytest

from app.main import app
from app.services.event_stream import event_broadcaster


def _asgi_request(
    target_app,
    method: str,
    path: str,
    json_data: dict | None = None,
    client_ip: str = "192.168.1.50",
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

    headers = [(b"host", b"192.168.1.10:8000")]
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
        "server": ("192.168.1.10", 8000),
    }

    asyncio.run(target_app(scope, receive, send))
    status = status_box[0] if status_box else 500
    text = bytes(resp_body).decode("utf-8", errors="replace")
    return status, text


def test_mobile_simulator_page_renders():
    """Halaman /sim harus dapat diakses dari IP jaringan dan merender UI simulator mobile."""
    status, html = _asgi_request(app, "GET", "/sim", client_ip="192.168.1.105")
    assert status == 200
    assert "Simulator RFID" in html
    assert 'id="card-grid"' in html
    assert 'id="btn-add-card"' in html
    assert 'id="card-dialog"' in html
    assert "Acak UID" in html


def test_old_simulator_page_returns_404():
    """Halaman /admin/simulator lama harus mengembalikan status 404 Not Found."""
    status, _ = _asgi_request(app, "GET", "/admin/simulator", client_ip="127.0.0.1")
    assert status == 404


def test_api_sim_tap_success():
    """Endpoint /api/sim/tap harus memproses UID dari HP dan mengembalikan hasil absensi."""
    status, body = _asgi_request(app, "POST", "/api/sim/tap", json_data={"uid": "CARD-99"}, client_ip="192.168.1.105")
    assert status == 200
    data = json.loads(body)
    assert "hasil" in data
    assert "pesan" in data


def test_api_sim_tap_empty_uid():
    """Endpoint /api/sim/tap harus menolak jika UID kosong."""
    status, _ = _asgi_request(app, "POST", "/api/sim/tap", json_data={"uid": "   "}, client_ip="192.168.1.105")
    assert status == 400


def test_event_broadcaster():
    """EventBroadcaster harus dapat menerima subscribe dan menyiarkan broadcast."""
    async def run_test():
        generator = event_broadcaster.subscribe()

        # Pesan pertama adalah sinyal koneksi
        first_msg = await anext(generator)
        assert "connected" in first_msg

        # Siarkan pesan uji
        test_data = {"hasil": "berhasil", "nama": "Santri Uji", "uid": "CARD-01"}
        event_broadcaster.broadcast("tap_result", test_data)

        second_msg = await anext(generator)
        assert "tap_result" in second_msg
        assert "Santri Uji" in second_msg

        # Tutup generator
        await generator.aclose()

    asyncio.run(run_test())
