"""Schnittstelle des Wiegeablaufs (Modul 09, docs/ablauf.md Abschnitt 11).

Ohne PIN (Stationsbedienung, K09-6), außer dem Ändern der Einstellungen. Jede ändernde Anfrage
nennt die Station. Nach jeder Änderung geht eine Nachricht über den Live-Kanal ``/api/v1/live``
(Typen ``batch`` und ``orders``; ``weigh`` sendet der Runner laufend).
"""

from __future__ import annotations

import logging
import sqlite3

from fastapi import APIRouter, Body, Depends, Request, Response

from ..auth.dependencies import require_admin
from ..deps import get_db
from . import batches, modes, orders, prodlist
from .runner import ProductionRunner
from .settings import describe_settings, save_settings
from ..water import router as water_router
from ..water import service as water_service

router = APIRouter(prefix="/api/v1", tags=["Wiegeablauf"])


def get_runner(request: Request) -> ProductionRunner:
    runner = getattr(request.app.state, "production", None)
    if runner is None:
        scales = getattr(request.app.state, "scales", None)
        runner = ProductionRunner(scales.hub if scales is not None else None)
        request.app.state.production = runner
    return runner


def _batch_event(runner: ProductionRunner, data: dict, event: str) -> dict:
    runner.broadcast({"type": "batch", "batch_id": data["id"], "status": data["status"],
                      "owner_station": data["owner_station"], "current_position": data["current_position"],
                      "event": event})
    if event in ("started", "finished_dough", "cancelled", "finished"):
        runner.broadcast({"type": "orders"})
    return data


# -- Aufträge -----------------------------------------------------------------------

@router.get("/orders")
def list_orders(date: str | None = None, weighed: bool = False, db: sqlite3.Connection = Depends(get_db)):
    return orders.list_orders(db, date, weighed)


@router.post("/orders", status_code=201)
def create_order(request: Request, payload: dict = Body(...), db: sqlite3.Connection = Depends(get_db)):
    data = orders.create_order(db, payload)
    get_runner(request).broadcast({"type": "orders"})
    return data


@router.get("/orders/open-before")
def orders_open_before(date: str | None = None, db: sqlite3.Connection = Depends(get_db)):
    """Noch offene Aufträge früherer Tage (Produktionsliste, K10-11)."""
    return prodlist.open_before(db, date)


@router.put("/orders/order")
def orders_set_order(request: Request, payload: dict = Body(...), db: sqlite3.Connection = Depends(get_db)):
    """Reihenfolge eines Tages setzen (K10-12), gilt für beide Waagen."""
    data = prodlist.set_order(db, payload)
    get_runner(request).broadcast({"type": "orders"})
    return data


@router.get("/orders/{order_id}/overview")
def order_overview(order_id: int, db: sqlite3.Connection = Depends(get_db)):
    return prodlist.overview(db, order_id)


@router.put("/orders/{order_id}/overrides")
def order_overrides(order_id: int, request: Request, payload: dict = Body(...),
                    db: sqlite3.Connection = Depends(get_db)):
    """„Menge nur für diesen Auftrag“ (K10-14), nur solange der Auftrag offen ist."""
    data = prodlist.set_overrides(db, order_id, payload)
    get_runner(request).broadcast({"type": "orders"})
    return data


@router.get("/stations/{station}/frequent-recipes")
def recipes_frequent(station: int, days: int = 180, limit: int = prodlist.FAVORITE_LIMIT,
                     db: sqlite3.Connection = Depends(get_db)):
    """Favoriten der Waage, dann die oft gestarteten Rezepte (K10-18); ``limit=0`` = alle (Vorwahl-Reihenfolge, M10-24)."""
    return prodlist.frequent(db, station, days, max(0, limit))


@router.get("/admin/stations/{station}/favorites", dependencies=[Depends(require_admin)])
def read_favorites(station: int, db: sqlite3.Connection = Depends(get_db)):
    return {"station": station, "recipe_ids": prodlist.get_favorites(db, station)}


