"""Schema 2 des Kennzeichnungspass-Lesers → Speicherform (docs/kennzeichnungspass-import.md 3.2).

Der Leser beschreibt das PDF, die Übersetzung in Tabellen macht allein Add-on 1 (Leitlinie Michael
21.11.2026). Nichts wird geraten: Was nicht sauber passt, kommt als Grund in ``problems`` zurück,
der Eintrag ist dann nicht übernehmbar (R04-9).
"""

from __future__ import annotations

import hashlib
import json

# Schlüssel des Lesers → Spalte nutrient_code (Migration 0009)
NUTRIENTS = {
    "energie_kj": "energy_kj", "energie_kcal": "energy_kcal", "fett": "fat", "davon_gesaettigt": "saturates",
    "kohlenhydrate": "carbohydrate", "davon_zucker": "sugars", "ballaststoffe": "fibre", "eiweiss": "protein",
    "salz": "salt",
}
NUTRIENT_ORDER = ["energy_kj", "energy_kcal", "fat", "saturates", "carbohydrate", "sugars", "fibre", "protein",
                  "salt"]
NUTRIENT_LABELS = {
    "energy_kj": ("Energie", "kJ"), "energy_kcal": ("Energie", "kcal"), "fat": ("Fett", "g"),
    "saturates": ("davon gesättigte Fettsäuren", "g"), "carbohydrate": ("Kohlenhydrate", "g"),
    "sugars": ("davon Zucker", "g"), "fibre": ("Ballaststoffe", "g"), "protein": ("Eiweiß", "g"),
    "salt": ("Salz", "g"),
}
_UNIT_FACTOR = {"g": 1000, "kJ": 1000, "kcal": 1000, "mg": 1, "µg": 0.001}
_EXPECTED_UNIT = {"energy_kj": {"kJ"}, "energy_kcal": {"kcal"}}

LABEL_FIELDS = ("data_source", "manufacturer_name", "manufacturer_city", "manufacturer_country", "product_no",
                "gtin", "product_name", "valid_from", "ingredients_state", "ingredients_text",
                "allergens_contained_state", "allergens_cross_state", "nutrition_basis", "nutrition_preparation")


def _ingredient_text(entries: list) -> str:
    """Zutatentabelle → ein Text wie „Sultaninen (99,5 %), pflanzliches Öl (0,5 %)“ (M04-17)."""
    parts = []
    for e in entries:
        text = (e.get("name") or "").strip()
        if e.get("anteil_text"):
            text += f" ({e['anteil_text'].strip()})"
        subs = e.get("unterzutaten") or []
        if subs:
            text += f" [{_ingredient_text(subs)}]"
        if text:
            parts.append(text)
    return ", ".join(parts)


def _allergen_rows(liste) -> list[list]:
    """Schema-2-Liste → sortierte Zeilen [code, parent_not_marked]. Ist nur ein Unterallergen angekreuzt,
    steht der Oberbegriff mit Kennzeichen 1 dabei (M04-1: unter dem Oberbegriff gespeichert)."""
    rows = {}
    for e in liste:
        key = e.get("key")
        if not key:
            continue
        rows[key] = 1 if e.get("oberbegriff_nicht_angekreuzt") else 0
        for sub in e.get("unter") or []:
            rows.setdefault(sub, 0)
    return sorted([k, v] for k, v in rows.items())


