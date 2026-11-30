"""Betriebsart je Station (Modul 09, M09-15, Michael 23.11.2026, 19:36).

``weigh`` (Standard): Wiegen mit der Waage. ``hand``: Handquittung – jede Zutat wird per Tipp quittiert,
Ist = Soll, ohne Waage. Gespeichert in ``setting`` (``station_mode_<nr>``), keine Migration.
"""

from __future__ import annotations

import sqlite3

from ..db import transaction
from ..errors import ValidationError
from .common import station_row

MODES = ("weigh", "hand")
MODE_TEXT = {"weigh": "Wiegen", "hand": "Handquittung"}


def _key(station: int) -> str:
    return f"station_mode_{int(station)}"


def station_mode(conn: sqlite3.Connection, station: int | None) -> str:
    """Betriebsart einer Station; unbekannt oder ungültig gespeichert = ``weigh``."""
    if station is None:
        return "weigh"
    row = conn.execute("SELECT value FROM setting WHERE key = ?", (_key(station),)).fetchone()
    return row["value"] if row is not None and row["value"] in MODES else "weigh"


def station_modes(conn: sqlite3.Connection) -> dict[int, str]:
    """Betriebsart aller Stationen der Tabelle ``station``."""
    return {r["id"]: station_mode(conn, r["id"]) for r in conn.execute("SELECT id FROM station ORDER BY id")}


def describe_modes(conn: sqlite3.Connection) -> dict:
    rows = conn.execute("SELECT id, name, active FROM station ORDER BY id").fetchall()
    return {"modes": [{"station": r["id"], "name": r["name"], "active": bool(r["active"]),
                       "mode": station_mode(conn, r["id"]), "text": MODE_TEXT[station_mode(conn, r["id"])]}
                      for r in rows]}


def set_station_mode(conn: sqlite3.Connection, station, mode) -> dict:
    """Stellt die Betriebsart um (Admin, mit PIN im Router). Die Station muss eingerichtet sein."""
    row = station_row(conn, station)
    if mode not in MODES:
        raise ValidationError("Betriebsart bitte „weigh“ (Wiegen) oder „hand“ (Handquittung).", field="mode",
                              code="mode_invalid")
    busy = conn.execute(
        "SELECT batch_no FROM batch WHERE owner_station_id = ? AND (status = 'running' "
        "OR (status = 'done' AND finish_ack_at IS NULL)) LIMIT 1", (row["id"],)).fetchone()
    if busy is not None and station_mode(conn, row["id"]) != mode:
        from ..errors import ConflictError
        raise ConflictError(f"An {row['name']} läuft noch Teig {busy['batch_no']} – erst abschließen oder pausieren.",
                            field="mode", code="station_busy")
    with transaction(conn):
        conn.execute(
            "INSERT INTO setting (key, value, updated_at) VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (_key(row["id"]), mode))
    return {"station": row["id"], "name": row["name"], "mode": mode, "text": MODE_TEXT[mode]}
