"""Tagesansatz für Rezepte „aus Vorrat“ (docs/aus-vorrat.md Teil 3, Entscheidungen Michael 30.11.2026).

Ein Rezept mit Haken „aus Vorrat“ (Sauerteig, Füllung …) wird einmal als **Ansatz** gewogen und dann in
den Hauptteigen nur noch entnommen. Hier wird je Produktionstag (``consumer_date``) der Bedarf gezählt:

* alle Aufträge des Tages in der Produktionsliste (Planer und Vorwahl, AV-8), auch geschachtelt (L11),
* plus Stücklistenzeilen desselben Rezepts im Plan des Tages (L1: ein Ansatz je Rezept und Tag).

Der Ansatz wird am Produktionstag gewogen, mit zusätzlichem Haken „darf vorproduziert werden“ am letzten
Produktionstag davor (AV-4, L4); der Tag ist änderbar (L5). Wahl wie im Planer: Genau, Aufrunden,
Abrunden, Streichen, Von Hand (AV-6); beim Abrunden/Streichen/Von Hand wird der **eingeplante Rest**
gespeichert (L2). Ist ein Ansatz noch nicht gestartet, lässt er sich anpassen; gestartet gibt es nur
einen Hinweis und auf Wunsch einen Zusatzansatz (L3, AV-5). Nichts ändert sich von selbst.

Kein Halbfabrikatlager: Bestand bucht nur der Ansatz (beim Wiegen seiner Rohstoffe).
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from ..calculation.loader import active_limit, load_recipe
from ..db import transaction
from ..errors import ConflictError, NotFoundError, ValidationError
from ..production.common import check_date

LOOKBACK_DAYS = 14          # „letzter Produktionstag davor“ wird höchstens so weit zurück gesucht


def _day(value, field: str = "date") -> str:
    day = check_date(value, field)
    if day is None:
        raise ValidationError("Bitte ein Datum angeben.", field=field, code="date_missing")
    return day


def _shift(day: str, days: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def stock_recipe_ids(conn: sqlite3.Connection) -> set[int]:
    return {r[0] for r in conn.execute("SELECT id FROM recipe WHERE from_stock = 1")}


def previous_production_day(conn: sqlite3.Connection, day: str) -> str:
    """Letzter Tag vor ``day`` mit Produktion (Aufträge oder Plan), sonst der Kalendertag davor (L4)."""
    lo = _shift(day, -LOOKBACK_DAYS)
    a = conn.execute("SELECT MAX(planned_date) FROM production_order WHERE planned_date < ? AND planned_date >= ? "
                     "AND status <> 'cancelled' AND parent_order_id IS NULL", (day, lo)).fetchone()[0]
    b = conn.execute("SELECT MAX(p.plan_date) FROM sales_plan p WHERE p.plan_date < ? AND p.plan_date >= ? "
                     "AND EXISTS (SELECT 1 FROM sales_plan_line l WHERE l.plan_id = p.id)", (day, lo)).fetchone()[0]
    found = max([d for d in (a, b) if d], default=None)
    return found or _shift(day, -1)


def _has_stock(recipe) -> bool:
    return any(line.sub is not None and (line.sub.from_stock or _has_stock(line.sub)) for line in recipe.lines)


def _walk(items: list[dict], add, descend: bool) -> None:
    for item in items:
        if item.get("from_stock"):
            add(item["sub_recipe"]["id"], item["target_g"])
        elif item.get("sub") and descend:
            _walk(item["sub"]["items"], add, True)


def consumer_demand(conn: sqlite3.Connection, day: str) -> dict[int, dict]:
    """Bedarf je Rezept „aus Vorrat“ am Produktionstag ``day``: Aufträge + Stücklistenzeilen im Plan (L1)."""
    from ..calculation.service import _dough_result, _order_row
    stock_ids = stock_recipe_ids(conn)
    if not stock_ids:
        return {}
    out: dict[int, dict] = {}

    def entry(rid: int) -> dict:
        return out.setdefault(rid, {"grams": 0, "sources": []})

    orders = conn.execute(
        "SELECT o.id, o.recipe_id, o.dough_count, r.number, COALESCE(fv.name, cv.name) AS name, "
        "       EXISTS (SELECT 1 FROM production_order c WHERE c.parent_order_id = o.id) AS has_children "
        "FROM production_order o JOIN recipe r ON r.id = o.recipe_id "
        "LEFT JOIN recipe_version cv ON cv.id = r.current_version_id "
        "LEFT JOIN recipe_version fv ON fv.id = o.recipe_version_id "
        "WHERE o.planned_date = ? AND o.status <> 'cancelled' ORDER BY o.list_position, o.id", (day,)).fetchall()
    for o in orders:
        row, overrides = _order_row(conn, o["id"])
        recipe = load_recipe(conn, row["recipe_id"], version_id=row["recipe_version_id"])
        if not _has_stock(recipe):
            continue
        got: dict[int, int] = {}

        def add(rid: int, grams: int) -> None:
            got[rid] = got.get(rid, 0) + grams

        count = row["dough_count"]
        for index in range(1, count + 1):
            result = _dough_result(conn, row, recipe, overrides, index if count > 1 else None)
            # angelegte Unteraufträge zählen selbst (sie stehen am selben Tag in der Liste)
            _walk(result["items"], add, not o["has_children"])
        for rid, grams in got.items():
            e = entry(rid)
            e["grams"] += grams
            e["sources"].append({"kind": "order", "order_id": o["id"], "number": o["number"], "name": o["name"],
                                 "amount_g": grams})

    # Stücklistenzeilen eines Rezepts „aus Vorrat“ im Plan des Tages (L1, noch ohne Auftrag)
    from .service import demand as plan_demand
    for (rid, _d, order_no), part in plan_demand(conn, [day])["parts"].items():
        if rid not in stock_ids:
            continue
        grams = int(-(-part["grams"] // 1))
        if grams <= 0:
            continue
        e = entry(rid)
        e["grams"] += grams
        names = ", ".join(s["name"] for s in part["sources"].values())
        e["sources"].append({"kind": "plan", "order_no": order_no, "name": names, "amount_g": grams})
    return out


def _existing(conn, rid: int, consumer_day: str, ansatz_day: str) -> list[dict]:
    """Ansatz-Aufträge: verknüpft (``stock_for_date``) oder ohne Verknüpfung am Ansatztag angelegt."""
    rows = conn.execute(
        "SELECT o.id, o.status, o.planned_date, o.stock_for_date, "
        "       (SELECT COALESCE(SUM(d.target_g), 0) FROM order_dough d WHERE d.order_id = o.id) AS target_g, "
        "       EXISTS (SELECT 1 FROM batch b WHERE b.order_id = o.id) AS started "
        "FROM production_order o WHERE o.recipe_id = ? AND o.status <> 'cancelled' AND o.parent_order_id IS NULL "
        "AND (o.stock_for_date = ? OR (o.stock_for_date IS NULL AND o.planned_date = ?)) ORDER BY o.id",
        (rid, consumer_day, ansatz_day)).fetchall()
    return [{"order_id": r["id"], "status": r["status"], "planned_date": r["planned_date"],
             "target_g": r["target_g"], "linked": r["stock_for_date"] is not None,
             "started": bool(r["started"]) or r["status"] != "open"} for r in rows]


def _recipe(conn, rid: int) -> sqlite3.Row:
    row = conn.execute("SELECT r.id, r.number, r.preproduce, r.from_stock, r.archived, r.locked, v.name "
                       "FROM recipe r LEFT JOIN recipe_version v ON v.id = r.current_version_id WHERE r.id = ?",
                       (rid,)).fetchone()
    if row is None:
        raise NotFoundError("Rezept nicht gefunden.", code="not_found")
    return row


def _options(base: int, limit_g: int | None) -> dict:
    """Ergebnis je Wahl wie im Planer (R10-P7) mit eingeplantem Rest (L2)."""
    from .service import _plan
    out = {}
    for mode in (["exact", "up", "down", "drop"] if limit_g else ["exact", "drop"]):
        e = {"mode": mode, "manual_g": None, "demand_g": base, "surcharge": None}
        _plan(e, {"limit_g": limit_g})
        rest = max(0, base - e["target_g"]) if mode in ("down", "drop") else 0
        out[mode] = {"target_g": e["target_g"], "doughs": e["doughs"], "rest_g": rest, "hint": e["hint"]}
    return out


def _row(conn, rid: int, day: str, demand: dict | None) -> dict:
    r = _recipe(conn, rid)
    plan = conn.execute("SELECT ansatz_date, rest_g FROM stock_plan WHERE recipe_id = ? AND consumer_date = ?",
                        (rid, day)).fetchone()
    default_date = previous_production_day(conn, day) if r["preproduce"] else day
    ansatz_date = plan["ansatz_date"] if plan and plan["ansatz_date"] else default_date
    rest = plan["rest_g"] if plan else 0
    existing = _existing(conn, rid, day, ansatz_date)
    need = demand["grams"] if demand else 0
    ansatz_g = sum(e["target_g"] for e in existing)
    started = [e for e in existing if e["started"]]
    state = "none" if not existing else ("started" if started else "open")
    open_g = max(0, need - ansatz_g - rest)
    limit = active_limit(conn, rid)
    limit_g = limit["limit_g"] if limit else None
    # Grundlage der Wahl: ohne/mit offenem Ansatz der ganze Bedarf, sonst nur der Rest (Zusatzansatz)
    base = need if state in ("none", "open") else open_g
    hint = None
    if state == "started" and open_g > 0:
        hint = f"{open_g} g mehr Bedarf als angesetzt"
    elif state == "none" and need > 0 and open_g > 0:
        hint = "noch kein Ansatz angelegt"
    return {
        "recipe_id": rid, "number": r["number"], "name": r["name"], "preproduce": bool(r["preproduce"]),
        "from_stock": bool(r["from_stock"]), "limit_g": limit_g, "limit_label": limit["label"] if limit else None,
        "consumer_date": day, "ansatz_date": ansatz_date, "default_ansatz_date": default_date,
        "demand_g": need, "sources": demand["sources"] if demand else [],
        "existing": existing, "ansatz_g": ansatz_g, "rest_g": rest, "open_g": open_g, "state": state,
        "base_g": base, "options": _options(base, limit_g) if base > 0 else {}, "hint": hint,
    }


def overview(conn: sqlite3.Connection, day, recipe_id: int | None = None) -> dict:
    """Tagesansatz für den Produktionstag ``day`` (alle Rezepte „aus Vorrat“ mit Bedarf oder Ansatz)."""
    day = _day(day)
    demand = consumer_demand(conn, day)
    rids = set(demand)
    rids |= {r[0] for r in conn.execute(
        "SELECT recipe_id FROM production_order WHERE stock_for_date = ? AND status <> 'cancelled'", (day,))}
    rids |= {r[0] for r in conn.execute("SELECT recipe_id FROM stock_plan WHERE consumer_date = ?", (day,))}
    if recipe_id is not None:
        rids = {recipe_id}
    rows = [_row(conn, rid, day, demand.get(rid)) for rid in rids]
    rows.sort(key=lambda r: r["number"])
    return {"date": day, "rows": rows}


def apply(conn: sqlite3.Connection, day, recipe_id: int, data) -> dict:
    """Ansatz anlegen, anpassen (noch nicht gestartet) oder Zusatzansatz; Rest und Ansatztag speichern.

    ``data``: ``mode`` (exact/up/down/drop/hand), ``manual_g`` (bei hand), ``ansatz_date`` (optional)."""
    from ..production import orders as orders_mod
    from .service import MODES, _plan
    day = _day(day)
    data = data if isinstance(data, dict) else {}
    mode = data.get("mode", "exact")
    if mode not in MODES:
        raise ValidationError("Ungültige Wahl.", field="mode")
    r = _recipe(conn, recipe_id)
    if not r["from_stock"]:
        raise ConflictError("Das Rezept ist nicht „aus Vorrat“.", code="not_from_stock")
    ansatz_date = _day(data["ansatz_date"], "ansatz_date") if data.get("ansatz_date") else None
    if ansatz_date is not None and ansatz_date > day:
        raise ValidationError("Der Ansatz muss spätestens am Produktionstag gewogen werden.", field="ansatz_date")
    row = _row(conn, recipe_id, day, consumer_demand(conn, day).get(recipe_id))
    ansatz_date = ansatz_date or row["ansatz_date"]
    base = row["base_g"]
    manual = None
    if mode == "hand":
        try:
            manual = int(data.get("manual_g"))
        except (TypeError, ValueError):
            raise ValidationError("Von Hand: ganze Gramm.", field="manual_g") from None
        if manual < 0 or manual > 50_000_000:
            raise ValidationError("Von Hand: 0 g bis 50 000 kg.", field="manual_g")
    e = {"mode": "drop" if mode == "hand" and manual == 0 else mode, "manual_g": manual, "demand_g": base,
         "surcharge": None}
    _plan(e, {"limit_g": row["limit_g"]})
    rest = max(0, base - e["target_g"]) if e["mode"] in ("down", "drop", "hand") else 0
    if row["state"] == "started":
        rest += row["rest_g"]                       # Zusatzansatz: bisher eingeplanter Rest bleibt
    with transaction(conn):
        if row["state"] == "open":
            for ex in row["existing"]:              # L3: nicht gestarteten Ansatz ersetzen
                conn.execute("DELETE FROM order_item_override WHERE order_id = ?", (ex["order_id"],))
                conn.execute("DELETE FROM production_order WHERE id = ? AND status = 'open'", (ex["order_id"],))
        created = []
        if e["target_g"] > 0:
            prepared = orders_mod.prepare_order(conn, {
                "recipe_id": recipe_id, "basis_type": "total", "value": e["target_g"],
                "order_limit": row["limit_g"], "split_mode": "even", "split": True, "planned_date": ansatz_date})
            created.append(orders_mod.insert_order_in_tx(conn, prepared, extra={"stock_for_date": day}))
        conn.execute(
            "INSERT INTO stock_plan (recipe_id, consumer_date, ansatz_date, rest_g, updated_at) "
            "VALUES (?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')) "
            "ON CONFLICT (recipe_id, consumer_date) DO UPDATE SET ansatz_date = excluded.ansatz_date, "
            "rest_g = excluded.rest_g, updated_at = excluded.updated_at",
            (recipe_id, day, ansatz_date if ansatz_date != row["default_ansatz_date"] else None, rest))
    result = overview(conn, day, recipe_id)
    result["created_order_ids"] = created
    return result


def line_hint(conn: sqlite3.Connection, recipe_id: int, day: str) -> str | None:
    """Hinweis an der Zeile „aus Vorrat“ im Hauptteig (L6, AV-5) – nie eine Sperre."""
    try:
        row = _row(conn, recipe_id, day, consumer_demand(conn, day).get(recipe_id))
    except Exception:  # noqa: BLE001 – nur Hinweis, der Wiegeablauf darf daran nicht scheitern
        return None
    if any(e["status"] != "done" for e in row["existing"]):
        return f"Ansatz „{row['name']}“ ist noch nicht fertig gewogen – Rest aus dem Vorrat nehmen oder warten."
    if row["state"] == "started" and row["open_g"] > 0:
        return f"„{row['name']}“: {row['open_g']} g mehr Bedarf als angesetzt."
    return None

