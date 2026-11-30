"""Inventur, Teil I1 (Modul 03, docs/strichcode.md 5, VC03-e; Detailkonzept docs/inventur.md, K03-63 bis K03-72).

Ablauf: anlegen (PIN) → zählen (ohne PIN, blind: ohne Buchbestand und ohne Preise) → Vorschau und Abschluss
(PIN) → Export .xlsx. Höchstens eine offene Inventur.

Mengen stehen in derselben Einheit wie ``raw_material.stock_g``: Gramm, bei Hilfs- und Betriebsstoffen
1 Verpackungseinheit = 1000 (Strichcode S1). Preis „je kg“ ist bei Hilfs- und Betriebsstoffen der Preis je
Verpackungseinheit (H-B); Wert = Menge × Preis / 1000 gilt damit für beide Arten.

Zwei Rechnungen je gezähltem Rohstoff (docs/inventur.md 7), beide aus ``stock_movement``; Bezug ist der **letzte**
Zähleintrag des Rohstoffs (Hinweis Claude, docs/strichcode.md 17):

* **Neuer Bestand (wird gebucht)** = gezählt + Bewegungen seit der Zählung bis zum Abschluss (S7).
* **Bestand am Stichtag (für den Wert, K03-64)** = gezählt + Bewegungen zwischen Zählung und Stichtag 24:00
  Ortszeit: vor dem Stichtag gezählt → Bewegungen bis 24:00 dazu (Fortschreibung); danach gezählt →
  Bewegungen seit 24:00 heraus (Rückrechnung). Vorher/nachher entscheidet ``last_movement_id`` (höchste
  Buchungsnummer im Moment der Zählung), auch bei Bewegungen in derselben Sekunde.
"""

from __future__ import annotations

import io
import re
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from ..db import transaction
from ..errors import ConflictError, NotFoundError, ValidationError
from ..raw_materials import stock
from ..raw_materials.models import AID_UNIT, normalize_text

SCOPES = {"stocked": "alle bestandsgeführten", "active": "alle aktiven",
          "interim": "Zwischeninventur (Haken am Rohstoff)"}
STATUS_TEXT = {"open": "offen", "closed": "abgeschlossen", "cancelled": "verworfen"}
ACTION_TEXT = {"set": "gezählt", "start": "gezählt, Bestandsführung beginnt",
               "counted_only": "gezählt, ohne Bestandsführung", "unchanged": "nicht gezählt – Buchbestand",
               "zero": "nicht gezählt – auf 0"}
COUNTED = ("set", "start", "counted_only")
SOURCE = "stocktake"            # Quelle der Inventur-Buchungen in stock_movement
MAX_NAME = 60
NO_LOCATION = "ohne Lagerort"
BACKUP_PREFIX = "pre_stocktake_"
BACKUP_KEEP = 5
BIG_DIFF_PERCENT = 10           # Hervorhebung ab ±10 % oder ±1 Gebinde (K03-69), nur Anzeige
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_UTC = "%Y-%m-%dT%H:%M:%SZ"


# -- Hilfen ----------------------------------------------------------------------------

def date_text(iso: str) -> str:
    """JJJJ-MM-TT → TT.MM.JJJJ."""
    y, m, d = iso.split("-")
    return f"{d}.{m}.{y}"


def value_cents(qty: int | None, price_cents: int | None) -> int | None:
    """Menge (g bzw. VE × 1000) × Preis je kg bzw. VE, kaufmännisch gerundet; negative Mengen zählen 0."""
    if qty is None or price_cents is None:
        return None
    q, r = divmod(max(qty, 0) * price_cents, 1000)
    return q + (1 if r >= 500 else 0)


def cutoff_utc(stichtag: str) -> str:
    """Ende des Stichtags (24:00 Ortszeit des Add-ons, logsetup) als UTC-Zeitstempel wie in ``created_at``."""
    end = datetime.combine(date.fromisoformat(stichtag) + timedelta(days=1), time(0, 0))
    return end.astimezone().astimezone(timezone.utc).strftime(_UTC)