@router.put("/admin/stations/{station}/favorites", dependencies=[Depends(require_admin)])
def write_favorites(station: int, payload: dict = Body(...), db: sqlite3.Connection = Depends(get_db)):
    return {"station": station, "recipe_ids": prodlist.set_favorites(db, station, payload)}


@router.get("/orders/{order_id}")
def get_order(order_id: int, db: sqlite3.Connection = Depends(get_db)):
    return orders.get_order(db, order_id)


@router.delete("/orders/{order_id}", status_code=204)
def delete_order(order_id: int, request: Request, payload: dict | None = Body(default=None),
                 db: sqlite3.Connection = Depends(get_db)):
    orders.delete_order(db, order_id, payload or {})
    get_runner(request).broadcast({"type": "orders"})
    return Response(status_code=204)


@router.get("/orders/{order_id}/stock")
def order_stock(order_id: int, dough_index: int | None = None, db: sqlite3.Connection = Depends(get_db)):
    """Bestandsstatus je Rohstoff für die Rezeptübersicht (VC03-b, B6)."""
    return batches.order_stock(db, order_id, dough_index)


def _runner_for(db: sqlite3.Connection, runner: ProductionRunner, payload) -> ProductionRunner | None:
    """An einer Station in der Betriebsart „Handquittung“ (M09-15) läuft der Ablauf ohne Waage (Runner ``None``);
    gesendet wird trotzdem über den echten Runner."""
    station = payload.get("station") if isinstance(payload, dict) else None
    try:
        return None if modes.station_mode(db, int(station)) == "hand" else runner
    except (TypeError, ValueError):
        return runner


@router.post("/orders/{order_id}/start", status_code=201)
def start(order_id: int, request: Request, payload: dict = Body(...), db: sqlite3.Connection = Depends(get_db)):
    runner = get_runner(request)
    data = batches.start_dough(db, order_id, payload, _runner_for(db, runner, payload))
    # W-B: Wassertemperatur rechnen, Eiszeile, Wasserauftrag – ein Fehler hier stoppt den Teig nie
    link = water_router.get_water(request)
    try:
        name = db.execute("SELECT name FROM station WHERE id = ?", (data["owner_station"],)).fetchone()
        setup = water_service.setup_batch(db, data["id"], link.client, station_name=name["name"] if name else None)
    except Exception:  # noqa: BLE001 – ohne Wasser-Anbindung wird gewogen wie bisher
        logging.getLogger("rezeptbuch.water").exception("Wasser beim Teigstart nicht eingerichtet")
        if db.in_transaction:
            db.execute("ROLLBACK")
        setup = None
    if setup is not None:
        data = batches.get_batch(db, data["id"], _runner_for(db, runner, payload))
    return _batch_event(runner, water_router.attach(db, link, data), "started")


@router.post("/calculation/stock")
def calculation_stock(payload: dict = Body(...), db: sqlite3.Connection = Depends(get_db)):
    """Bestandsstatus vor dem Anlegen (K10-15): Eingabe wie ``POST /calculation``, ohne PIN, ändert nichts."""
    return batches.preview_stock(db, payload)


# -- Betriebsart je Station (M09-15) -----------------------------------------------------------

@router.get("/station-modes")
def read_station_modes(db: sqlite3.Connection = Depends(get_db)):
    return modes.describe_modes(db)


@router.put("/admin/station-modes/{station}", dependencies=[Depends(require_admin)])
def write_station_mode(station: int, request: Request, payload: dict = Body(...),
                       db: sqlite3.Connection = Depends(get_db)):
    data = modes.set_station_mode(db, station, payload.get("mode"))
    get_runner(request).broadcast({"type": "orders"})
    return data


# -- Chargen ----------------------------------------------------------------------------

@router.get("/batches")
def list_batches(station: int | None = None, db: sqlite3.Connection = Depends(get_db)):
    return {"batches": batches.list_batches(db, station)}


