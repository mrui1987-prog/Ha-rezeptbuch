"""Schnittstelle der Wasser-Anbindung (W-B Teil 2): Einstellungen, Wasser-Knopf, Teigendtemperatur, Tabelle.

Station ohne PIN (wie der Wiegeablauf), Einstellungen ändern und Tabelle mit PIN.
"""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Body, Depends, Request

from ..auth.dependencies import require_admin
from ..deps import get_db
from . import service
from . import settings as water_settings
from .link import WaterLink

router = APIRouter(prefix="/api/v1", tags=["Wasser"])


def get_water(request: Request) -> WaterLink:
    link = getattr(request.app.state, "water", None)
    if link is None:
        runner = getattr(request.app.state, "production", None)
        link = WaterLink(broadcast=runner.broadcast if runner is not None else None)
        request.app.state.water = link
    return link


def attach(db: sqlite3.Connection, link: WaterLink, data: dict) -> dict:
    """Wasser-Stand an eine Charge hängen (für die Station)."""
    data["water"] = service.batch_view(db, data["id"], link.live(data["id"]))
    return data


@router.get("/water-settings")
def read_settings(db: sqlite3.Connection = Depends(get_db)):
    return water_settings.describe(db)


@router.put("/admin/water-settings", dependencies=[Depends(require_admin)])
def write_settings(payload: dict = Body(...), db: sqlite3.Connection = Depends(get_db)):
    return water_settings.save(db, payload)


@router.get("/admin/dough-temperatures", dependencies=[Depends(require_admin)])
def dough_temperatures(recipe_id: int | None = None, db: sqlite3.Connection = Depends(get_db)):
    return {"rows": service.table(db, recipe_id)}


@router.get("/batches/{batch_id}/water")
def batch_water(batch_id: int, request: Request, db: sqlite3.Connection = Depends(get_db)):
    return service.batch_view(db, batch_id, get_water(request).live(batch_id)) or {"order": None, "temp": None}


@router.post("/batches/{batch_id}/water")
def water_action(batch_id: int, request: Request, payload: dict = Body(...), db: sqlite3.Connection = Depends(get_db)):
    link = get_water(request)
    result = service.step(db, batch_id, payload, link.client)
    event = result.get("event")
    if event:
        link.forget(batch_id)
    elif "zustand" in result:
        link.remember(batch_id, result)          # Knopf gleich auf den neuen Stand
    link.broadcast({"type": "batch", "batch_id": batch_id, "event": event or "water"})
    return service.batch_view(db, batch_id, link.live(batch_id))


@router.post("/batches/{batch_id}/water-choice")
def water_choice(batch_id: int, request: Request, payload: dict = Body(...), db: sqlite3.Connection = Depends(get_db)):
    """Wasser-Fenster beim Teigstart: Hand (Rezept merkt es) oder Automatik mit Soll-Teigtemperatur."""
    link = get_water(request)
    name = db.execute("SELECT s.name FROM batch b JOIN station s ON s.id = b.owner_station_id WHERE b.id = ?",
                      (batch_id,)).fetchone()
    service.choose(db, batch_id, payload, link.client, station_name=name["name"] if name else None)
    link.broadcast({"type": "batch", "batch_id": batch_id, "event": "water"})
    return service.batch_view(db, batch_id, link.live(batch_id)) or {"order": None, "temp": None, "choice": None}


@router.get("/dough-temperatures")
def recent_dough_temperatures(station: int | None = None, db: sqlite3.Connection = Depends(get_db)):
    """Teige von heute und gestern mit Wasserrechnung – für die Chargenübersicht (M10-26)."""
    return {"rows": service.recent(db, station)}


@router.post("/batches/{batch_id}/dough-temp")
def dough_temp(batch_id: int, request: Request, payload: dict = Body(...), db: sqlite3.Connection = Depends(get_db)):
    data = service.record_end_temp(db, batch_id, payload)
    get_water(request).broadcast({"type": "batch", "batch_id": batch_id, "event": "dough_temp"})
    return data