def from_reader(daten: dict, plausibility: list | None = None) -> tuple[dict | None, list[str]]:
    """Liefert (Speicherform, Gründe). Speicherform ist ``None``, wenn ein Grund vorliegt."""
    problems: list[str] = []
    produkt = daten.get("produkt") or {}
    lm = daten.get("lebensmittel") or {}
    hersteller = daten.get("hersteller") or {}
    dl_id = (produkt.get("datenlink_id") or "").strip()
    if not dl_id:
        problems.append("Keine datenlink-ID im Pass – ohne sie ist keine Zuordnung möglich.")
    source = {"datenlink": "datenlink", "GDSN-XML": "gdsn"}.get(daten.get("datenquelle"))
    if source is None:
        problems.append(f"Unbekannte Datenquelle {daten.get('datenquelle')!r}.")
    numbers = {n.get("typ"): n.get("wert") for n in produkt.get("nummern") or []}

    zut = lm.get("zutaten")
    if zut is None:
        ing_state, ing_text = "none", None
    elif zut.get("struktur") == "PLAINTEXT":
        ing_text = (zut.get("text") or "").strip() or None
        ing_state = "text" if ing_text else "none"
    else:
        ing_text = _ingredient_text(zut.get("eintraege") or []) or None
        ing_state = "text" if ing_text else "none"

    allergens = {}
    states = {}
    for col, key in (("contained", "enthalten"), ("cross", "kreuzkontamination")):
        liste = (lm.get("allergene") or {}).get(key)
        if liste is None:
            states[col], allergens[col] = "none", []
        else:
            states[col], allergens[col] = "known", _allergen_rows(liste)

    nutrients = {}
    basis = prep = None
    nw = lm.get("naehrwerte")
    if nw is not None:
        bezug = nw.get("bezug") or {}
        if bezug.get("wert") != 100 or bezug.get("einheit") not in ("g", "ml"):
            problems.append(f"Nährwerte nicht je 100 g/100 ml ({bezug.get('wert')} {bezug.get('einheit')}).")
        else:
            basis = "100g" if bezug["einheit"] == "g" else "100ml"
        prep = {"UNPREPARED": "unprepared", "PREPARED": "prepared"}.get(nw.get("zustand"))
        for key, v in (nw.get("werte") or {}).items():
            code = NUTRIENTS.get(key)
            if code is None:
                continue
            unit = v.get("einheit")
            if unit not in _UNIT_FACTOR or (code in _EXPECTED_UNIT and unit not in _EXPECTED_UNIT[code]) \
                    or (code not in _EXPECTED_UNIT and unit in ("kJ", "kcal")):
                problems.append(f"Nährwert {key}: Einheit {unit!r} passt nicht.")
                continue
            nutrients[code] = ["value", int(round(float(v["wert"]) * _UNIT_FACTOR[unit])),
                               1 if v.get("kleiner_als") else 0]
        for key in nw.get("nicht_angegeben") or []:
            code = NUTRIENTS.get(key)
            if code:
                nutrients[code] = ["none", None, 0]

    city = " ".join(x for x in (hersteller.get("plz"), hersteller.get("ort")) if x) or None
    label = {
        "datenlink_id": dl_id or None,
        "data_source": source,
        "manufacturer_name": hersteller.get("name"),
        "manufacturer_city": city,
        "manufacturer_country": hersteller.get("land"),
        "product_no": numbers.get("MANUFACTURER"),
        "gtin": numbers.get("GTIN"),
        "product_name": produkt.get("name") or lm.get("bezeichnung"),
        "valid_from": produkt.get("gueltig_ab"),
        "ingredients_state": ing_state,
        "ingredients_text": ing_text,
        "allergens_contained_state": states["contained"],
        "allergens_cross_state": states["cross"],
        "nutrition_basis": basis,
        "nutrition_preparation": prep,
        "allergens": allergens,
        "nutrients": nutrients,
        "plausibility": list(plausibility if plausibility is not None else daten.get("plausibilitaet") or []),
    }
    return (None if problems else label), problems


def comparable(label: dict | None) -> dict | None:
    """Inhalt ohne Datei und Hinweise – Grundlage für „unverändert“ und alt → neu."""
    if label is None:
        return None
    out = {k: label.get(k) for k in LABEL_FIELDS}
    out["datenlink_id"] = label.get("datenlink_id")
    out["allergens"] = {k: sorted(label["allergens"].get(k) or []) for k in ("contained", "cross")}
    out["nutrients"] = {k: list(v) for k, v in sorted(label["nutrients"].items())}
    return out


def fingerprint(label: dict | None) -> str:
    """Prüfsumme des gespeicherten Stands (Änderung zwischen Probelauf und Import erkennen)."""
    data = json.dumps(comparable(label), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()[:16]


def milli_text(milli: int | None) -> str:
    if milli is None:
        return ""
    text = f"{milli / 1000:.3f}".rstrip("0").rstrip(".")
    return text.replace(".", ",")