@router.get("/batches/{batch_id}")
def get_batch(batch_id: int, request: Request, db: sqlite3.Connection = Depends(get_db)):
    return water_router.attach(db, water_router.get_water(request),
                               batches.get_batch(db, batch_id, get_runner(request)))


def _action(name: str, func, event: str, **kw):
    def endpoint(batch_id: int, request: Request, payload: dict = Body(...), db: sqlite3.Connection = Depends(get_db)):
        runner = get_runner(request)
        data = func(db, batch_id, payload, _runner_for(db, runner, payload), **kw)
        if event == "acked" and data["status"] == "done":
            return _batch_event(runner, data, "finished_dough")
        return _batch_event(runner, data, event)
    endpoint.__name__ = name
    router.add_api_route(f"/batches/{{batch_id}}/{name}", endpoint, methods=["POST"])


_action("select", batches.select_item, "selected")
_action("units", batches.ack_units, "acked")
_action("ack", batches.ack_weighed, "acked")
_action("hand", batches.ack_hand, "acked")
_action("quit", batches.quit_item, "acked")
_action("skip", batches.skip_item, "acked")
_action("sub-check", batches.check_sub, "acked")
_action("tare", batches.tare, "tared")
_action("pause", batches.pause, "paused")
_action("hand-scale", batches.pause, "paused", reason="hand_scale")
_action("resume", batches.resume, "resumed")
_action("finish", batches.finish, "finished")
_action("container", batches.container, "container")


@router.post("/batches/{batch_id}/cancel")
def cancel(batch_id: int, request: Request, payload: dict = Body(...), db: sqlite3.Connection = Depends(get_db)):
    """Teigabbruch; mit Wasser (W-B): laufendes Wasser erst STOPP, danach wird der Auftrag verworfen."""
    runner = get_runner(request)
    water_service.check_cancel(db, batch_id)
    data = batches.cancel(db, batch_id, payload, _runner_for(db, runner, payload))
    link = water_router.get_water(request)
    water_service.discard(db, batch_id, link.client)
    link.forget(batch_id)
    return _batch_event(runner, data, "cancelled")


# -- Station: Waage im Ablauf und Handbetrieb (Abschnitt 9) ------------------------------------

@router.get("/stations/{station}/weigh")
def station_weigh(station: int, request: Request):
    """Stand der Waage im Ablauf: Anzeige, Bezug, Ist, Gesamtlast, Tara läuft, Behälter-Schritt."""
    return get_runner(request).reading(station).to_dict()


@router.post("/stations/{station}/hand/tare")
def hand_tare(station: int, request: Request, db: sqlite3.Connection = Depends(get_db)):
    return batches.hand_tare(db, station, get_runner(request))


@router.post("/stations/{station}/zero-empty")
def zero_empty(station: int, request: Request, db: sqlite3.Connection = Depends(get_db)):
    """Taste „Nullen“ bei Strichen (Behälter abgenommen) – ersetzt den Griff an die Waage (Michael 28.11.2026)."""
    from .common import station_row
    st = station_row(db, station)["id"]
    runner = get_runner(request)
    result = runner.zero_empty(st)
    return {"status": result, **runner.reading(st).to_dict()}


@router.post("/stations/{station}/hand/zero")
def hand_zero(station: int, request: Request, db: sqlite3.Connection = Depends(get_db)):
    return batches.hand_zero(db, station, get_runner(request))


# -- Einstellungen ---------------------------------------------------------------------------

@router.get("/production-settings")
@router.get("/admin/production-settings")
def read_settings(db: sqlite3.Connection = Depends(get_db)):
    return {"settings": describe_settings(db)}


@router.put("/admin/production-settings", dependencies=[Depends(require_admin)])
def write_settings(payload: dict = Body(...), db: sqlite3.Connection = Depends(get_db)):
    save_settings(db, payload)
    return {"settings": describe_settings(db)}
