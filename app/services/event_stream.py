from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, AsyncGenerator

logger = logging.getLogger("absensi_tpa")


class EventBroadcaster:
    """Broadcaster event real-time berbasis Server-Sent Events (SSE)."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[str | None]] = set()

    async def subscribe(self) -> AsyncGenerator[str, None]:
        queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=100)
        self._subscribers.add(queue)
        try:
            # Kirim sinyal koneksi awal agar client tahu koneksi berhasil
            yield f"data: {json.dumps({'type': 'connected'})}\n\n"
            while True:
                message = await queue.get()
                if message is None:
                    break
                yield message
        except (asyncio.CancelledError, GeneratorExit):
            pass
        finally:
            self._subscribers.discard(queue)

    def broadcast(self, event_type: str, data: dict[str, Any]) -> None:
        payload = json.dumps({"type": event_type, "data": data}, ensure_ascii=False)
        message = f"data: {payload}\n\n"
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                logger.warning("Antrean event stream penuh, pesan dilewati.")

    def close_all(self) -> None:
        """Tutup seluruh antrean subscriber agar koneksi streaming segera selesai saat shutdown/reload."""
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(None)
            except Exception:
                pass
        self._subscribers.clear()


event_broadcaster = EventBroadcaster()
