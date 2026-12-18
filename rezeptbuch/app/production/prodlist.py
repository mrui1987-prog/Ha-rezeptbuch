"""Produktionsliste (Modul 10, C2-b; docs/dashboard.md Abschnitt 15, K10-9 bis K10-20).

* ``open_before``: offene/pausierte Aufträge früherer Tage („Noch offen von früher“).
* ``set_order``: Reihenfolge eines Tages (``list_position``), gilt für beide Waagen.
* ``overview``: Rechenübersicht eines Auftrags je Teig (nur gelesen, Rechenweg aus Modul 06).
* ``set_overrides``: „Menge nur für diesen Auftrag“ – feste Sollmenge je Hauptzeile und Teig, nur solange ``open``
  (Michael 30.11.2026, 11:5x: die übrigen Zutaten bleiben, der Teig wird etwas größer; Hinweis in den Chargen).
* ``frequent`` / Favoriten: Rezepte, die an einer Waage oft gestartet werden.

Die Oberfläche rechnet nichts; alle Zahlen kommen von hier.
"""

from __future__ import annotations

import sqlite3

from ..calculation.service import _dough_result, _order_row, load_recipe
from ..db import transaction
from ..errors import ConflictError, NotFoundError, ValidationError
from .common import check_date, local_today, station_row
from .orders import _ORDER_SELECT, _batches_by_order, _order_dict, articles_by_order

FAVORITE_LIMIT = 12


def open_before(conn: sqlite3.Connection, day: str | None = None) -> dict:
    """Offene und in Arbeit befindliche Aufträge vor ``day`` (Vorgabe heute)."""
    day = check_date(day, "date") or local_today()
    rows = conn.execute(_ORDER_SELECT + "WHERE o.planned_date < ? AND o.status IN ('open', 'in_progress') "
                        "ORDER BY o.planned_date, o.list_position, o.id", (day,)).fetchall()
    batches = _batches_by_order(conn, [r["id"] for r in rows])
    arts = articles_by_order(conn, [r["id"] for r in rows])
    return {"before": day, "orders": [_order_dict(conn, r, batches.get(r["id"], {}), arts.get(r["id"]))
                                       for r in rows]}


def set_order(conn: sqlite3.Connection, payload) -> dict:
    """Setzt die Reihenfolge der angegebenen Aufträge eines Tages; nicht genannte folgen dahinter."""
    if not isinstance(payload, dict):
        raise ValidationError("Bitte Datum und Reihenfolge angeben.", code="invalid_request")
    day = check_date(payload.get("date"), "date")
    ids = payload.get("ids")
    if day is None or not isinstance(ids, list) or not ids or len(set(ids)) != len(ids) \
            or any(isinstance(i, bool) or not isinstance(i, int) for i in ids):
        raise ValidationError("Bitte Datum und eine Liste verschiedener Auftrags-IDs angeben.", code="invalid_request")
    with transaction(conn):
        existing = [r["id"] for r in conn.execute(
            "SELECT id FROM production_order WHERE planned_date = ? ORDER BY list_position, id", (day,))]
        unknown = [i for i in ids if i not in existing]
        if unknown:
            raise ValidationError("Ein Auftrag gehört nicht zu diesem Tag.", field="ids", code="order_not_on_day")
        final = list(ids) + [i for i in existing if i not in ids]
        for pos, order_id in enumerate(final, start=1):
            conn.execute("UPDATE production_order SET list_position = ? WHERE id = ?", (pos, order_id))
    return {"date": day, "ids": final}


def overview(conn: sqlite3.Connection, order_id: int) -> dict:
    """Alle Teige des Auftrags mit Zeilen, Sollmengen und Änderungen (nur gelesen)."""
    row, overrides = _order_row(conn, order_id)
    recipe = load_recipe(conn, row["recipe_id"], version_id=row["recipe_version_id"])
    doughs = []
    for index in range(1, row["dough_count"] + 1):
        result = _dough_result(conn, row, recipe, overrides, index if row["dough_count"] > 1 else None)
        items = [{"position": i["position"], "step_name": i["step_name"], "kind": i["kind"],
                  "name": (i["raw_material"] or {}).get("name") or (i["sub_recipe"] or {}).get("name"),
                  "base_g": i["base_g"], "target_g": i["target_g"], "overridden": i["overridden"],
                  "planned_g": i.get("planned_g"), "editable": i["kind"] != "hand",
                  "from_stock": bool(i.get("from_stock"))}
                 for i in result["items"]]
        doughs.append({"dough_index": index, "items": items, "sum_g": sum(i["target_g"] for i in items),
                       "planned_sum_g": sum(i["planned_g"] if i["planned_g"] is not None else i["target_g"]
                                            for i in items),
                       "summary": result.get("summary")})
    return {"order_id": order_id, "status": row["status"], "editable": row["status"] == "open",
            "overrides": {str(k): v for k, v in overrides.items()}, "doughs": doughs}


