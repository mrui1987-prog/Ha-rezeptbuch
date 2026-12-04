"""Einstellungen der Wasser-Anbindung (docs/konzept-wasser-anbindung.md 3.2, Michael 01.12.2026, 22:12/22:15).

* „Dosierwasser = Rohstoff …“ (genau einer): nur dessen Zeilen gehen an das Wasser-Add-on. Leer = alles wie bisher.
* „Scherbeneis = Rohstoff …“ (genau einer): für die automatische Eiszeile, mit Schmelzwärme gerechnet.
* Scherbeneis-Temperatur (−5 °C), Ersatzwerte T_min/T_max (17/40 °C), wenn das Wasser-Add-on nicht antwortet.
* Backstubentemperatur für Zutaten ohne Lagerort-Temperatur und Startwert ΔT_K ohne Wert am Rezept
  (Vorschlag Claude – offen, 02.12.2026).
* Knet-Erwärmung nach Knetzeit (Michael 04.12.2026): Startwert K je gewichteter Knetminute für die ersten
  3 Teige eines Rezepts und Gewicht der schnellen Stufe (docs/konzept-knetwaerme.md).

Werte in der Tabelle ``setting`` (nur geänderte), Lesen ohne PIN, Ändern mit PIN.
"""

from __future__ import annotations

import sqlite3

from ..db import transaction
from ..errors import ValidationError

# Schlüssel → (Startwert, kleinster, größter Wert, Bezeichnung, Einheit); None = Rohstoff-Auswahl
NUMBERS: dict[str, tuple[float, float, float, str, str]] = {
    "ice_temp_c": (-5.0, -40.0, 0.0, "Temperatur Scherbeneis", "°C"),
    "water_t_min_c": (17.0, 0.0, 40.0, "Ersatzwert T_min (kältestes Wasser)", "°C"),
    "water_t_max_c": (40.0, 10.0, 80.0, "Ersatzwert T_max (wärmstes Wasser)", "°C"),
    "bakery_temp_c": (20.0, 0.0, 40.0, "Backstube (Zutaten ohne Lagerort-Temperatur)", "°C"),
    "knead_rise_k": (6.0, -10.0, 30.0, "Startwert Knet-Erwärmung ΔT_K (Rezepte ohne Knetzeit)", "K"),
    # Knet-Erwärmung nach Knetzeit (docs/konzept-knetwaerme.md, Michael 04.12.2026)
    "knead_rate_k_min": (0.3, 0.0, 3.0, "Startwert Knet-Erwärmung je Knetminute (erste 3 Teige)", "K/min"),
    "knead_fast_weight": (3.0, 1.0, 10.0, "Gewicht schnelle Knetstufe (1 min schnell = n min langsam)", "×"),
}
MATERIALS = {"water_raw_material_id": "Dosierwasser = Rohstoff", "ice_raw_material_id": "Scherbeneis = Rohstoff"}


def _num(text) -> float | None:
    try:
        return float(str(text).replace(",", "."))
    except (TypeError, ValueError):
        return None


def load(conn: sqlite3.Connection) -> dict:
    keys = list(NUMBERS) + list(MATERIALS)
    stored = {r["key"]: r["value"] for r in conn.execute(
        f"SELECT key, value FROM setting WHERE key IN ({', '.join('?' * len(keys))})", keys)}
    out: dict = {}
    for key, (default, low, high, _l, _u) in NUMBERS.items():
        value = _num(stored.get(key))
        out[key] = value if value is not None and low <= value <= high else default
    for key in MATERIALS:
        try:
            value = int(stored.get(key) or 0)
        except (TypeError, ValueError):
            value = 0
        ok = value > 0 and conn.execute("SELECT 1 FROM raw_material WHERE id = ?", (value,)).fetchone()
        out[key] = value if ok else None
    return out


def describe(conn: sqlite3.Connection) -> dict:
    values = load(conn)
    names = {}
    for key in MATERIALS:
        rid = values[key]
        row = rid and conn.execute("SELECT number, COALESCE(display_name, name) AS n FROM raw_material WHERE id = ?",
                                   (rid,)).fetchone()
        names[key] = {"id": rid, "number": row["number"], "name": row["n"]} if row else None
    from .client import panel_path
    return {
        "materials": [{"key": k, "label": label, "raw_material": names[k]} for k, label in MATERIALS.items()],
        "numbers": [{"key": k, "value": values[k], "default": d, "min": lo, "max": hi, "label": label, "unit": unit}
                    for k, (d, lo, hi, label, unit) in NUMBERS.items()],
        "active": values["water_raw_material_id"] is not None,
        "panel": panel_path(),
    }


def save(conn: sqlite3.Connection, data) -> dict:
    if not isinstance(data, dict) or not data:
        raise ValidationError("Bitte mindestens einen Wert angeben.", code="invalid_request")
    clean: dict[str, str | None] = {}
    for key, raw in data.items():
        if key in MATERIALS:
            if raw in (None, "", 0):
                clean[key] = None
                continue
            try:
                rid = int(raw)
            except (TypeError, ValueError):
                raise ValidationError(f"{MATERIALS[key]}: bitte einen Rohstoff wählen.", field=key) from None
            row = conn.execute("SELECT type, archived FROM raw_material WHERE id = ?", (rid,)).fetchone()
            if row is None:
                raise ValidationError(f"{MATERIALS[key]}: Rohstoff nicht gefunden.", field=key, code="not_found")
            if row["type"] in ("aid", "goods"):
                raise ValidationError(f"{MATERIALS[key]}: nur Rohstoffe, keine Hilfsstoffe oder Handelsware.",
                                      field=key, code="raw_material_type")
            clean[key] = str(rid)
        elif key in NUMBERS:
            _d, low, high, label, unit = NUMBERS[key]
            value = _num(raw)
            if value is None or not low <= value <= high:
                raise ValidationError(f"{label}: bitte eine Zahl von {low:g} bis {high:g} {unit} eingeben.",
                                      field=key, code="setting_invalid")
            clean[key] = f"{round(value, 2):g}"
        else:
            raise ValidationError(f"Unbekannte Einstellung „{key}“.", field=key, code="unknown_setting")
    merged = load(conn)
    for k, v in clean.items():
        merged[k] = None if v is None else (_num(v) if k in NUMBERS else int(v))
    if merged["water_raw_material_id"] and merged["water_raw_material_id"] == merged["ice_raw_material_id"]:
        raise ValidationError("Dosierwasser und Scherbeneis müssen verschiedene Rohstoffe sein.",
                              field="ice_raw_material_id", code="same_raw_material")
    if merged["water_t_min_c"] >= merged["water_t_max_c"]:
        raise ValidationError("Ersatzwert T_min muss kleiner als T_max sein.", field="water_t_min_c",
                              code="setting_invalid")
    with transaction(conn):
        for key, value in clean.items():
            if value is None:
                conn.execute("DELETE FROM setting WHERE key = ?", (key,))
            else:
                conn.execute(
                    "INSERT INTO setting (key, value, updated_at) VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')) "
                    "ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                    (key, value))
    return describe(conn)
