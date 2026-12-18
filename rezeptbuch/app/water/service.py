"""Wasser-Anbindung im Wiegeablauf (W-B Teil 2, docs/konzept-wasser-anbindung.md 3 und 5).

* ``setup_batch`` – beim Teigstart: Lieferbereich lesen, T_Wasser rechnen (3.1), bei Bedarf automatisch eine
  Eiszeile einfügen, Auftrag schicken (je Teig einer, id = Chargennummer). Ohne Antwort: Wasser von Hand.
* ``apply_remote`` – Zustand vom Wasser-Add-on übernehmen: ``fertig`` → Ist der Wasserzeile; ``gestoppt``,
  ``fehler``, ``verworfen`` → Wasserzeile wird gewogen (schon gelaufenes Wasser zählt als Teilmenge).
* ``step`` / ``to_hand`` / ``discard`` – Wasser-Knopf und Teigabbruch.
* ``record_end_temp`` – Teigendtemperatur nach der letzten Zutat, daraus ΔT_K lernen (Mittel der letzten 5).
* Knet-Erwärmung nach Knetzeit (0.10.74, docs/konzept-knetwaerme.md): ΔT_K = Rate × (langsam + Gewicht × schnell);
  die ersten 3 gemessenen Teige eines Rezepts mit dem Startwert, danach mit der eigenen Rate.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import date, timedelta

from ..calculation.engine import tolerance_g
from ..db import transaction
from ..errors import ConflictError, NotFoundError, ValidationError
from ..production import batches
from ..production.common import utc_now
from . import calc, heat
from . import settings as water_settings
from .client import WaterRefused, WaterUnavailable

log = logging.getLogger("rezeptbuch.water")

LEARN_COUNT = 5                 # ΔT_K bzw. Rate: Mittel der letzten 5 gemessenen Teige je Rezept
START_DOUGHS = 3                # Knetrate: die ersten 3 gemessenen Teige rechnen mit dem Startwert (Michael 04.12.)
OUTLIER_K = 3.0                 # Abweichung vom Mittel der übrigen, ab der ein Wert als Ausreißer gilt
ACTIVE = ("wartet", "bereit", "laeuft", "bereit_kalt")
RUNNING = ("laeuft", "bereit_kalt")


def _now(now: str | None) -> str:
    return now or utc_now()


def _positions(text: str) -> list[int]:
    return [int(p) for p in text.split(",") if p]


def _num(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


# ---------------------------------------------------------------------------
# ΔT_K
# ---------------------------------------------------------------------------

def learned_knead(conn: sqlite3.Connection, recipe_id: int) -> tuple[float | None, int]:
    rows = conn.execute(
        "SELECT learned_k FROM dough_temperature WHERE recipe_id = ? AND learned_k IS NOT NULL "
        "ORDER BY measured_at DESC, batch_id DESC LIMIT ?", (recipe_id, LEARN_COUNT)).fetchall()
    if not rows:
        return None, 0
    return round(sum(r[0] for r in rows) / len(rows), 2), len(rows)


def knead_for(conn: sqlite3.Connection, recipe_id: int, version_k: float | None, default_k: float) -> tuple[float, str]:
    learned, count = learned_knead(conn, recipe_id)
    if learned is not None:
        return learned, f"gelernt ({count} Teig{'e' if count != 1 else ''})"
    if version_k is not None:
        return float(version_k), "Startwert Rezept"
    return float(default_k), "Startwert Einstellung"


def knead_minutes(slow, fast, fast_weight: float) -> float | None:
    """Gewichtete Knetzeit = langsam + Gewicht × schnell; ``None`` ohne Knetzeit am Rezept."""
    total = (slow or 0) + fast_weight * (fast or 0)
    return float(total) if total > 0 else None


def learned_rate(conn: sqlite3.Connection, recipe_id: int) -> tuple[float | None, int]:
    """Eigene Rate des Rezepts (K je gewichteter Knetminute): ``(Mittel der letzten 5, Anzahl gemessener Teige)``.
    Die Anzahl zählt alle gemessenen Teige mit Rate; das Mittel gilt erst ab ``START_DOUGHS``."""
    count = conn.execute("SELECT COUNT(*) FROM dough_temperature WHERE recipe_id = ? AND learned_rate IS NOT NULL",
                         (recipe_id,)).fetchone()[0]
    if not count:
        return None, 0
    rows = conn.execute(
        "SELECT learned_rate FROM dough_temperature WHERE recipe_id = ? AND learned_rate IS NOT NULL "
        "ORDER BY measured_at DESC, batch_id DESC LIMIT ?", (recipe_id, LEARN_COUNT)).fetchall()
    return round(sum(r[0] for r in rows) / len(rows), 4), count


def rate_for(conn: sqlite3.Connection, recipe_id: int, start_rate: float, knead_min: float,
             version_k: float | None = None) -> tuple[float, str]:
    """Knetrate (docs/konzept-knetwaerme.md): die ersten 3 gemessenen Teige mit dem Startwert, danach eigener Wert.

    Startwert: steht an der Rezeptversion ein Startwert ΔT_K, wird er auf die Knetzeit umgerechnet
    (ΔT_K ÷ Knetminuten), sonst gilt der Startwert aus den Einstellungen (K je Knetminute)."""
    mean, count = learned_rate(conn, recipe_id)
    if mean is not None and count >= START_DOUGHS:
        return mean, f"eigener Wert ({min(count, LEARN_COUNT)} Teige)"
    seen = f"{count} von {START_DOUGHS} Teigen gemessen"
    if version_k is not None and knead_min > 0:
        return round(float(version_k) / knead_min, 4), f"Startwert Rezept ({seen})"
    return float(start_rate), f"Startwert Einstellung ({seen})"


# ---------------------------------------------------------------------------
# Teigstart
# ---------------------------------------------------------------------------

def _sub_recipe_id(conn, item) -> int | None:
    if item["stock_recipe_id"] is not None:
        return item["stock_recipe_id"]
    if item["sub_order_id"] is None:
        return None
    row = conn.execute("SELECT recipe_id FROM production_order WHERE id = ?", (item["sub_order_id"],)).fetchone()
    return row["recipe_id"] if row else None


def _parts(conn, items, water_id: int, ice_id: int | None, bakery_c: float) -> tuple[list[dict], float]:
    """Übrige Zutaten (Masse, c, T) und Masse des festen Scherbeneises im Rezept."""
    mats = heat.material_rows(conn, {i["raw_material_id"] for i in items if i["raw_material_id"]})
    parts, fixed_ice = [], 0.0
    for i in items:
        if i["target_g"] <= 0 or i["raw_material_id"] == water_id:
            continue
        if ice_id is not None and i["raw_material_id"] == ice_id:
            fixed_ice += i["target_g"] / 1000
            continue
        if i["item_type"] == "raw_material":
            row = mats.get(i["raw_material_id"])
            c = heat.capacity(row)
            t, where = heat.temperature(row, bakery_c)
            name = i["display_name"] or i["raw_material_name"]
        else:
            rid = _sub_recipe_id(conn, i)
            c = heat.sub_recipe_capacity(conn, rid) if rid else heat.FALLBACK[1]
            t, where = bakery_c, "Backstube"
            name = i["stock_name"] or i["sub_name"] or "Unterrezept"
        parts.append({"position": i["position"], "name": name, "mass_kg": i["target_g"] / 1000, "c": round(c, 3),
                      "temp_c": t, "where": where})
    return parts, fixed_ice


def _split(total_g: int, targets: list[int]) -> list[int]:
    """Menge anteilig auf mehrere Wasserzeilen verteilen (Rest auf die erste)."""
    whole = sum(targets)
    if whole <= 0:
        return [0] * len(targets)
    out = [total_g * t // whole for t in targets]
    out[0] += total_g - sum(out)
    return out


def _insert_ice(conn, batch_id: int, ice_id: int, grams: int, after_position: int) -> int:
    rm = conn.execute("SELECT * FROM raw_material WHERE id = ?", (ice_id,)).fetchone()
    pos = conn.execute("SELECT MAX(position) + 1 FROM batch_item WHERE batch_id = ?", (batch_id,)).fetchone()[0]
    tol = tolerance_g(grams, rm["tolerance_unit"], rm["tolerance_value"])
    conn.execute(
        "INSERT INTO batch_item (batch_id, position, item_type, raw_material_id, raw_material_number, raw_material_name, "
        "target_g, tolerance_g, units_target, rest_target_g, sort_key) VALUES (?, ?, 'raw_material', ?, ?, ?, ?, ?, 0, ?, ?)",
        (batch_id, pos, ice_id, rm["number"], rm["name"], grams, tol, grams, after_position + 0.5))
    return pos


def _candidate(conn, batch_id: int):
    """Teig, der für einen Wasserauftrag in Frage kommt: Dosierwasser eingestellt, Teig läuft, noch kein Auftrag,
    offene Wasserzeile. Liefert ``(settings, batch_row, items, water_items)`` oder ``None``."""
    s = water_settings.load(conn)
    water_id = s["water_raw_material_id"]
    if water_id is None:
        return None
    b = conn.execute(
        "SELECT b.*, v.dough_temp_c, v.knead_rise_k, v.knead_slow_min, v.knead_fast_min, v.name AS recipe_name, "
        "       o.recipe_id, r.water_hand "
        "FROM batch b JOIN production_order o ON o.id = b.order_id "
        "JOIN recipe r ON r.id = o.recipe_id "
        "JOIN recipe_version v ON v.id = b.recipe_version_id WHERE b.id = ?", (batch_id,)).fetchone()
    if b is None or b["status"] != "running":
        return None
    if conn.execute("SELECT 1 FROM water_order WHERE batch_id = ?", (batch_id,)).fetchone():
        return None                                              # schon eingerichtet
    items = batches._item_rows(conn, batch_id)
    water = [i for i in items if i["item_type"] == "raw_material" and i["raw_material_id"] == water_id
             and i["stock_recipe_id"] is None and i["target_g"] > 0 and i["ack_type"] is None]
    if not water:
        return None
    return s, b, items, water


def choice_state(conn, batch_id: int) -> str | None:
    """Wasser-Fenster (docs/konzept-wasser-anbindung.md 8): ``"ask"`` = Rezept noch nicht entschieden, die Station
    fragt Hand/Automatik; ``"hand"`` = bewusst Hand (Station bietet „Automatik einrichten“); sonst ``None``."""
    found = _candidate(conn, batch_id)
    if found is None:
        return None
    _s, b, _items, _water = found
    if b["water_hand"]:
        return "hand"
    return "ask" if b["dough_temp_c"] is None else None


def setup_batch(conn: sqlite3.Connection, batch_id: int, client, *, station_name: str | None = None,
                dough_temp_c: float | None = None, knead: tuple | None = None) -> dict | None:
    """Nach dem Teigstart. Ohne Einstellung „Dosierwasser“, ohne Wasserzeile oder ohne Soll-Teigtemperatur
    (Rezept oder ``dough_temp_c`` aus dem Wasser-Fenster) bleibt alles wie bisher (Wasser wird gewogen).
    Steht das Rezept auf „Wasser von Hand“, gibt es keinen Auftrag."""
    found = _candidate(conn, batch_id)
    if found is None:
        return None
    s, b, items, water = found
    water_id, ice_id = s["water_raw_material_id"], s["ice_raw_material_id"]
    target_c = dough_temp_c if dough_temp_c is not None else b["dough_temp_c"]
    if target_c is None or (b["water_hand"] and dough_temp_c is None):
        return None
    liquid_g = sum(i["target_g"] for i in water)

    # Lieferbereich (beim Teigstart gelesen); ohne Antwort Ersatzwerte, Wasser von Hand
    reachable, dosing, reason = True, True, None
    t_min, t_max, source = s["water_t_min_c"], s["water_t_max_c"], "fallback"
    try:
        rng = client.supply_range(liquid_g / 1000)
        if _num(rng.get("t_min")) is not None and _num(rng.get("t_max")) is not None:
            t_min, t_max, source = float(rng["t_min"]), float(rng["t_max"]), "addon"
        dosing = rng.get("dosing", True) is not False
        if not dosing:
            reason = "Wasser-Add-on steht auf „Nur Berechnung“ – Wasser von Hand wiegen."
    except WaterUnavailable:
        reachable, reason = False, "Wasser-Add-on antwortet nicht – Wasser von Hand wiegen."
    except WaterRefused as exc:
        reachable, reason = False, f"Wasser-Add-on lehnt ab ({exc.text or exc.key or exc.status}) – Wasser von Hand wiegen."

    slow, fast = knead if knead is not None else (b["knead_slow_min"], b["knead_fast_min"])
    knead_min = knead_minutes(slow, fast, s["knead_fast_weight"])
    knead_rate = None
    if knead_min is not None:                                  # ΔT_K nach Knetzeit (Michael 04.12.2026)
        knead_rate, rate_src = rate_for(conn, b["recipe_id"], s["knead_rate_k_min"], knead_min, b["knead_rise_k"])
        knead_k = round(knead_rate * knead_min, 2)
        knead_src = f"{knead_rate:.2f} K/min × {knead_min:g} min, {rate_src}".replace(".", ",")
    else:                                                      # ohne Knetzeit: fester Wert wie bisher
        knead_k, knead_src = knead_for(conn, b["recipe_id"], b["knead_rise_k"], s["knead_rise_k"])
    parts, fixed_ice = _parts(conn, items, water_id, ice_id, s["bakery_temp_c"])
    p = calc.plan([calc.Part(x["mass_kg"], x["c"], x["temp_c"]) for x in parts], liquid_g / 1000,
                  float(target_c), knead_k, t_min, t_max, fixed_ice_kg=fixed_ice,
                  ice_temp_c=s["ice_temp_c"], ice_available=ice_id is not None)
    ice_g = int(round(p.ice_kg * 1000))
    water_g = liquid_g - ice_g
    warning = " ".join(p.notes) or None
    if p.case == "too_warm":
        warning = (warning or "") + f" Erwartete Teigtemperatur {p.expected_c:.1f} °C."
    elif p.case == "no_ice":
        warning = (warning or "") + f" Erwartete Teigtemperatur {p.expected_c:.1f} °C."
    calc_doc = {"parts": parts, "fixed_ice_kg": fixed_ice, "liquid_g": liquid_g, "ice_temp_c": s["ice_temp_c"],
                "knead_source": knead_src, "raw_water_temp_c": round(p.raw_temp_c, 2) if p.raw_temp_c is not None
                else None, "case": p.case, "water_positions": [i["position"] for i in water],
                "ice_positions": [i["position"] for i in items if ice_id is not None
                                  and i["raw_material_id"] == ice_id]}
    with transaction(conn):
        if ice_g > 0:
            pos = _insert_ice(conn, batch_id, ice_id, ice_g, water[0]["position"])
            calc_doc["auto_ice_position"] = pos
            calc_doc["ice_positions"].append(pos)
            for item, grams in zip(water, _split(water_g, [i["target_g"] for i in water])):
                conn.execute("UPDATE batch_item SET target_g = ?, rest_target_g = ?, "
                             "tolerance_g = MIN(tolerance_g, ?) WHERE id = ?",
                             (grams, grams, grams, item["id"]))
        conn.execute(
            "INSERT INTO dough_temperature (batch_id, recipe_id, target_c, knead_k, water_temp_c, water_l, ice_g, "
            "t_min, t_max, range_source, expected_c, warning, calc_json, knead_min, knead_rate) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (batch_id, b["recipe_id"], target_c, knead_k, p.water_temp_c, round(water_g / 1000, 3), ice_g,
             t_min, t_max, source, p.expected_c, warning, json.dumps(calc_doc, ensure_ascii=False),
             knead_min, knead_rate))
    result = {"water_temp_c": p.water_temp_c, "water_l": round(water_g / 1000, 3), "ice_g": ice_g,
              "warning": warning, "case": p.case}
    if water_g <= 0:
        return result                                          # alles Eis: Wasserzeile ohne Menge
    order = {"id": b["batch_no"], "teig": f"{b['recipe_name']} · Teig {b['dough_index']}"[:80],
             "station": (station_name or f"Waage {b['owner_station_id']}")[:80],
             "menge_l": round(water_g / 1000, 2), "temp_c": p.water_temp_c}
    state, remote, message = "hand", None, reason
    if reachable and dosing:
        try:
            answer = client.submit(order)
            state, remote, message = "open", answer.get("zustand"), None
        except WaterUnavailable:
            message = "Wasser-Add-on antwortet nicht – Wasser von Hand wiegen."
        except WaterRefused as exc:
            message = f"Wasserauftrag abgelehnt ({exc.text or exc.key or exc.status}) – Wasser von Hand wiegen."
    with transaction(conn):
        conn.execute(
            "INSERT INTO water_order (batch_id, order_key, positions, state, remote_state, volume_l, temp_c, message) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (batch_id, order["id"], ",".join(str(i["position"]) for i in water), state, remote, order["menge_l"],
             order["temp_c"], message))
        if state == "open":
            _move_off_water(conn, batch_id)
    result.update(state=state, message=message)
    return result


def _move_off_water(conn, batch_id: int) -> None:
    """Steht der Teig gerade auf dem Dosierwasser, weiter zur nächsten Zutat (Wasser wird übersprungen)."""
    row = conn.execute("SELECT current_position FROM batch WHERE id = ?", (batch_id,)).fetchone()
    nxt = batches._next_position(conn, batch_id)
    if row["current_position"] != nxt:
        conn.execute("UPDATE batch SET current_position = ? WHERE id = ?", (nxt, batch_id))


# ---------------------------------------------------------------------------
# Lesen
# ---------------------------------------------------------------------------

def order_row(conn, batch_id: int):
    return conn.execute("SELECT * FROM water_order WHERE batch_id = ?", (batch_id,)).fetchone()


def open_orders(conn) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM water_order WHERE state = 'open' ORDER BY created_at, batch_id").fetchall()


def batch_view(conn, batch_id: int, live: dict | None = None) -> dict | None:
    """Für die Station: Wasserauftrag, Rechnung und ob die Teigtemperatur noch fehlt (``temp.missing``)."""
    w = order_row(conn, batch_id)
    t = conn.execute("SELECT * FROM dough_temperature WHERE batch_id = ?", (batch_id,)).fetchone()
    choice = choice_state(conn, batch_id)
    if w is None and t is None and choice is None:
        return None
    status = conn.execute("SELECT status FROM batch WHERE id = ?", (batch_id,)).fetchone()["status"]
    out: dict = {"order": None, "temp": None, "choice": choice, "knead_missing": False}
    if choice is not None:                                     # Wasser-Fenster fragt dann auch die Knetzeit
        v = conn.execute("SELECT v.knead_slow_min, v.knead_fast_min FROM batch b JOIN production_order o "
                         "ON o.id = b.order_id JOIN recipe r ON r.id = o.recipe_id "
                         "JOIN recipe_version v ON v.id = r.current_version_id WHERE b.id = ?", (batch_id,)).fetchone()
        out["knead_missing"] = v is not None and not (v["knead_slow_min"] or v["knead_fast_min"])
    if w is not None:
        o = {"id": w["order_key"], "state": w["state"], "zustand": w["remote_state"], "volume_l": w["volume_l"],
             "temp_c": w["temp_c"], "actual_l": w["actual_l"], "message": w["message"],
             "positions": _positions(w["positions"]), "platz": None, "strang": None, "progress_l": None,
             "blockiert": False, "offline": False}
        if live:
            o.update({k: live.get(k) for k in ("zustand", "platz", "strang", "progress_l", "blockiert", "offline")
                      if k in live})
        out["order"] = o
    if t is not None:
        out["temp"] = {"target_c": t["target_c"], "knead_k": t["knead_k"], "water_temp_c": t["water_temp_c"],
                       "water_l": t["water_l"], "ice_g": t["ice_g"], "expected_c": t["expected_c"],
                       "warning": t["warning"], "t_min": t["t_min"], "t_max": t["t_max"],
                       "range_source": t["range_source"], "end_temp_c": t["end_temp_c"],
                       "learned_k": t["learned_k"], "skipped": bool(t["skipped"]),
                       "knead_min": t["knead_min"], "knead_rate": t["knead_rate"], "learned_rate": t["learned_rate"],
                       "knead_source": json.loads(t["calc_json"]).get("knead_source"),
                       "missing": status == "done" and t["end_temp_c"] is None}
    return out


def choose(conn: sqlite3.Connection, batch_id: int, payload: dict, client, *, station_name: str | None = None) -> str:
    """Wasser-Fenster (docs/konzept-wasser-anbindung.md 8): ``mode`` = ``"hand"`` oder ``"auto"`` (mit ``temp_c``).

    Hand: Rezept merkt „Wasser von Hand“, der Teig wird wie bisher gewogen. Automatik: Soll-Teigtemperatur wird am
    Rezept gespeichert (neue Version, wenn die aktuelle schon gewogen wurde), danach läuft für **diesen** Teig
    gleich die Rechnung und der Auftrag. Liefert den neuen Zustand (``"hand"`` | ``"auto"``)."""
    from ..recipes import service as recipes

    mode = payload.get("mode")
    if mode not in ("hand", "auto"):
        raise ValidationError("mode muss „hand“ oder „auto“ sein.", field="mode")
    found = _candidate(conn, batch_id)
    state = choice_state(conn, batch_id)
    if found is None or state is None:
        raise ConflictError("Für diesen Teig gibt es keine Wasserwahl (Wasser schon eingerichtet oder gewogen).",
                            code="no_water_choice")
    recipe_id = found[1]["recipe_id"]
    source = f"station_{found[1]['owner_station_id']}" if found[1]["owner_station_id"] in (1, 2) else "system"
    if mode == "hand":
        with transaction(conn):
            recipes.set_planning_in_tx(conn, recipe_id, {"water_hand": True}, source=source)
        return "hand"
    temp = payload.get("temp_c")
    if temp is None or (isinstance(temp, str) and not temp.strip()):
        raise ValidationError("Soll-Teigtemperatur fehlt.", field="temp_c")
    slow, fast = payload.get("knead_slow_min"), payload.get("knead_fast_min")
    with transaction(conn):
        done = recipes.set_water_automatic(conn, recipe_id, temp, knead_slow_min=slow, knead_fast_min=fast,
                                           source=source)
    setup_batch(conn, batch_id, client, station_name=station_name, dough_temp_c=done["dough_temp_c"],
                knead=done["knead"])
    return "auto"


# ---------------------------------------------------------------------------
# Zustand vom Wasser-Add-on übernehmen
# ---------------------------------------------------------------------------

def _owner(conn, batch_id: int):
    return conn.execute("SELECT b.*, o.recipe_id FROM batch b JOIN production_order o ON o.id = b.order_id "
                        "WHERE b.id = ?", (batch_id,)).fetchone()


def _open_lines(conn, batch_id: int, positions: list[int]) -> list[sqlite3.Row]:
    marks = ", ".join("?" * len(positions))
    return conn.execute(f"SELECT * FROM batch_item WHERE batch_id = ? AND position IN ({marks}) ORDER BY position",
                        [batch_id, *positions]).fetchall()


def finish_order(conn, batch_id: int, actual_l: float | None, *, now: str | None = None) -> bool:
    """``fertig``: gemessene Menge wird Ist der Wasserzeile(n). Nur bei laufendem Teig; pausiert → später."""
    now = _now(now)
    w = order_row(conn, batch_id)
    b = _owner(conn, batch_id)
    if w is None or w["state"] != "open":
        return False
    if b["status"] == "cancelled":
        with transaction(conn):
            conn.execute("UPDATE water_order SET state = 'discarded', remote_state = 'fertig', actual_l = ?, "
                         "updated_at = ? WHERE batch_id = ?", (actual_l, now, batch_id))
        return True
    if b["status"] != "running":
        return False
    station = b["owner_station_id"]
    lines = [r for r in _open_lines(conn, batch_id, _positions(w["positions"])) if r["ack_type"] is None]
    measured = actual_l is not None
    total_g = int(round((actual_l if measured else w["volume_l"]) * 1000))
    note = batches.WATER_NOTE + (f" {actual_l:.2f} l".replace(".", ",") if measured else " (Menge nicht gemessen, Soll)")
    with transaction(conn):
        conn.execute("UPDATE water_order SET state = 'done', remote_state = 'fertig', actual_l = ?, updated_at = ? "
                     "WHERE batch_id = ?", (actual_l, now, batch_id))
        for item, grams in zip(lines, _split(total_g, [r["target_g"] for r in lines])):
            batches._event(conn, item["id"], "hand", station, now, weight_g=grams, note=note)
            batches._complete(conn, batches._batch_row(conn, batch_id), item, "hand", grams, station, now)
    return True


def to_hand(conn, batch_id: int, message: str, *, remote_state: str | None = None, partial_l: float | None = None,
            now: str | None = None) -> bool:
    """Wasserzeile wird gewogen; schon gelaufenes Wasser zählt als Teilmenge der ersten Wasserzeile."""
    now = _now(now)
    w = order_row(conn, batch_id)
    if w is None or w["state"] != "open":
        return False
    b = _owner(conn, batch_id)
    with transaction(conn):
        conn.execute("UPDATE water_order SET state = 'hand', remote_state = COALESCE(?, remote_state), "
                     "actual_l = ?, message = ?, updated_at = ? WHERE batch_id = ?",
                     (remote_state, partial_l, message, now, batch_id))
        if partial_l and partial_l > 0:
            lines = [r for r in _open_lines(conn, batch_id, _positions(w["positions"])) if r["ack_type"] is None]
            if lines:
                batches._event(conn, lines[0]["id"], "partial", b["owner_station_id"] or 1, now,
                               weight_g=int(round(partial_l * 1000)), stable=True,
                               note=f"{batches.WATER_NOTE}: schon gelaufen")
    return True


def apply_remote(conn, batch_id: int, view: dict, *, now: str | None = None) -> str | None:
    """Abgeschlossenen Zustand übernehmen. Gibt ein Ereignis für den Live-Kanal zurück oder None."""
    zustand = view.get("zustand")
    ist = _num(view.get("ist_l"))
    if zustand == "fertig":
        return "water_done" if finish_order(conn, batch_id, ist, now=now) else None
    if zustand == "gestoppt":
        text = "Wasser gestoppt" + (f" – {ist:.2f} l schon im Kessel, Rest".replace(".", ",") if ist else " –") + \
               " von Hand wiegen."
        return "water_hand" if to_hand(conn, batch_id, text, remote_state=zustand, partial_l=ist, now=now) else None
    if zustand == "fehler":
        text = "Wasser-Add-on meldet einen Fehler" + (f" ({view.get('message')})" if view.get("message") else "") + \
               (f" – {ist:.2f} l gelaufen".replace(".", ",") if ist else "") + " – Wasser von Hand wiegen."
        return "water_hand" if to_hand(conn, batch_id, text, remote_state=zustand, partial_l=ist, now=now) else None
    if zustand == "verworfen":
        return "water_hand" if to_hand(conn, batch_id, "Wasserauftrag verworfen – Wasser von Hand wiegen.",
                                       remote_state=zustand, now=now) else None
    if zustand in ACTIVE:
        w = order_row(conn, batch_id)
        if w is not None and w["remote_state"] != zustand:
            with transaction(conn):
                conn.execute("UPDATE water_order SET remote_state = ?, updated_at = ? WHERE batch_id = ?",
                             (zustand, _now(now), batch_id))
    return None


# ---------------------------------------------------------------------------
# Wasser-Knopf, Handumschaltung, Teigabbruch
# ---------------------------------------------------------------------------

def _require_open(conn, batch_id: int):
    w = order_row(conn, batch_id)
    if w is None or w["state"] != "open":
        raise ConflictError("Für diesen Teig ist kein Wasserauftrag offen.", code="no_water_order")
    return w


def step(conn, batch_id: int, payload, client) -> dict:
    """Taste „Start“/„Kaltwasser-Start“ an der Station → ``weiter``; 409 vom Add-on kommt als Meldung zurück."""
    if not isinstance(payload, dict):
        raise ValidationError("Ungültige Anfrage.", code="invalid_request")
    action = payload.get("action")
    w = _require_open(conn, batch_id)
    if action == "hand":
        return hand(conn, batch_id, payload, client)
    if action not in ("start", "kalt"):
        raise ValidationError("Unbekannte Aktion.", field="action", code="action_invalid")
    try:
        view = client.step(w["order_key"], action)
    except WaterUnavailable:
        raise ConflictError("Wasser-Add-on antwortet nicht.", code="water_unavailable") from None
    except WaterRefused as exc:
        if exc.status == 409:
            raise ConflictError("Gerade nicht möglich – " + (exc.text or "Wasser ist nicht bereit") + ".",
                                code="water_state") from None
        raise ConflictError(f"Wasser-Add-on lehnt ab: {exc.text or exc.key}.", code="water_refused") from None
    apply_remote(conn, batch_id, view)
    return view


def hand(conn, batch_id: int, payload, client) -> dict:
    """Wasser von Hand wiegen: Auftrag verwerfen (läuft er, erst STOPP in der Wasserstation)."""
    w = _require_open(conn, batch_id)
    text = "Wasser von Hand wiegen? Der Wasserauftrag wird verworfen."
    if w["remote_state"] in RUNNING:
        text = ("Das Wasser lief zuletzt. Nur weiter, wenn es in der Wasserstation gestoppt ist – "
                "bereits gelaufenes Wasser bitte berücksichtigen. Wasser von Hand wiegen?")
    batches.require_confirm(payload, text)
    try:
        view = client.discard(w["order_key"])
        state = view.get("zustand")
        if state in RUNNING:
            raise ConflictError("Das Wasser läuft – erst in der Wasserstation STOPP.", code="water_running")
        if state not in ACTIVE:
            event = apply_remote(conn, batch_id, view)
            if event:
                return {"event": event}
    except WaterRefused as exc:
        if exc.status == 409:
            raise ConflictError("Das Wasser läuft – erst in der Wasserstation STOPP.", code="water_running") from None
    except WaterUnavailable:
        pass                                    # ohne Antwort: hier auf Hand, das Add-on verwirft beim Teigabbruch
    to_hand(conn, batch_id, "Wasser von Hand wiegen (an der Station gewählt).")
    return {"event": "water_hand"}


def check_cancel(conn, batch_id: int) -> None:
    """Teigabbruch: ein laufendes Wasser erst stoppen (laufende Aufträge verwirft nur STOPP)."""
    w = order_row(conn, batch_id)
    if w is not None and w["state"] == "open" and w["remote_state"] in RUNNING:
        raise ConflictError("Das Wasser läuft – erst in der Wasserstation STOPP, dann abbrechen.",
                            code="water_running")


def discard(conn, batch_id: int, client, *, now: str | None = None) -> None:
    """Nach dem Abbruch: Auftrag verwerfen; ohne Antwort trotzdem hier als verworfen merken."""
    w = order_row(conn, batch_id)
    if w is None or w["state"] != "open":
        return
    note = None
    try:
        client.discard(w["order_key"])
    except (WaterUnavailable, WaterRefused) as exc:
        note = f"Verwerfen beim Wasser-Add-on nicht bestätigt ({exc}) – dort bitte prüfen."
        log.warning("Wasserauftrag %s: %s", w["order_key"], note)
    with transaction(conn):
        conn.execute("UPDATE water_order SET state = 'discarded', remote_state = 'verworfen', message = ?, "
                     "updated_at = ? WHERE batch_id = ?", (note, _now(now), batch_id))


# ---------------------------------------------------------------------------
# Teigendtemperatur und ΔT_K lernen
# ---------------------------------------------------------------------------

def record_end_temp(conn, batch_id: int, payload, *, now: str | None = None) -> dict:
    """Teigtemperatur nach dem Kneten eintragen oder korrigieren (M10-26: jederzeit nach dem Abwiegen, auch später).
    Ein zweiter Wert ersetzt den ersten; gelernt wird aus den gespeicherten Werten, also automatisch neu."""
    now = _now(now)
    if not isinstance(payload, dict):
        raise ValidationError("Ungültige Anfrage.", code="invalid_request")
    t = conn.execute("SELECT * FROM dough_temperature WHERE batch_id = ?", (batch_id,)).fetchone()
    b = conn.execute("SELECT status FROM batch WHERE id = ?", (batch_id,)).fetchone()
    if t is None or b is None:
        raise NotFoundError("Für diesen Teig gibt es keine Temperaturrechnung.", code="not_found")
    if b["status"] != "done":
        raise ConflictError("Die Teigtemperatur gibt es erst nach der letzten Zutat.", code="batch_not_done")
    raw = payload.get("temp_c")
    try:
        end = float(str(raw).replace(",", "."))
    except (TypeError, ValueError):
        raise ValidationError("Bitte die Teigtemperatur in °C eingeben.", field="temp_c") from None
    if not -10 <= end <= 60:
        raise ValidationError("Teigtemperatur bitte zwischen −10 und 60 °C.", field="temp_c")
    mix = actual_mix(conn, batch_id, t)
    learned = None if mix is None else round(end - mix, 2)
    rate = round(learned / t["knead_min"], 4) if learned is not None and t["knead_min"] else None
    with transaction(conn):
        conn.execute("UPDATE dough_temperature SET end_temp_c = ?, mix_temp_c = ?, learned_k = ?, learned_rate = ?, "
                     "skipped = 0, measured_at = ? WHERE batch_id = ?",
                     (round(end, 1), None if mix is None else round(mix, 2), learned, rate, now, batch_id))
    out = batch_view(conn, batch_id)["temp"]
    out["learned_mean_k"], out["learned_count"] = learned_knead(conn, t["recipe_id"])
    out["learned_mean_rate"], out["rate_count"] = learned_rate(conn, t["recipe_id"])
    out["rate_start_doughs"] = START_DOUGHS
    return out


def recent(conn, station: int | None = None, days: int = 2, today: date | None = None) -> list[dict]:
    """Fertig gewogene Teige mit Wasserrechnung von heute und gestern (nach Chargennummer) für die Chargenübersicht
    der Station: ``end_temp_c`` ``None`` = Temperatur fehlt (M10-26)."""
    day = today or date.today()
    prefixes = tuple((day - timedelta(days=d)).strftime("%Y%m%d") + "-" for d in range(max(1, days)))
    rows = conn.execute(
        "SELECT t.batch_id, t.target_c, t.end_temp_c, b.batch_no, b.dough_index, b.owner_station_id, "
        "       COALESCE(v.name, '') AS recipe_name "
        "FROM dough_temperature t JOIN batch b ON b.id = t.batch_id "
        "LEFT JOIN recipe_version v ON v.id = b.recipe_version_id "
        "WHERE b.status = 'done' ORDER BY b.id DESC LIMIT 300").fetchall()
    return [{"batch_id": r["batch_id"], "batch_no": r["batch_no"], "dough_index": r["dough_index"],
             "recipe_name": r["recipe_name"], "target_c": r["target_c"], "end_temp_c": r["end_temp_c"]}
            for r in rows
            if str(r["batch_no"]).startswith(prefixes) and (station is None or r["owner_station_id"] in (None, station))]


def actual_mix(conn, batch_id: int, t) -> float | None:
    """Mischtemperatur aus den tatsächlichen Werten: Waage-Ist der Zutaten, Wasser-Ist, Eis-Ist."""
    doc = json.loads(t["calc_json"])
    actual = {r["position"]: (r["actual_g"] if r["actual_g"] is not None else r["target_g"]) for r in conn.execute(
        "SELECT position, actual_g, target_g, ack_type FROM batch_item WHERE batch_id = ? AND ack_type IS NOT 'skipped'",
        (batch_id,))}
    parts = [calc.Part(actual[p["position"]] / 1000, p["c"], p["temp_c"]) for p in doc["parts"]
             if p["position"] in actual]
    water_kg = sum(actual.get(p, 0) for p in doc["water_positions"]) / 1000
    ice_kg = sum(actual.get(p, 0) for p in doc["ice_positions"]) / 1000
    w = order_row(conn, batch_id)
    water_temp = t["water_temp_c"]
    if w is not None and w["state"] == "done":
        water_temp = w["temp_c"] if w["temp_c"] is not None else water_temp
    if water_temp is None:
        return None
    return calc.mix_temperature(parts, water_kg, water_temp, ice_kg, doc.get("ice_temp_c", -5.0))


def table(conn, recipe_id: int | None = None, limit: int = 200) -> list[dict]:
    """Tabelle der Teigendtemperaturen; Ausreißer: mehr als 3 K vom Mittel der übrigen gelernten Werte des Rezepts."""
    where, args = "", []
    if recipe_id is not None:
        where, args = "WHERE t.recipe_id = ?", [recipe_id]
    rows = conn.execute(
        "SELECT t.*, b.batch_no, b.dough_index, b.started_at, r.number AS recipe_number, "
        "       COALESCE(v.name, '') AS recipe_name "
        "FROM dough_temperature t JOIN batch b ON b.id = t.batch_id JOIN recipe r ON r.id = t.recipe_id "
        "LEFT JOIN recipe_version v ON v.id = r.current_version_id "
        f"{where} ORDER BY t.created_at DESC, t.batch_id DESC LIMIT ?", [*args, limit]).fetchall()
    by_recipe: dict[int, list[float]] = {}
    for r in rows:
        if r["learned_k"] is not None:
            by_recipe.setdefault(r["recipe_id"], []).append(r["learned_k"])
    out = []
    for r in rows:
        others = list(by_recipe.get(r["recipe_id"], []))
        outlier = False
        if r["learned_k"] is not None and len(others) > 1:
            others.remove(r["learned_k"])
            mean = sum(others) / len(others)
            outlier = abs(r["learned_k"] - mean) > OUTLIER_K
        out.append({"batch_id": r["batch_id"], "batch_no": r["batch_no"], "dough_index": r["dough_index"],
                    "recipe_id": r["recipe_id"], "recipe_number": r["recipe_number"], "recipe_name": r["recipe_name"],
                    "started_at": r["started_at"], "target_c": r["target_c"], "knead_k": r["knead_k"],
                    "water_temp_c": r["water_temp_c"], "water_l": r["water_l"], "ice_g": r["ice_g"],
                    "expected_c": r["expected_c"], "end_temp_c": r["end_temp_c"], "mix_temp_c": r["mix_temp_c"],
                    "learned_k": r["learned_k"], "skipped": bool(r["skipped"]), "outlier": outlier,
                    "knead_min": r["knead_min"], "knead_rate": r["knead_rate"], "learned_rate": r["learned_rate"],
                    "warning": r["warning"]})
    return out