def set_overrides(conn: sqlite3.Connection, order_id: int, payload) -> dict:
    """Ersetzt die Mengenänderungen: ``{"overrides": {"<Position>": <g Soll im Teig>}}`` (leer = zurücksetzen).

    Die Menge gilt je Teig; Handzutaten ohne Menge lassen sich nicht ändern, mindestens 1 g."""
    row = conn.execute("SELECT status, dough_count FROM production_order WHERE id = ?", (order_id,)).fetchone()
    if row is None:
        raise NotFoundError("Auftrag nicht gefunden.", code="not_found")
    if row["status"] != "open" or conn.execute("SELECT 1 FROM batch WHERE order_id = ?", (order_id,)).fetchone():
        raise ConflictError("Mengen lassen sich nur ändern, solange kein Teig gestartet ist.", code="order_started")
    data = payload.get("overrides") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise ValidationError("Bitte „overrides“ als Zuordnung Position → Gramm angeben.", code="invalid_request")
    clean: dict[int, int] = {}
    for key, value in data.items():
        if isinstance(value, bool) or not str(key).isdigit() or int(key) < 1:
            raise ValidationError("Ungültige Position oder Menge.", field="overrides", code="override_invalid")
        text = str(value).strip()
        if not text.isdigit():
            raise ValidationError("Bitte die Menge als ganze Gramm angeben.", field="overrides", code="override_invalid")
        clean[int(key)] = int(text)
    order = conn.execute("SELECT * FROM production_order WHERE id = ?", (order_id,)).fetchone()
    recipe = load_recipe(conn, order["recipe_id"], version_id=order["recipe_version_id"])
    positions = {line.position for line in recipe.lines}
    bad = [p for p in clean if p not in positions]
    if bad:
        raise ValidationError(f"Position {bad[0]} gibt es im Rezept nicht.", field="overrides", code="override_invalid")
    with transaction(conn):
        conn.execute("DELETE FROM order_item_override WHERE order_id = ?", (order_id,))
        for pos, amount in clean.items():
            conn.execute("INSERT INTO order_item_override (order_id, item_position, amount_g) VALUES (?, ?, ?)",
                         (order_id, pos, amount))
        # Rechenprobe: schlägt sie fehl, wird alles zurückgenommen
        row2, ov = _order_row(conn, order_id)
        for index in range(1, row2["dough_count"] + 1):
            _dough_result(conn, row2, recipe, ov, index if row2["dough_count"] > 1 else None)
    return overview(conn, order_id)


# -- Häufig / Favoriten -------------------------------------------------------------

def _fav_key(station: int) -> str:
    return f"station_favorites_{station}"


def get_favorites(conn: sqlite3.Connection, station: int) -> list[int]:
    station_row(conn, station)
    r = conn.execute("SELECT value FROM setting WHERE key = ?", (_fav_key(station),)).fetchone()
    out: list[int] = []
    for part in (r["value"].split(",") if r and r["value"] else []):
        if part.strip().isdigit():
            out.append(int(part))
    return out


def set_favorites(conn: sqlite3.Connection, station: int, payload) -> list[int]:
    station_row(conn, station)
    ids = payload.get("recipe_ids") if isinstance(payload, dict) else None
    if not isinstance(ids, list) or len(set(ids)) != len(ids) or len(ids) > FAVORITE_LIMIT \
            or any(isinstance(i, bool) or not isinstance(i, int) for i in ids):
        raise ValidationError(f"Bitte bis zu {FAVORITE_LIMIT} verschiedene Rezept-IDs angeben.",
                              field="recipe_ids", code="invalid_request")
    for i in ids:
        if conn.execute("SELECT 1 FROM recipe WHERE id = ? AND archived = 0", (i,)).fetchone() is None:
            raise ValidationError("Ein Rezept gibt es nicht oder es ist archiviert.", field="recipe_ids",
                                  code="recipe_invalid")
    with transaction(conn):
        conn.execute(
            "INSERT INTO setting (key, value, updated_at) VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (_fav_key(station), ",".join(str(i) for i in ids)))
    return ids


def frequent(conn: sqlite3.Connection, station: int, days: int = 180, limit: int | None = FAVORITE_LIMIT) -> dict:
    """Favoriten zuerst, danach die am häufigsten an dieser Waage gestarteten Hauptrezepte der letzten ``days`` Tage.

    Jede Zeile trägt ``starts`` (Anzahl Starts an dieser Waage im Zeitraum). ``limit`` ``None`` oder 0 = alle:
    so liefert der Server der Vorwahl die ganze Reihenfolge (M10-24, 0.10.83); Rezepte ohne Start fehlen hier
    und stehen in der Vorwahl dahinter, nach Nummer.
    """
    station_row(conn, station)
    days = max(1, min(int(days), 730))
    favorites = get_favorites(conn, station)
    rows = conn.execute(
        "SELECT o.recipe_id AS rid, COUNT(*) AS n FROM batch b JOIN production_order o ON o.id = b.order_id "
        "WHERE b.owner_station_id = ? AND o.parent_order_id IS NULL AND b.started_at IS NOT NULL "
        "AND b.started_at >= strftime('%Y-%m-%dT%H:%M:%SZ', 'now', ?) GROUP BY o.recipe_id "
        "ORDER BY n DESC, o.recipe_id", (station, f"-{days} days")).fetchall()
    starts = {r["rid"]: r["n"] for r in rows}
    order = [(rid, True) for rid in favorites] + [(r["rid"], False) for r in rows if r["rid"] not in favorites]
    out = []
    for rid, fav in order:
        r = conn.execute(
            "SELECT r.id, r.number, cv.name FROM recipe r JOIN recipe_version cv ON cv.id = r.current_version_id "
            "WHERE r.id = ? AND r.archived = 0", (rid,)).fetchone()
        if r is None:
            continue
        out.append({"id": r["id"], "number": r["number"], "name": r["name"], "favorite": fav,
                    "starts": starts.get(rid, 0)})
        if limit and len(out) >= limit:
            break
    return {"station": station, "recipes": out}
