"""Abfrage der Wasseraufträge im Hintergrund (Konzept 5: jede Sekunde, solange Aufträge offen sind).

Hält den zuletzt gemeldeten Stand je Teig im Speicher (Platz, Strang, ≈ Liter, Handlauf) für den Wasser-Knopf
und sendet Änderungen über den Live-Kanal (Typ ``water``). Abgeschlossene Zustände übernimmt ``service``.
Antwortet das Add-on länger als ``OFFLINE_HAND_S`` nicht und lief das Wasser noch nicht, wird von Hand gewogen.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Callable

from . import service
from .client import WaterClient, WaterRefused, WaterUnavailable

log = logging.getLogger("rezeptbuch.water")

POLL_S = 1.0
OFFLINE_HAND_S = 15.0


def _litres(view: dict) -> float | None:
    p = view.get("progress") or {}
    total = p.get("total") or {}
    est = total.get("est")
    return round(float(est), 1) if isinstance(est, (int, float)) else None


class WaterLink:
    def __init__(self, client=None, broadcast: Callable[[dict], None] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.client = client or WaterClient()
        self.broadcast = broadcast or (lambda event: None)
        self.clock = clock
        self._live: dict[int, dict] = {}
        self._fail_since: dict[int, float] = {}
        self._lock = threading.Lock()
        self._task: asyncio.Task | None = None

    def live(self, batch_id: int) -> dict | None:
        with self._lock:
            data = self._live.get(batch_id)
            return dict(data) if data else None

    def _set_live(self, batch_id: int, data: dict) -> None:
        with self._lock:
            if self._live.get(batch_id) == data:
                return
            self._live[batch_id] = data
        self.broadcast({"type": "water", "batch_id": batch_id, **data})

    def _batch_event(self, conn, batch_id: int, event: str) -> None:
        row = conn.execute("SELECT status, owner_station_id, current_position FROM batch WHERE id = ?",
                           (batch_id,)).fetchone()
        self.broadcast({"type": "batch", "batch_id": batch_id, "status": row["status"],
                        "owner_station": row["owner_station_id"], "current_position": row["current_position"],
                        "event": event})
        if row["status"] == "done":
            self.broadcast({"type": "orders"})

    def remember(self, batch_id: int, view: dict) -> None:
        """Stand aus einer Antwort des Add-ons (Abfrage oder Tastendruck) für den Wasser-Knopf merken."""
        self._set_live(batch_id, {"zustand": view.get("zustand"), "platz": view.get("platz"),
                                  "strang": view.get("strang"), "blockiert": bool(view.get("blockiert")),
                                  "progress_l": _litres(view), "offline": False})

    def forget(self, batch_id: int) -> None:
        with self._lock:
            self._live.pop(batch_id, None)
        self._fail_since.pop(batch_id, None)

    def poll_once(self, conn) -> int:
        """Ein Durchlauf über alle offenen Aufträge; gibt die Zahl der offenen Aufträge zurück."""
        rows = service.open_orders(conn)
        open_ids = {r["batch_id"] for r in rows}
        with self._lock:
            for gone in [b for b in self._live if b not in open_ids]:
                self._live.pop(gone, None)
        for w in rows:
            bid = w["batch_id"]
            try:
                view = self.client.get(w["order_key"])
            except WaterRefused as exc:
                if exc.status == 404:
                    if service.to_hand(conn, bid, "Wasser-Add-on kennt den Auftrag nicht – Wasser von Hand wiegen."):
                        self.forget(bid)
                        self._batch_event(conn, bid, "water_hand")
                continue
            except WaterUnavailable:
                now = self.clock()
                since = self._fail_since.setdefault(bid, now)
                if now - since >= OFFLINE_HAND_S and w["remote_state"] in (None, "wartet", "bereit"):
                    if service.to_hand(conn, bid, "Wasser-Add-on antwortet nicht – Wasser von Hand wiegen."):
                        log.warning("Wasserauftrag %s: keine Antwort, Wasser von Hand", w["order_key"])
                        self.forget(bid)
                        self._batch_event(conn, bid, "water_hand")
                    continue
                live = dict(self.live(bid) or {"zustand": w["remote_state"]})
                live["offline"] = True
                self._set_live(bid, live)
                continue
            self._fail_since.pop(bid, None)
            self.remember(bid, view)
            event = service.apply_remote(conn, bid, view)
            if event:
                self.forget(bid)
                self._batch_event(conn, bid, event)
        return len(rows)

    # ------------------------------------------------------------------ Hintergrund

    async def start(self, db_path) -> None:
        if db_path is None or self._task is not None:
            return
        self._task = asyncio.create_task(self._loop(db_path), name="wasser")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except BaseException:  # noqa: BLE001 – abgebrochen
                pass
            self._task = None

    async def _loop(self, db_path) -> None:
        from ..db import connect
        conn = connect(db_path)
        try:
            while True:
                try:
                    await asyncio.to_thread(self.poll_once, conn)
                except Exception:  # noqa: BLE001 – die Abfrage läuft weiter
                    log.exception("Fehler bei der Abfrage des Wasser-Add-ons")
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                await asyncio.sleep(POLL_S)
        finally:
            conn.close()
