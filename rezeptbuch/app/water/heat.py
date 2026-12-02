"""Wärmekapazität und Temperatur je Zutat (docs/konzept-wasser-anbindung.md 3.1).

Wärmekapazität in kJ/(kg·K): am Rohstoff einstellbar, sonst Vorgabe nach Art. Die Art wird aus dem Rohstofftyp
(„Mehl“) und dem Namen erkannt (Wasser 4,19 · Mehl/Schrot 1,7 · Milch 3,9 · Eier 3,2 · Butter/Fett 2,0 ·
Zucker 1,25 · Salz 0,9 · Hefe 3,0 · Eis 2,1). Mehl 1,7 ist eine Annahme ohne Quelle (Feuchte, Eiweiß), deshalb
änderbar; Fehler gleicht das gelernte ΔT_K weitgehend aus.

Temperatur: feste Temperatur des ersten Lagerorts, sonst Backstube (Michael 22:12: Fühler später).
"""

from __future__ import annotations

import sqlite3

from .calc import C_WATER

# (Art, c, Suchwörter im Namen) – erste passende Art gilt; Reihenfolge: speziell vor allgemein
KINDS: list[tuple[str, float, tuple[str, ...]]] = [
    ("Eis", 2.1, ("scherbeneis", " eis ", "crushed")),
    ("Wasser", C_WATER, ("wasser",)),
    ("Milch", 3.9, ("milch", "sahne", "buttermilch", "joghurt", "quark")),
    ("Eier", 3.2, ("eigelb", "eiweiß", "eiweiss", "vollei", "eier", " ei ")),
    ("Butter/Fett", 2.0, ("butter", "margarine", "fett", "öl", "schmalz")),
    ("Zucker", 1.25, ("zucker", "honig", "sirup", "dextrose")),
    ("Salz", 0.9, ("salz",)),
    ("Hefe", 3.0, ("hefe",)),
    ("Mehl/Schrot", 1.7, ("mehl", "schrot", "grieß", "griess", "flocken", "kleie")),
]
# Vorschlag Claude – offen (02.12.2026): unbekannte Zutaten wie trockene Ware (Mehl) rechnen
FALLBACK = ("sonstige (wie Mehl)", 1.7)


def default_kind(name: str | None, rm_type: str | None) -> tuple[str, float]:
    if rm_type == "flour":
        return "Mehl/Schrot", 1.7
    text = " " + (name or "").casefold() + " "
    for kind, c, words in KINDS:
        if any(w in text for w in words):
            return kind, c
    return FALLBACK


def heat_info(name: str | None, rm_type: str | None, stored: float | None) -> dict:
    kind, c = default_kind(name, rm_type)
    return {"heat_capacity": stored, "heat_default": c, "heat_kind": kind,
            "heat_effective": stored if stored is not None else c}


def material_rows(conn: sqlite3.Connection, ids: set[int]) -> dict[int, sqlite3.Row]:
    if not ids:
        return {}
    marks = ", ".join("?" * len(ids))
    return {r["id"]: r for r in conn.execute(
        "SELECT rm.id, rm.name, rm.type, rm.heat_capacity, rm.location1_id, sl.temperature_c AS loc_temp, "
        "       sl.name AS loc_name "
        f"FROM raw_material rm LEFT JOIN storage_location sl ON sl.id = rm.location1_id WHERE rm.id IN ({marks})",
        list(ids))}


def capacity(row) -> float:
    if row is None:
        return FALLBACK[1]
    return row["heat_capacity"] if row["heat_capacity"] is not None else default_kind(row["name"], row["type"])[1]


def temperature(row, bakery_c: float) -> tuple[float, str]:
    if row is not None and row["loc_temp"] is not None:
        return float(row["loc_temp"]), row["loc_name"]
    return bakery_c, "Backstube"


def sub_recipe_capacity(conn: sqlite3.Connection, recipe_id: int, depth: int = 0) -> float:
    """Sauerteig/Vorteig: c aus der Zusammensetzung (aktuelle Version, nach Masse gewichtet)."""
    if depth > 4:
        return FALLBACK[1]
    rows = conn.execute(
        "SELECT ri.item_type, ri.raw_material_id, ri.sub_recipe_id, ri.amount_g FROM recipe r "
        "JOIN recipe_item ri ON ri.recipe_version_id = r.current_version_id WHERE r.id = ?", (recipe_id,)).fetchall()
    mats = material_rows(conn, {r["raw_material_id"] for r in rows if r["raw_material_id"]})
    total = weighted = 0.0
    for r in rows:
        if r["amount_g"] <= 0:
            continue
        c = (capacity(mats.get(r["raw_material_id"])) if r["item_type"] == "raw_material"
             else sub_recipe_capacity(conn, r["sub_recipe_id"], depth + 1))
        total += r["amount_g"]
        weighted += r["amount_g"] * c
    return weighted / total if total else FALLBACK[1]