def _int_id(value, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValidationError("Ungültige Auswahl.", field=field)
    return value


def _stocktake(conn, stocktake_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM stocktake WHERE id = ?", (stocktake_id,)).fetchone()
    if row is None:
        raise NotFoundError("Inventur nicht gefunden.", code="not_found")
    return row


def _open_row(conn) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM stocktake WHERE status = 'open'").fetchone()


def _require_open(conn) -> sqlite3.Row:
    row = _open_row(conn)
    if row is None:
        raise ConflictError("Es ist keine Inventur offen.", code="no_open_stocktake")
    return row


def _head(row) -> dict:
    return {"id": row["id"], "name": row["name"], "stichtag": row["stichtag"],
            "stichtag_text": date_text(row["stichtag"]), "scope": row["scope"], "scope_text": SCOPES[row["scope"]],
            "status": row["status"], "status_text": STATUS_TEXT[row["status"]], "created_at": row["created_at"],
            "closed_at": row["closed_at"], "total_value_cents": row["total_value_cents"],
            "missing_price_count": row["missing_price_count"], "note": row["note"]}


def _last_movement_id(conn) -> int:
    return conn.execute("SELECT coalesce(max(id), 0) FROM stock_movement").fetchone()[0]


# -- Anlegen, Liste, Verwerfen ----------------------------------------------------------

def list_stocktakes(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT s.*, (SELECT count(*) FROM stocktake_count c WHERE c.stocktake_id = s.id) AS counts "
                        "FROM stocktake s ORDER BY s.id DESC").fetchall()
    return [dict(_head(r), counts=r["counts"]) for r in rows]


def create(conn: sqlite3.Connection, payload: dict) -> dict:
    """Inventur anlegen (PIN im Router): Stichtag, Bezeichnung, Umfang (bestandsgeführt / aktiv / Zwischeninventur)."""
    name = payload.get("name")
    name = normalize_text(name) if isinstance(name, str) else ""
    if not name or len(name) > MAX_NAME:
        raise ValidationError(f"Bitte eine Bezeichnung angeben (höchstens {MAX_NAME} Zeichen), "
                              "z. B. „Jahresinventur 2026“.", field="name")
    day = payload.get("stichtag") or date.today().isoformat()
    if not isinstance(day, str) or not _DATE.match(day):
        raise ValidationError("Stichtag im Format JJJJ-MM-TT.", field="stichtag")
    try:
        date.fromisoformat(day)
    except ValueError:
        raise ValidationError("Ungültiger Stichtag.", field="stichtag") from None
    scope = payload.get("scope") or "stocked"
    if scope not in SCOPES:
        raise ValidationError("Umfang: alle bestandsgeführten, alle aktiven oder Zwischeninventur.", field="scope")
    note = stock._note(payload.get("note"))
    with transaction(conn):
        if _open_row(conn) is not None:
            raise ConflictError("Es ist schon eine Inventur offen – erst abschließen oder verwerfen.",
                                code="stocktake_open")
        if scope == "interim" and not conn.execute(
                "SELECT 1 FROM raw_material WHERE archived = 0 AND interim_stocktake = 1").fetchone():
            raise ConflictError("Kein Rohstoff hat den Haken „Zwischeninventur“ – erst am Rohstoff setzen "
                                "(Rohstoffseite oder Sammelaktion).", field="scope", code="no_interim")
        new_id = conn.execute("INSERT INTO stocktake (name, stichtag, scope, note) VALUES (?, ?, ?, ?)",
                              (name, day, scope, note)).lastrowid
    return _head(_stocktake(conn, new_id))


def cancel(conn: sqlite3.Connection, stocktake_id: int) -> dict:
    """Offene Inventur verwerfen (PIN): bucht nichts, Zähleinträge bleiben zur Ansicht."""
    with transaction(conn):
        row = _stocktake(conn, stocktake_id)
        if row["status"] != "open":
            raise ConflictError("Nur eine offene Inventur kann verworfen werden.", code="not_open")
        conn.execute("UPDATE stocktake SET status = 'cancelled', closed_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') "
                     "WHERE id = ?", (stocktake_id,))
    return _head(_stocktake(conn, stocktake_id))


# -- Rohstoffe im Umfang ------------------------------------------------------------------

_ITEM_SQL = (
    "SELECT r.id, r.number, r.name, r.display_name, r.type, r.archived, r.stock_g, r.unit_size_g, r.unit_label, "
    "r.delivery_pack_g, r.delivery_pack_label, r.price_cents_per_kg, r.location1_id, r.location1_label, r.is_deposit, "
    "r.location2_id, r.location2_label, r.interim_stocktake, l1.name AS location1_name, l1.sort AS location1_sort, "
    "l2.name AS location2_name, l2.sort AS location2_sort "
    "FROM raw_material r LEFT JOIN storage_location l1 ON l1.id = r.location1_id "
    "LEFT JOIN storage_location l2 ON l2.id = r.location2_id ")


def _items(conn, st) -> list[sqlite3.Row]:
    """Rohstoffe im Umfang der Inventur plus alle, die schon gezählt wurden (auch außerhalb des Umfangs).

    * ``stocked``: aktive mit Bestandsführung; ``active``: alle aktiven; ``interim``: aktive mit Haken
      „Zwischeninventur“ (K03-66). Hilfs- und Betriebsstoffe und Handelsware einschließlich.
    * Archivierte mit Bestand ≠ 0 kommen dazu (K03-70) – nicht zählbar, beim Abschluss vorgewählt „auf 0“;
      bei der Zwischeninventur nur mit Haken.
    """
    return conn.execute(
        _ITEM_SQL + "WHERE (r.stock_ref_id IS NULL AND r.archived = 0 AND (? = 'active' "
        "OR (? = 'stocked' AND r.stock_g IS NOT NULL) OR (? = 'interim' AND r.interim_stocktake = 1))) "
        "OR (r.stock_ref_id IS NULL AND r.archived = 1 AND r.stock_g IS NOT NULL AND r.stock_g <> 0 "
        "AND (? <> 'interim' OR r.interim_stocktake = 1)) "
        "OR r.id IN (SELECT raw_material_id FROM stocktake_count WHERE stocktake_id = ?) ORDER BY r.number",
        (st["scope"],) * 4 + (st["id"],)).fetchall()


def _locations_of(r) -> list[dict]:
    out = []
    for n in (1, 2):
        if r[f"location{n}_id"] is not None:
            out.append({"id": r[f"location{n}_id"], "name": r[f"location{n}_name"], "label": r[f"location{n}_label"],
                        "sort": r[f"location{n}_sort"]})
    return out


def _location_text(locs: list[dict]) -> str:
    return ", ".join(loc["name"] + (f" ({loc['label']})" if loc["label"] else "") for loc in locs)


def _counts(conn, stocktake_id: int) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {}
    for c in conn.execute("SELECT c.id, c.raw_material_id, c.location_id, l.name AS location_name, c.qty, "
                          "c.book_at_count, c.last_movement_id, c.source, c.device_id, c.created_at "
                          "FROM stocktake_count c LEFT JOIN storage_location l ON l.id = c.location_id "
                          "WHERE c.stocktake_id = ? ORDER BY c.id", (stocktake_id,)):
        out.setdefault(c["raw_material_id"], []).append(dict(c))
    return out


def _done(locs: list[dict], counts: list[dict]) -> bool:
    """Gezählt erst, wenn an allen Lagerorten des Rohstoffs gezählt wurde (Abschnitt 5.3); ohne Lagerort: ein Eintrag."""
    if not counts:
        return False
    if not locs:
        return True
    seen = {c["location_id"] for c in counts}
    return all(loc["id"] in seen for loc in locs)


# -- Zählen (ohne PIN, blind) --------------------------------------------------------------

def _view_item(r, mine: list[dict]) -> dict:
    locs = _locations_of(r)
    pack_g, pack_label = stock.pack_of(r)
    return {
        "id": r["id"], "number": r["number"], "name": r["name"], "display_name": r["display_name"],
        "type": r["type"], "archived": bool(r["archived"]), "pack_g": pack_g, "pack_label": pack_label,
        "unit_label": r["unit_label"], "locations": [{k: v for k, v in loc.items() if k != "sort"} for loc in locs],
        "counts": [{k: c[k] for k in ("id", "location_id", "location_name", "qty", "source", "device_id",
                                      "created_at")} for c in mine],
        "counted": sum(c["qty"] for c in mine) if mine else None,
        "counted_locations": sorted({c["location_id"] for c in mine}, key=lambda x: (x is None, x or 0)),
        "done": _done(locs, mine)}


def open_view(conn: sqlite3.Connection) -> dict:
    """Zählliste der offenen Inventur – ohne Buchbestand und ohne Preise (blind zählen). Archivierte (K03-70)
    sind nicht zählbar und fehlen hier; sie erscheinen nur in der Vorschau."""
    st = _open_row(conn)
    if st is None:
        return {"stocktake": None}
    counts = _counts(conn, st["id"])
    items = [_view_item(r, counts.get(r["id"], [])) for r in _items(conn, st) if not r["archived"]]
    used = {loc["id"] for it in items for loc in it["locations"]} | \
        {c["location_id"] for it in items for c in it["counts"] if c["location_id"] is not None}
    locations = [dict(loc, open=sum(1 for it in items if any(x["id"] == loc["id"] for x in it["locations"])
                                    and loc["id"] not in it["counted_locations"]),
                      total=sum(1 for it in items if any(x["id"] == loc["id"] for x in it["locations"])))
                 for loc in _all_locations(conn) if loc["id"] in used or not loc["archived"]]
    no_loc_open = sum(1 for it in items if not it["locations"] and not it["counts"])
    return {"stocktake": _head(st), "items": items, "locations": locations,
            "without_location_open": no_loc_open,
            "without_location_total": sum(1 for it in items if not it["locations"]), "total": len(items),
            "open": sum(1 for it in items if not it["done"])}


def _all_locations(conn) -> list[dict]:
    return [dict(r, archived=bool(r["archived"])) for r in
            conn.execute("SELECT id, name, code, sort, archived FROM storage_location ORDER BY sort, name")]


def _location(conn, value) -> int | None:
    if value is None or value == "":
        return None
    loc_id = _int_id(value, "location_id")
    if not conn.execute("SELECT 1 FROM storage_location WHERE id = ?", (loc_id,)).fetchone():
        raise ValidationError("Lagerort unbekannt.", field="location_id")
    return loc_id


def _count_qty(row, payload: dict) -> int:
    """Menge eines Zähleintrags: ``packs`` (+ ``rest_kg``) wie „3 Sack + 12,5 kg“ (O-5) oder ``amount_kg``.
    Bei Hilfs- und Betriebsstoffen zählt ``packs`` in Verpackungseinheiten, ``amount_kg`` ebenso (1 = 1 VE)."""
    aid = row["type"] in ("aid", "goods")          # Handelsware zählt in Stück wie die VE (K03-72, H1)
    if "packs" in payload and payload.get("packs") not in (None, ""):
        packs = stock._packs(payload.get("packs"), allow_zero=True)
        pack_g = AID_UNIT if aid else stock.pack_of(row)[0]
        if packs and pack_g is None:
            raise ConflictError("Für diesen Rohstoff ist kein Gebinde hinterlegt – Menge in kg eingeben.",
                                code="pack_missing")
        rest = 0 if aid else (stock.parse_kg(payload.get("rest_kg"), "rest_kg", allow_empty=True,
                                             allow_negative=False) or 0)
        return packs * (pack_g or 0) + rest
    qty = stock.parse_kg(payload.get("amount_kg"), "amount_kg", allow_empty=False, allow_negative=False)
    return qty


def add_count(conn: sqlite3.Connection, payload: dict) -> dict:
    """Zähleintrag (ohne PIN, K03-59). „0“ ist erlaubt (an diesem Ort liegt nichts).

    Erneut zählen derselben Position (Rohstoff + Ort) von Hand (K03-67): ohne ``mode`` Rückfrage
    (409 ``already_counted``); ``mode = "add"`` zählt dazu (z. B. zweites Regal), ``"replace"`` ersetzt die
    bisherigen Einträge dieser Position von allen Geräten (verzählt). Ein Scan zählt immer dazu (+1 Gebinde)."""
    rm_id = _int_id(payload.get("raw_material_id"), "raw_material_id")
    source = "scan" if payload.get("source") == "scan" else "hand"
    mode = payload.get("mode")
    if mode not in (None, "add", "replace"):
        raise ValidationError("Ungültige Wahl: dazuzählen oder ersetzen.", field="mode")
    device = stock._device(payload.get("device_id"), required=False)
    with transaction(conn):
        st = _require_open(conn)
        row = conn.execute(_ITEM_SQL + "WHERE r.id = ?", (rm_id,)).fetchone()
        if row is None:
            raise NotFoundError("Rohstoff nicht gefunden.", code="not_found")
        if row["archived"]:
            raise ConflictError(f"„{row['name']}“ ist archiviert – nicht zählen.", code="archived")
        loc_id = _location(conn, payload.get("location_id"))
        qty = _count_qty(row, payload)
        here = conn.execute("SELECT id, qty FROM stocktake_count WHERE stocktake_id = ? AND raw_material_id = ? "
                            "AND location_id IS ?", (st["id"], rm_id, loc_id)).fetchall()
        if here and source == "hand" and mode is None:
            raise ConflictError(f"„{row['name']}“ ist hier schon gezählt. Dazuzählen oder die bisherige Zählung "
                                "ersetzen?", code="already_counted", entries=len(here),
                                counted=sum(h["qty"] for h in here))
        if here and mode == "replace":
            conn.execute("DELETE FROM stocktake_count WHERE stocktake_id = ? AND raw_material_id = ? "
                         "AND location_id IS ?", (st["id"], rm_id, loc_id))
        new_id = conn.execute(
            "INSERT INTO stocktake_count (stocktake_id, raw_material_id, location_id, qty, book_at_count, "
            "last_movement_id, source, device_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (st["id"], rm_id, loc_id, qty, row["stock_g"], _last_movement_id(conn), source, device)).lastrowid
    return _count_result(conn, new_id, rm_id)


def _count_result(conn, count_id: int | None, rm_id: int) -> dict:
    view = open_view(conn)
    item = next((it for it in view.get("items", []) if it["id"] == rm_id), None)
    return {"count_id": count_id, "item": item, "open": view.get("open"), "total": view.get("total")}


def delete_count(conn: sqlite3.Connection, count_id: int) -> dict:
    """Zähleintrag löschen, solange die Inventur offen ist (Abschnitt 5.3; auch „Rückgängig“ beim Scannen)."""
    with transaction(conn):
        row = conn.execute("SELECT c.raw_material_id, s.status FROM stocktake_count c JOIN stocktake s "
                           "ON s.id = c.stocktake_id WHERE c.id = ?", (count_id,)).fetchone()
        if row is None:
            raise NotFoundError("Zähleintrag nicht gefunden.", code="not_found")
        if row["status"] != "open":
            raise ConflictError("Die Inventur ist nicht mehr offen.", code="not_open")
        conn.execute("DELETE FROM stocktake_count WHERE id = ?", (count_id,))
    return _count_result(conn, None, row["raw_material_id"])


def location_done(conn: sqlite3.Connection, payload: dict) -> dict:
    """„Ort fertig“ (O-4): für die gewählten, hier noch nicht gezählten Einträge je eine „0“ buchen."""
    ids = payload.get("raw_material_ids")
    if not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        raise ValidationError("Ungültige Auswahl.", field="raw_material_ids")
    device = stock._device(payload.get("device_id"), required=False)
    with transaction(conn):
        st = _require_open(conn)
        loc_id = _location(conn, payload.get("location_id"))
        mark = _last_movement_id(conn)
        done = 0
        for rm_id in dict.fromkeys(ids):
            row = conn.execute("SELECT id, archived, stock_g FROM raw_material WHERE id = ?", (rm_id,)).fetchone()
            if row is None or row["archived"]:
                continue
            if conn.execute("SELECT 1 FROM stocktake_count WHERE stocktake_id = ? AND raw_material_id = ? "
                            "AND location_id IS ?", (st["id"], rm_id, loc_id)).fetchone():
                continue                                  # hier schon gezählt
            conn.execute("INSERT INTO stocktake_count (stocktake_id, raw_material_id, location_id, qty, book_at_count, "
                         "last_movement_id, source, device_id) VALUES (?, ?, ?, 0, ?, ?, 'hand', ?)",
                         (st["id"], rm_id, loc_id, row["stock_g"], mark, device))
            done += 1
    view = open_view(conn)
    return {"zeroed": done, "open": view["open"], "total": view["total"]}


# -- Vorschau und Abschluss (PIN) ------------------------------------------------------------

def _since(book_at_count: int | None, book_now: int | None) -> int:
    """Bewegungen seit der Zählung. Führung erst nach der Zählung begonnen: alles zählt; beendet: nichts."""
    if book_now is None:
        return 0
    if book_at_count is None:
        return book_now
    return book_now - book_at_count


def _sum_delta(conn, rm_id: int, where: str, params: tuple) -> int:
    return conn.execute("SELECT coalesce(sum(delta_g), 0) FROM stock_movement WHERE raw_material_id = ? AND " + where,
                        (rm_id, *params)).fetchone()[0]


def _at_cutoff_counted(conn, rm_id: int, counted: int, ref: dict, cutoff: str) -> int:
    """Bestand am Stichtag aus der Zählung (K03-64, docs/inventur.md 7). ``ref`` = letzter Zähleintrag."""
    before = ref["created_at"] < cutoff
    mark = ref.get("last_movement_id")
    if mark is not None:                                # eindeutig über die Buchungsnummer
        if before:
            return counted + _sum_delta(conn, rm_id, "id > ? AND created_at < ?", (mark, cutoff))
        return counted - _sum_delta(conn, rm_id, "id <= ? AND created_at >= ?", (mark, cutoff))
    # Einträge aus 0.10.35 bis 0.10.51 ohne Buchungsnummer: über die Zeit (Sekunde der Zählung zählt „vorher“)
    if before:
        return counted + _sum_delta(conn, rm_id, "created_at > ? AND created_at < ?", (ref["created_at"], cutoff))
    return counted - _sum_delta(conn, rm_id, "created_at <= ? AND created_at >= ?", (ref["created_at"], cutoff))


def _at_cutoff_book(conn, rm_id: int, book_now: int | None, cutoff: str) -> int | None:
    """Buchbestand am Stichtag (ungezählt „unverändert“): heute − Bewegungen seit 24:00 (vor dem Stichtag: heute)."""
    if book_now is None:
        return None
    return book_now - _sum_delta(conn, rm_id, "created_at >= ?", (cutoff,))


def _big_diff(diff: int | None, book: int | None, pack_g: int | None, aid: bool) -> bool:
    """Hervorhebung ab ±10 % des Buchbestands oder ±1 Gebinde (K03-69); nur Anzeige, keine Sperre."""
    if not diff:
        return False
    if not book or abs(diff) * 100 >= BIG_DIFF_PERCENT * abs(book):
        return True
    one = AID_UNIT if aid else pack_g
    return bool(one) and abs(diff) >= one


def _hints(r, locs: list[dict], mine: list[dict], book_now, scope: str = "stocked") -> list[str]:
    """Hinweise der Vorschau (docs/inventur.md 6)."""
    out = []
    own = {loc["id"] for loc in locs}
    if own and any(c["location_id"] is not None and c["location_id"] not in own for c in mine):
        out.append("an fremdem Ort gezählt")           # ohne Stammlagerort gibt es keinen „fremden“ Ort
    if book_now is not None and book_now < 0:
        out.append("Buchbestand negativ")
    per_place: dict = {}
    for c in mine:
        per_place.setdefault(c["location_id"], set()).add(c["device_id"] or "?")
    if any(len(devs) > 1 for devs in per_place.values()):
        out.append("zwei Geräte am selben Ort")
    if mine and not _done(locs, mine):
        out.append("nicht an allen Orten gezählt")
    if mine and book_now is None:
        out.append("ohne Bestandsführung")
    if r["archived"]:
        out.append("archiviert")
    elif mine and scope == "interim" and not r["interim_stocktake"]:
        out.append("außerhalb des Umfangs gezählt – wird beim Abschluss mitgebucht")
    return out


def _compute(conn, st, zero_ids: set[int], keep_ids: set[int] = frozenset(),
             no_start_ids: set[int] = frozenset()) -> list[dict]:
    """Vorschau je Rohstoff. Wahl beim Abschluss (docs/inventur.md 6):
    ungezählt „unverändert“ (Vorgabe) oder „auf 0“ (``zero_ids``, K03-57); archivierte mit Bestand
    „auf 0“ (Vorgabe) oder „unverändert“ (``keep_ids``, K03-70); gezählt ohne Bestandsführung „Bestand ab jetzt
    führen“ (Vorgabe) oder nicht (``no_start_ids``, K03-68)."""
    counts = _counts(conn, st["id"])
    cutoff = cutoff_utc(st["stichtag"])
    lines = []
    for r in _items(conn, st):
        locs = _locations_of(r)
        mine = counts.get(r["id"], [])
        pack_g, pack_label = stock.pack_of(r)
        aid = r["type"] in ("aid", "goods")
        book_now = r["stock_g"]
        if mine:
            counted = sum(c["qty"] for c in mine)
            since = _since(mine[-1]["book_at_count"], book_now)
            at_cutoff = _at_cutoff_counted(conn, r["id"], counted, mine[-1], cutoff)
            if book_now is None and r["id"] in no_start_ids:
                action, after = "counted_only", None
            else:
                action, after = ("start" if book_now is None else "set"), counted + since
        else:
            counted, since = None, 0
            zero = (r["id"] not in keep_ids) if r["archived"] else (r["id"] in zero_ids)
            if zero:
                action, after, at_cutoff = "zero", 0, 0
            else:
                action, after = "unchanged", book_now
                at_cutoff = _at_cutoff_book(conn, r["id"], book_now, cutoff)
        value_qty = None if at_cutoff is None else max(at_cutoff, 0)
        price = r["price_cents_per_kg"]
        value = value_cents(value_qty, price)
        diff = None if after is None or book_now is None else after - book_now
        lines.append({
            "raw_material_id": r["id"], "number": r["number"], "name": r["name"], "type": r["type"],
            "is_deposit": bool(r["is_deposit"]), "archived": bool(r["archived"]),
            "pack_g": pack_g, "pack_label": pack_label, "unit_label": r["unit_label"],
            "locations": _location_text(locs), "counted": counted, "done": _done(locs, mine),
            "count_entries": len(mine), "action": action, "action_text": ACTION_TEXT[action],
            "book_before": book_now, "since_count": since, "stock_after": after, "stock_at_cutoff": at_cutoff,
            "diff": diff, "big_diff": counted is not None and _big_diff(diff, book_now, pack_g, aid),
            "value_qty": value_qty, "price_cents": price, "value_cents": value,
            "missing_price": price is None and bool(value_qty), "hints": _hints(r, locs, mine, book_now, st["scope"])})
    return lines


def _totals(lines: list[dict]) -> dict:
    out = {"materials_cents": 0, "aids_cents": 0, "goods_cents": 0, "deposit_cents": 0, "missing_price_count": 0,
           "counted": 0, "uncounted": 0, "incomplete": 0, "big_diff": 0, "archived": 0, "without_tracking": 0}
    for ln in lines:
        key = _section(ln)
        out[key] += ln["value_cents"] or 0
        out["missing_price_count"] += 1 if ln["missing_price"] else 0
        out["big_diff"] += 1 if ln.get("big_diff") else 0
        if ln["counted"] is None:
            if ln.get("archived"):
                out["archived"] += 1
            else:
                out["uncounted"] += 1
        else:
            out["counted"] += 1
            out["incomplete"] += 0 if ln["done"] else 1
            out["without_tracking"] += 1 if ln["action"] in ("start", "counted_only") else 0
    out["total_cents"] = out["materials_cents"] + out["aids_cents"] + out["goods_cents"] + out["deposit_cents"]
    return out


# Reihenfolge und Zwischensummen: Rohstoffe, Hilfs- und Betriebsstoffe, Handelsware, Pfand (Leergut, K03-88)
SECTIONS = (("materials_cents", "Rohstoffe"), ("aids_cents", "Hilfs- und Betriebsstoffe"),
            ("goods_cents", "Handelsware"), ("deposit_cents", "Pfand (Leergut)"))
_ORDER = {k: i for i, (k, _) in enumerate(SECTIONS)}


def _section(ln) -> str:
    if ln["type"] == "goods":
        return "deposit_cents" if ln.get("is_deposit") else "goods_cents"
    return "aids_cents" if ln["type"] == "aid" else "materials_cents"


def _sort_key(ln) -> tuple:
    return (_ORDER[_section(ln)], ln["number"])


def _id_set(value, field: str, text: str) -> set[int]:
    if value is None:
        return set()
    if not isinstance(value, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in value):
        raise ValidationError(f"Ungültige Auswahl „{text}“.", field=field)
    return set(value)


def _zero_ids(value) -> set[int]:
    return _id_set(value, "zero_ids", "auf 0")


def _choices(payload_or_args: dict) -> tuple[set[int], set[int], set[int]]:
    return (_zero_ids(payload_or_args.get("zero_ids")),
            _id_set(payload_or_args.get("keep_ids"), "keep_ids", "unverändert lassen"),
            _id_set(payload_or_args.get("no_start_ids"), "no_start_ids", "ohne Bestandsführung"))


def _stored_lines(conn, stocktake_id: int) -> list[dict]:
    rows = conn.execute("SELECT l.*, r.archived FROM stocktake_line l JOIN raw_material r ON r.id = l.raw_material_id "
                        "WHERE l.stocktake_id = ? ORDER BY l.number", (stocktake_id,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["is_deposit"] = bool(r["is_deposit"])
        d["archived"] = bool(r["archived"])
        d["diff"] = None if r["stock_after"] is None or r["book_before"] is None else r["stock_after"] - r["book_before"]
        d["big_diff"] = r["counted"] is not None and _big_diff(d["diff"], r["book_before"], r["pack_g"],
                                                               r["type"] in ("aid", "goods"))
        d["missing_price"] = r["price_cents"] is None and bool(r["value_qty"])
        d["done"] = r["counted"] is not None
        d["action_text"] = ACTION_TEXT[r["action"]]
        d["hints"] = []
        out.append(d)
    out.sort(key=_sort_key)
    return out


def detail(conn: sqlite3.Connection, stocktake_id: int, zero_ids=None, keep_ids=None, no_start_ids=None) -> dict:
    """Vorschau (offen) bzw. festgeschriebenes Ergebnis (abgeschlossen); mit PIN – zeigt Buchbestand und Wert."""
    st = _stocktake(conn, stocktake_id)
    if st["status"] == "closed":
        lines = _stored_lines(conn, stocktake_id)
    elif st["status"] == "open":
        lines = _compute(conn, st, *_choices({"zero_ids": zero_ids, "keep_ids": keep_ids,
                                              "no_start_ids": no_start_ids}))
        lines.sort(key=_sort_key)
    else:
        lines = []
    return {"stocktake": _head(st), "cutoff_utc": cutoff_utc(st["stichtag"]), "lines": lines,
            "totals": _totals(lines)}


def _backup(conn) -> str | None:
    """Sicherungskopie vor dem Abschluss wie vor Migrationen (docs/inventur.md 6); die letzten 5 bleiben."""
    from ..db.migrate import backup_database, prune_backups

    db_file = next((r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main"), "")
    if not db_file:
        return None                                   # Datenbank im Arbeitsspeicher (Tests)
    folder = Path(db_file).parent / "backups"
    target = backup_database(conn, folder, BACKUP_PREFIX.rstrip("_"))
    prune_backups(folder, keep=BACKUP_KEEP, prefix=BACKUP_PREFIX)
    return str(target)


def close(conn: sqlite3.Connection, stocktake_id: int, payload: dict) -> dict:
    """Abschluss (PIN): je Rohstoff eine Inventur-Buchung „Inventur <Stichtag>“ in einer Transaktion;
    ungezählte bleiben unverändert oder gehen einzeln auf 0 (K03-57); Preis, Wert und Bestand am Stichtag werden
    gespeichert (K03-58, K03-64). Vorher eine Sicherungskopie der Datenbank."""
    if payload.get("confirm") is not True:
        raise ValidationError("Bitte den Abschluss bestätigen.", field="confirm", code="confirm_required")
    choices = _choices(payload)
    st = _stocktake(conn, stocktake_id)
    if st["status"] != "open":
        raise ConflictError("Die Inventur ist nicht offen.", code="not_open")
    backup = _backup(conn)
    with transaction(conn):
        st = _stocktake(conn, stocktake_id)
        if st["status"] != "open":
            raise ConflictError("Die Inventur ist nicht offen.", code="not_open")
        lines = _compute(conn, st, *choices)
        note = f"Inventur {date_text(st['stichtag'])}"
        for ln in lines:
            movement_id = None
            book = ln["action"] in ("set", "start") or (ln["action"] == "zero" and ln["book_before"] != 0)
            if book:
                text = note
                if ln["type"] == "goods" and (ln["diff"] or 0) < 0:
                    text += " · Schwund laut Inventur"           # docs/handelsware.md 6
                movement_id = stock._book(conn, ln["raw_material_id"], "inventory", ln["book_before"],
                                          ln["stock_after"], source=SOURCE, note=text, stocktake_id=stocktake_id)
            conn.execute(
                "INSERT INTO stocktake_line (stocktake_id, raw_material_id, counted, action, book_before, stock_after, "
                "since_count, value_qty, price_cents, value_cents, stock_movement_id, number, name, type, pack_g, "
                "pack_label, locations, is_deposit, stock_at_cutoff) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (stocktake_id, ln["raw_material_id"], ln["counted"], ln["action"], ln["book_before"],
                 ln["stock_after"], ln["since_count"], ln["value_qty"], ln["price_cents"], ln["value_cents"],
                 movement_id, ln["number"], ln["name"], ln["type"], ln["pack_g"],
                 ln["unit_label"] if ln["type"] in ("aid", "goods") else ln["pack_label"], ln["locations"] or None,
                 1 if ln["is_deposit"] else 0, ln["stock_at_cutoff"]))
        totals = _totals(lines)
        conn.execute("UPDATE stocktake SET status = 'closed', closed_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), "
                     "total_value_cents = ?, missing_price_count = ? WHERE id = ?",
                     (totals["total_cents"], totals["missing_price_count"], stocktake_id))
    return dict(detail(conn, stocktake_id), backup_file=backup)


# -- Zählliste zum Drucken (blind) ---------------------------------------------------------------

def countlist(conn: sqlite3.Connection, stocktake_id: int) -> dict:
    """Nach Lagerort sortiert: Nr., Name, Gebinde, leere Spalte „gezählt“ – ohne Preise und Buchbestand.
    Ein Rohstoff mit zwei Lagerorten steht an beiden Orten; ohne Lagerort am Ende."""
    st = _stocktake(conn, stocktake_id)
    if st["status"] != "open":
        raise ConflictError("Eine Zählliste gibt es nur für die offene Inventur.", code="not_open")
    groups: dict = {}
    for r in _items(conn, st):
        if r["archived"]:
            continue
        pack_g, pack_label = stock.pack_of(r)
        if r["type"] in ("aid", "goods"):
            pack = r["unit_label"] or ("Stück" if r["type"] == "goods" else "VE")
        elif pack_g:
            pack = f"{pack_label} = {stock.kg_text(pack_g)} kg"
        else:
            pack = "kg"
        entry = {"number": r["number"], "name": r["name"], "pack": pack, "aid": r["type"] in ("aid", "goods"),
                 "has_pack": bool(pack_g) and r["type"] not in ("aid", "goods")}
        locs = _locations_of(r)
        if not locs:
            groups.setdefault((1, 0, NO_LOCATION), []).append(dict(entry, label=None))
        for loc in locs:
            groups.setdefault((0, loc["sort"], loc["name"]), []).append(dict(entry, label=loc["label"]))
    out = [{"location": key[2], "items": sorted(items, key=lambda i: i["number"])}
           for key, items in sorted(groups.items())]
    return {"stocktake": _head(st), "groups": out}


def countlist_xlsx(conn: sqlite3.Connection, stocktake_id: int) -> tuple[bytes, str]:
    """Zählliste als .xlsx (K03-65): je Lagerort ein Abschnitt mit Seitenumbruch; Spalten Nr., Name, Gebinde,
    Beschriftung am Ort, leer „volle Gebinde“ und „Rest kg“ (bei Hilfs- und Betriebsstoffen/Handelsware „Anzahl“)."""
    from openpyxl import Workbook
    from openpyxl.styles import Border, Font, PatternFill, Side
    from openpyxl.worksheet.pagebreak import Break

    data = countlist(conn, stocktake_id)
    st = data["stocktake"]
    wb = Workbook()
    ws = wb.active
    ws.title = "Zählliste"
    bold = Font(bold=True)
    grey = PatternFill("solid", fgColor="EEEEEE")
    thin = Side(style="thin", color="999999")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    ws.oddHeader.center.text = f"Zählliste {st['name']} – Stichtag {st['stichtag_text']}"
    ws.oddFooter.right.text = "Seite &P von &N"
    first = True
    for group in data["groups"]:
        if not first:
            ws.row_breaks.append(Break(id=ws.max_row))
        first = False
        ws.append([f"{st['name']} – Stichtag {st['stichtag_text']}"])
        ws.cell(row=ws.max_row, column=1).font = Font(size=9, italic=True)
        ws.append([group["location"]])
        ws.cell(row=ws.max_row, column=1).font = Font(bold=True, size=14)
        ws.append(["Nr.", "Name", "Gebinde", "Am Ort", "volle Gebinde / Anzahl", "Rest kg"])
        for c in ws[ws.max_row]:
            c.font = bold
            c.fill = grey
            c.border = box
        for it in group["items"]:
            ws.append([it["number"], it["name"], it["pack"], it["label"] or "", "", "–" if it["aid"] else ""])
            r = ws.max_row
            for col in range(1, 7):
                ws.cell(row=r, column=col).border = box
            ws.row_dimensions[r].height = 22
        ws.append([])
    if not data["groups"]:
        ws.append(["Keine Positionen im Umfang dieser Inventur."])
    for col, width in zip("ABCDEF", (7, 38, 20, 14, 20, 12)):
        ws.column_dimensions[col].width = width
    ws.page_setup.orientation = "portrait"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_options.gridLines = False
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), f"Zaehlliste_{st['stichtag']}_{_safe(st['name'])}.xlsx"


# -- Export .xlsx (docs/inventur.md 8) --------------------------------------------------------------

def _unit(ln) -> str:
    if ln["type"] in ("aid", "goods"):
        return ln["pack_label"] or ("Stück" if ln["type"] == "goods" else "VE")
    return "kg"


def _num(ln, qty: int | None) -> float | None:
    if qty is None:
        return None
    return qty / AID_UNIT if ln["type"] in ("aid", "goods") else qty / 1000


def _pack_cell(ln) -> str:
    """Gezählte Menge in Gebinden: „3 Sack + 12,5 kg“ (O-5); ungezählt: Gebindegröße."""
    if ln["type"] in ("aid", "goods") or not ln["pack_g"]:
        return ""
    if ln["counted"] is None:
        return f"{ln['pack_label']} = {stock.kg_text(ln['pack_g'])} kg"
    packs, rest = divmod(ln["counted"], ln["pack_g"])
    if not packs:
        return ""
    return f"{packs} {ln['pack_label']}" + (f" + {stock.kg_text(rest)} kg" if rest else "")


def _local(utc_text: str | None) -> str:
    """Zeitstempel (UTC wie gespeichert) → Ortszeit „TT.MM.JJJJ HH:MM“ (Zeitzone vom Add-on, logsetup)."""
    if not utc_text:
        return ""
    when = datetime.strptime(utc_text, _UTC).replace(tzinfo=timezone.utc).astimezone()
    return when.strftime("%d.%m.%Y %H:%M")


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_") or "Inventur"


def export_xlsx(conn: sqlite3.Connection, stocktake_id: int) -> tuple[bytes, str]:
    """Blätter „Inventur“ (Menge und Wert am Stichtag), „Differenzen“, „Zählungen“ und „ohne Preis“."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    st = _stocktake(conn, stocktake_id)
    if st["status"] != "closed":
        raise ConflictError("Export erst nach dem Abschluss (Preis und Wert stehen dann fest).", code="not_closed")
    lines = _stored_lines(conn, stocktake_id)
    totals = _totals(lines)
    euro = '#,##0.00 "€"'
    bold = Font(bold=True)
    grey = PatternFill("solid", fgColor="EEEEEE")
    yellow = PatternFill("solid", fgColor="FFF3CD")
    orange = PatternFill("solid", fgColor="FFE0B2")

    def header(ws, cols):
        ws.append(cols)
        for c in ws[ws.max_row]:
            c.font = bold
            c.fill = grey

    wb = Workbook()
    ws = wb.active
    ws.title = "Inventur"
    ws.append([st["name"]])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append(["Stichtag", date_text(st["stichtag"]), "", "Abgeschlossen", _local(st["closed_at"])])
    ws.append(["Umfang", SCOPES[st["scope"]], "", "Menge und Wert", "zum Stichtag 24:00"])
    head = ["Nr.", "Name", "Lagerort(e)", "Menge am Stichtag", "Einheit", "Gebinde (gezählt)", "Preis €", "je",
            "Wert €", "Hinweis"]
    header(ws, head)

    def section(title: str, rows: list[dict], subtotal: int, label: str) -> None:
        ws.append([title])
        ws.cell(row=ws.max_row, column=1).font = bold
        for ln in rows:
            hint = []
            if ln["counted"] is None:
                hint.append(ACTION_TEXT[ln["action"]])
            elif ln["action"] == "counted_only":
                hint.append("ohne Bestandsführung")
            if ln["missing_price"]:
                hint.append("ohne Preis")
            ws.append([ln["number"], ln["name"], ln["locations"] or "", _num(ln, ln["value_qty"]), _unit(ln),
                       _pack_cell(ln), None if ln["price_cents"] is None else ln["price_cents"] / 100,
                       _unit(ln), None if ln["value_cents"] is None else ln["value_cents"] / 100, ", ".join(hint)])
            r = ws.max_row
            ws.cell(row=r, column=4).number_format = "#,##0.###" if ln["type"] in ("aid", "goods") else "#,##0.000"
            ws.cell(row=r, column=7).number_format = euro
            ws.cell(row=r, column=9).number_format = euro
            if ln["missing_price"]:
                for col in range(1, len(head) + 1):
                    ws.cell(row=r, column=col).fill = yellow
        ws.append(["", label, None, None, None, None, None, None, subtotal / 100])
        r = ws.max_row
        ws.cell(row=r, column=2).font = bold
        ws.cell(row=r, column=9).font = bold
        ws.cell(row=r, column=9).number_format = euro
        ws.append([])

    for key, title in SECTIONS:
        rows = [ln for ln in lines if _section(ln) == key]
        if rows or key in ("materials_cents", "aids_cents"):
            section(title, rows, totals[key], "Zwischensumme " + title)
    missing = totals["missing_price_count"]
    ws.append(["", "Gesamtsumme" + (f" (ohne {missing} Position{'en' if missing != 1 else ''} ohne Preis, "
                                    "siehe Blatt „ohne Preis“)" if missing else ""),
               None, None, None, None, None, None, totals["total_cents"] / 100])
    r = ws.max_row
    for col in (2, 9):
        ws.cell(row=r, column=col).font = Font(bold=True, size=12)
    ws.cell(row=r, column=9).number_format = euro
    for col, width in zip("ABCDEFGHIJ", (7, 36, 20, 12, 9, 18, 10, 8, 13, 34)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A5"

    # Differenzen: Buchbestand beim Abschluss, gezählt, neuer Bestand, Differenz Menge und € (Preis beim Abschluss)
    wd = wb.create_sheet("Differenzen")
    header(wd, ["Nr.", "Name", "Einheit", "Buchbestand", "gezählt", "seit Zählung", "neuer Bestand", "Differenz",
                "Differenz €", "auffällig", "Ergebnis"])
    for ln in lines:
        if ln["counted"] is None and ln["action"] != "zero":
            continue
        diff_eur = None
        if ln["diff"] is not None and ln["price_cents"] is not None:
            diff_eur = (value_cents(abs(ln["diff"]), ln["price_cents"]) or 0) / 100 * (1 if ln["diff"] >= 0 else -1)
        wd.append([ln["number"], ln["name"], _unit(ln), _num(ln, ln["book_before"]), _num(ln, ln["counted"]),
                   _num(ln, ln["since_count"]) if ln["counted"] is not None else None, _num(ln, ln["stock_after"]),
                   _num(ln, ln["diff"]), diff_eur, "ja" if ln["big_diff"] else "", ACTION_TEXT[ln["action"]]])
        r = wd.max_row
        for col in (4, 5, 6, 7, 8):
            wd.cell(row=r, column=col).number_format = "#,##0.###"
        wd.cell(row=r, column=9).number_format = euro
        if ln["big_diff"]:
            for col in range(1, 12):
                wd.cell(row=r, column=col).fill = orange
    for col, width in zip("ABCDEFGHIJK", (7, 36, 8, 12, 12, 12, 13, 12, 12, 9, 30)):
        wd.column_dimensions[col].width = width
    wd.freeze_panes = "A2"

    # Zählungen: jeder Zähleintrag mit Ort, Menge, Art, Gerät und Zeit
    wz = wb.create_sheet("Zählungen")
    header(wz, ["Nr.", "Name", "Lagerort", "Menge", "Einheit", "Art", "Gerät", "Zeit"])
    by_id = {ln["raw_material_id"]: ln for ln in lines}
    for c in conn.execute("SELECT c.raw_material_id, c.qty, c.source, c.device_id, c.created_at, l.name AS loc "
                          "FROM stocktake_count c LEFT JOIN storage_location l ON l.id = c.location_id "
                          "WHERE c.stocktake_id = ? ORDER BY c.id", (stocktake_id,)):
        ln = by_id.get(c["raw_material_id"])
        if ln is None:
            continue
        wz.append([ln["number"], ln["name"], c["loc"] or NO_LOCATION, _num(ln, c["qty"]), _unit(ln),
                   "Scan" if c["source"] == "scan" else "von Hand", c["device_id"] or "", _local(c["created_at"])])
        wz.cell(row=wz.max_row, column=4).number_format = "#,##0.###"
    for col, width in zip("ABCDEFGH", (7, 36, 18, 11, 9, 10, 14, 17)):
        wz.column_dimensions[col].width = width
    wz.freeze_panes = "A2"

    ws2 = wb.create_sheet("ohne Preis")
    ws2.append(["Positionen ohne Preis – Wert fehlt in der Summe"])
    ws2["A1"].font = bold
    header(ws2, ["Nr.", "Name", "Art", "Menge am Stichtag", "Einheit"])
    for ln in lines:
        if ln["missing_price"]:
            ws2.append([ln["number"], ln["name"], {"aid": "Hilfs- und Betriebsstoff", "goods": "Pfand" if ln["is_deposit"]
                        else "Handelsware"}.get(ln["type"], "Rohstoff"), _num(ln, ln["value_qty"]), _unit(ln)])
    if not missing:
        ws2.append(["", "Alle gezählten Positionen haben einen Preis."])
    for col, width in zip("ABCDE", (7, 36, 24, 16, 9)):
        ws2.column_dimensions[col].width = width
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), f"Inventur_{st['stichtag']}_{_safe(st['name'])}.xlsx"
