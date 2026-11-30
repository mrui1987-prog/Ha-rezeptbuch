"""Inventur – Ergänzung nach dem Detailkonzept docs/inventur.md (K03-64 bis K03-72, Migration 0017).

Zwischeninventur (Haken), Wert zum Stichtag (Fortschreibung/Rückrechnung), Dazuzählen/Ersetzen,
Archivierte mit Bestand, „Bestand ab jetzt führen“, Hervorhebung/Hinweise, Sicherung, Unveränderlichkeit,
Zählliste und Export als .xlsx.
"""

import io
import shutil
import sqlite3

import pytest

from app.db import MIGRATIONS_DIR, init_database, transaction
from app.errors import ConflictError
from app.raw_materials import stock
from app.raw_materials.service import create_raw_material, get_raw_material, list_raw_materials, update_raw_material
from app.stocktake import service as st

from conftest import add_raw_material

PAST = "2026-01-01"      # Stichtag in der Vergangenheit → Zählung danach (Rückrechnung)
FUTURE = "2099-12-31"    # Stichtag in der Zukunft → Zählung davor (Fortschreibung)


def tracked(conn, number, name, grams, *, price=None, unit=(25000, "Sack"), type_="standard", loc1=None, loc2=None,
            interim=0):
    rid = add_raw_material(conn, number, name, type_=type_, tolerance_value=0 if type_ == "aid" else 20,
                           unit_size_g=unit[0] if unit else None, unit_label=unit[1] if unit else None)
    conn.execute("UPDATE raw_material SET stock_g = ?, price_cents_per_kg = ?, location1_id = ?, location2_id = ?, "
                 "interim_stocktake = ? WHERE id = ?", (grams, price, loc1, loc2, interim, rid))
    return rid


def location(conn, name):
    return conn.execute("INSERT INTO storage_location (name) VALUES (?)", (name,)).lastrowid


def book(conn, rid, kind, delta, at=None):
    with transaction(conn):
        before = conn.execute("SELECT stock_g FROM raw_material WHERE id = ?", (rid,)).fetchone()[0]
        mid = stock._book(conn, rid, kind, before, (before or 0) + delta, source="test")
        if at:
            conn.execute("UPDATE stock_movement SET created_at = ? WHERE id = ?", (at, mid))
    return mid


def stock_of(conn, rid):
    return conn.execute("SELECT stock_g FROM raw_material WHERE id = ?", (rid,)).fetchone()[0]


def line(conn, stocktake_id, rid, **choices):
    return next(ln for ln in st.detail(conn, stocktake_id, **choices)["lines"] if ln["raw_material_id"] == rid)


# -- K03-66 Zwischeninventur -------------------------------------------------------------------

def test_interim_flag_on_raw_material(conn):
    r = create_raw_material(conn, {"name": "Haselnüsse", "tolerance": 20, "interim_stocktake": True})
    assert get_raw_material(conn, r["id"])["interim_stocktake"] is True
    other = create_raw_material(conn, {"name": "Salz", "tolerance": 20})
    assert [x["id"] for x in list_raw_materials(conn, interim=True)] == [r["id"]]
    update_raw_material(conn, other["id"], {"interim_stocktake": True})
    update_raw_material(conn, r["id"], {"interim_stocktake": False})
    assert [x["id"] for x in list_raw_materials(conn, interim=True)] == [other["id"]]
    with pytest.raises(Exception):
        update_raw_material(conn, r["id"], {"interim_stocktake": "ja"})


def test_interim_scope_counts_only_flagged_at_all_locations(conn):
    a, b = location(conn, "Mehllager"), location(conn, "Kühlhaus")
    nuts = tracked(conn, 1, "Haselnüsse", 5000, loc1=a, loc2=b, interim=1)
    tracked(conn, 2, "Weizenmehl 550", 50000, loc1=a)
    with pytest.raises(ConflictError):
        conn.execute("UPDATE raw_material SET interim_stocktake = 0")
        st.create(conn, {"name": "Monat", "scope": "interim"})
    conn.execute("UPDATE raw_material SET interim_stocktake = 1 WHERE id = ?", (nuts,))
    s = st.create(conn, {"name": "Zwischeninventur November", "scope": "interim"})
    assert s["scope"] == "interim" and "Zwischeninventur" in s["scope_text"]
    view = st.open_view(conn)
    assert [it["id"] for it in view["items"]] == [nuts]
    assert {loc["name"]: loc["total"] for loc in view["locations"]}["Kühlhaus"] == 1
    groups = st.countlist(conn, s["id"])["groups"]
    assert [g["location"] for g in groups] == ["Kühlhaus", "Mehllager"]       # beide Orte, nach Name


# -- K03-64 Wert zum Stichtag ------------------------------------------------------------------

def test_forward_to_cutoff_includes_same_second_movement(conn):
    rid = tracked(conn, 1, "Weizenmehl 550", 100000, price=100)
    s = st.create(conn, {"name": "Jahr", "stichtag": FUTURE})
    st.add_count(conn, {"raw_material_id": rid, "amount_kg": "80"})
    book(conn, rid, "consumption", -5000)            # gleiche Sekunde wie die Zählung → trotzdem „danach“
    ln = line(conn, s["id"], rid)
    assert ln["since_count"] == -5000 and ln["stock_after"] == 75000
    assert ln["stock_at_cutoff"] == 75000 and ln["value_cents"] == 7500


def test_back_calculation_after_cutoff(conn):
    """Beispiel Michael (K03-64): Stichtag vorbei, 50 kg nach dem Stichtag geliefert, dann 100 kg gezählt →
    Stichtagsbestand 50 kg; gebucht wird 100 kg + was danach noch verwogen wird."""
    rid = tracked(conn, 1, "Weizenmehl 550", 40000, price=100)
    book(conn, rid, "receipt", 10000, at="2025-12-30T08:00:00Z")    # vor dem Stichtag – zählt nicht heraus
    book(conn, rid, "receipt", 50000)                               # nach dem Stichtag, vor der Zählung
    s = st.create(conn, {"name": "Jahr", "stichtag": PAST})
    st.add_count(conn, {"raw_material_id": rid, "amount_kg": "100"})
    book(conn, rid, "consumption", -2000)                           # nach der Zählung
    ln = line(conn, s["id"], rid)
    assert ln["stock_at_cutoff"] == 50000 and ln["value_cents"] == 5000
    assert ln["stock_after"] == 98000
    st.close(conn, s["id"], {"confirm": True})
    stored = line(conn, s["id"], rid)
    assert stored["stock_at_cutoff"] == 50000 and stock_of(conn, rid) == 98000


def test_uncounted_valued_with_book_stock_at_cutoff(conn):
    rid = tracked(conn, 1, "Roggenmehl", 30000, price=100)
    other = tracked(conn, 2, "Salz", 1000, price=100)
    book(conn, rid, "receipt", 10000)                               # nach dem (vergangenen) Stichtag
    s = st.create(conn, {"name": "Jahr", "stichtag": PAST})
    st.add_count(conn, {"raw_material_id": other, "amount_kg": "1"})
    ln = line(conn, s["id"], rid)
    assert ln["action"] == "unchanged" and ln["stock_after"] == 40000
    assert ln["stock_at_cutoff"] == 30000 and ln["value_cents"] == 3000


# -- K03-67 Dazuzählen / Ersetzen ---------------------------------------------------------------

def test_hand_count_again_asks_add_or_replace(conn):
    loc = location(conn, "Mehllager")
    rid = tracked(conn, 1, "Weizenmehl 550", 100000, loc1=loc)
    s = st.create(conn, {"name": "Inventur"})
    st.add_count(conn, {"raw_material_id": rid, "location_id": loc, "packs": 2, "device_id": "handy"})
    with pytest.raises(ConflictError) as exc:
        st.add_count(conn, {"raw_material_id": rid, "location_id": loc, "packs": 1, "device_id": "tablet"})
    assert exc.value.code == "already_counted" and exc.value.extra["counted"] == 50000
    st.add_count(conn, {"raw_material_id": rid, "location_id": loc, "packs": 1, "mode": "add", "device_id": "tablet"})
    assert st.open_view(conn)["items"][0]["counted"] == 75000
    ln = line(conn, s["id"], rid)
    assert "zwei Geräte am selben Ort" in ln["hints"]
    st.add_count(conn, {"raw_material_id": rid, "location_id": loc, "amount_kg": "60", "mode": "replace"})
    assert st.open_view(conn)["items"][0]["counted"] == 60000
    # Scan zählt immer dazu (+1 Gebinde), ohne Rückfrage
    st.add_count(conn, {"raw_material_id": rid, "location_id": loc, "packs": 1, "source": "scan"})
    assert st.open_view(conn)["items"][0]["counted"] == 85000


def test_foreign_location_hint(conn):
    a, b = location(conn, "Mehllager"), location(conn, "Kühlhaus")
    rid = tracked(conn, 1, "Weizenmehl 550", 25000, loc1=a)
    s = st.create(conn, {"name": "Inventur"})
    st.add_count(conn, {"raw_material_id": rid, "location_id": b, "packs": 1})
    assert "an fremdem Ort gezählt" in line(conn, s["id"], rid)["hints"]


def test_no_foreign_hint_without_home_location_and_negative_hint(conn):
    b = location(conn, "Kühlhaus")
    free = tracked(conn, 1, "Salz", 25000)                              # ohne Stammlagerort
    neg = tracked(conn, 2, "Quark", 1000)
    conn.execute("UPDATE raw_material SET stock_g = -500 WHERE id = ?", (neg,))
    s = st.create(conn, {"name": "Inventur"})
    st.add_count(conn, {"raw_material_id": free, "location_id": b, "packs": 1})
    assert "an fremdem Ort gezählt" not in line(conn, s["id"], free)["hints"]
    ln = line(conn, s["id"], neg)
    assert "Buchbestand negativ" in ln["hints"] and ln["value_qty"] == 0


def test_interim_warns_when_counting_outside_scope(conn):
    inside = tracked(conn, 1, "Salz", 25000)
    outside = tracked(conn, 2, "Zucker", 25000)
    conn.execute("UPDATE raw_material SET interim_stocktake = 1 WHERE id = ?", (inside,))
    s = st.create(conn, {"name": "Zwischen", "scope": "interim"})
    st.add_count(conn, {"raw_material_id": inside, "packs": 1})
    st.add_count(conn, {"raw_material_id": outside, "packs": 1})
    warn = "außerhalb des Umfangs gezählt – wird beim Abschluss mitgebucht"
    assert warn not in line(conn, s["id"], inside)["hints"]
    assert warn in line(conn, s["id"], outside)["hints"]


# -- K03-68 / K03-70 ------------------------------------------------------------------------

def test_counted_without_tracking_starts_unless_unchecked(conn):
    a = add_raw_material(conn, 1, "Mohn")
    conn.execute("UPDATE raw_material SET price_cents_per_kg = 500 WHERE id = ?", (a,))
    b = add_raw_material(conn, 2, "Sesam")
    s = st.create(conn, {"name": "Alle", "scope": "active"})
    st.add_count(conn, {"raw_material_id": a, "amount_kg": "2"})
    st.add_count(conn, {"raw_material_id": b, "amount_kg": "3"})
    assert line(conn, s["id"], a)["action"] == "start"
    assert line(conn, s["id"], b, no_start_ids=[b])["action"] == "counted_only"
    res = st.close(conn, s["id"], {"confirm": True, "no_start_ids": [b]})
    assert stock_of(conn, a) == 2000 and stock_of(conn, b) is None
    assert res["totals"]["without_tracking"] == 2
    assert line(conn, s["id"], a)["value_cents"] == 1000


def test_archived_with_stock_preselected_zero(conn):
    keep = tracked(conn, 1, "Altes Mehl", 12000, price=100)
    gone = tracked(conn, 2, "Alte Hefe", 3000, price=100)
    conn.execute("UPDATE raw_material SET archived = 1 WHERE id IN (?, ?)", (keep, gone))
    s = st.create(conn, {"name": "Inventur"})
    assert st.open_view(conn)["items"] == []                           # nicht zählbar
    assert line(conn, s["id"], gone)["action"] == "zero"
    assert line(conn, s["id"], keep, keep_ids=[keep])["action"] == "unchanged"
    res = st.close(conn, s["id"], {"confirm": True, "keep_ids": [keep]})
    assert (stock_of(conn, keep), stock_of(conn, gone)) == (12000, 0)
    assert res["totals"]["archived"] == 2


# -- K03-69 Hervorhebung --------------------------------------------------------------------

def test_big_difference_flag(conn):
    a = tracked(conn, 1, "Weizenmehl 550", 250000)                     # 10 Sack
    b = tracked(conn, 2, "Roggenmehl", 250000)
    c = tracked(conn, 3, "Zucker", 1000, unit=None)
    s = st.create(conn, {"name": "Inventur"})
    st.add_count(conn, {"raw_material_id": a, "amount_kg": "245"})     # −5 kg: < 10 % und < 1 Sack
    st.add_count(conn, {"raw_material_id": b, "amount_kg": "220"})     # −30 kg: ≥ 1 Sack
    st.add_count(conn, {"raw_material_id": c, "amount_kg": "1,2"})     # +20 %
    flags = {ln["raw_material_id"]: ln["big_diff"] for ln in st.detail(conn, s["id"])["lines"]}
    assert flags == {a: False, b: True, c: True}


# -- Sicherung, Unveränderlichkeit -----------------------------------------------------------

def test_close_makes_backup_and_locks_entries(conn, db_path):
    rid = tracked(conn, 1, "Weizenmehl 550", 25000)
    s = st.create(conn, {"name": "Inventur"})
    st.add_count(conn, {"raw_material_id": rid, "packs": 1})
    res = st.close(conn, s["id"], {"confirm": True})
    assert res["backup_file"] and list((db_path.parent / "backups").glob("pre_stocktake_*.db"))
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM stocktake_count WHERE stocktake_id = ?", (s["id"],))
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE stocktake_line SET value_cents = 1 WHERE stocktake_id = ?", (s["id"],))


# -- .xlsx ------------------------------------------------------------------------------------

def test_countlist_xlsx_and_export_sheets(conn):
    from openpyxl import load_workbook
    a, b = location(conn, "Mehllager"), location(conn, "Kühlhaus")
    mehl = tracked(conn, 1, "Weizenmehl 550", 50000, price=60, loc1=a)
    karton = tracked(conn, 2, "Tortenkarton", 10000, price=150, unit=(1000, "Karton"), type_="aid", loc1=b)
    s = st.create(conn, {"name": "Jahresinventur 2026", "stichtag": FUTURE})
    data, name = st.countlist_xlsx(conn, s["id"])
    assert name == f"Zaehlliste_{FUTURE}_Jahresinventur_2026.xlsx"
    ws = load_workbook(io.BytesIO(data))["Zählliste"]
    texts = [c for row in ws.iter_rows(values_only=True) for c in row if c is not None]
    assert "Mehllager" in texts and "Kühlhaus" in texts and "Sack = 25 kg" in texts
    assert "volle Gebinde / Anzahl" in texts and not any("€" in str(t) for t in texts)
    assert len(ws.row_breaks.brk) == 1
    st.add_count(conn, {"raw_material_id": mehl, "location_id": a, "packs": 2, "device_id": "handy"})
    st.add_count(conn, {"raw_material_id": karton, "location_id": b, "packs": 6, "source": "scan"})
    st.close(conn, s["id"], {"confirm": True})
    wb = load_workbook(io.BytesIO(st.export_xlsx(conn, s["id"])[0]))
    diff = list(wb["Differenzen"].iter_rows(values_only=True))
    assert diff[0][:4] == ("Nr.", "Name", "Einheit", "Buchbestand")
    assert {r[1]: r[7] for r in diff[1:]} == {"Weizenmehl 550": 0.0, "Tortenkarton": -4.0}
    counts = list(wb["Zählungen"].iter_rows(values_only=True))
    assert [(r[1], r[2], r[5]) for r in counts[1:]] == [("Weizenmehl 550", "Mehllager", "von Hand"),
                                                       ("Tortenkarton", "Kühlhaus", "Scan")]
    head = list(wb["Inventur"].iter_rows(values_only=True))[3]
    assert head[3] == "Menge am Stichtag"


# -- Migration 0017 ---------------------------------------------------------------------------

def test_upgrade_from_0016_keeps_closed_stocktake(tmp_path):
    old_dir = tmp_path / "old"
    old_dir.mkdir()
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if int(path.name[:4]) <= 16:
            shutil.copy(path, old_dir / path.name)
    db = tmp_path / "r.db"
    conn = init_database(db, backup_dir=tmp_path / "b", migrations_dir=old_dir)
    rid = add_raw_material(conn, 1, "Weizenmehl 550")
    conn.execute("INSERT INTO stocktake (id, name, stichtag, status, closed_at) "
                 "VALUES (1, 'Alt', '2026-11-27', 'closed', '2026-11-27T10:00:00Z')")
    conn.execute("INSERT INTO stocktake_count (stocktake_id, raw_material_id, qty) VALUES (1, ?, 5000)", (rid,))
    conn.execute("INSERT INTO stocktake_line (stocktake_id, raw_material_id, counted, action, value_qty, number, "
                 "name, type) VALUES (1, ?, 5000, 'set', 5000, 1, 'Weizenmehl 550', 'standard')", (rid,))
    conn.commit()
    conn.close()
    conn = init_database(db, backup_dir=tmp_path / "b")
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert conn.execute("SELECT stock_at_cutoff FROM stocktake_line").fetchone()[0] == 5000
    assert conn.execute("SELECT count(*) FROM stocktake_count").fetchone()[0] == 1
    assert "'interim'" in conn.execute("SELECT sql FROM sqlite_master WHERE name = 'stocktake'").fetchone()[0]
    assert conn.execute("SELECT interim_stocktake FROM raw_material").fetchone()[0] == 0
    conn.close()


def test_bulk_interim_flag(conn):
    from app.raw_materials import bulk
    a = create_raw_material(conn, {"name": "Haselnüsse", "tolerance": 20})["id"]
    b = create_raw_material(conn, {"name": "Mandeln", "tolerance": 20, "interim_stocktake": True})["id"]
    pv = bulk.run(conn, {"action": "interim", "ids": [a, b], "value": {"on": True}, "preview": True})
    assert [r["status"] for r in pv["items"]] == ["changed", "unchanged"]
    bulk.run(conn, {"action": "interim", "ids": [a, b], "value": {"on": True}, "confirm": True})
    assert {x["id"] for x in list_raw_materials(conn, interim=True)} == {a, b}
    with pytest.raises(Exception):
        bulk.run(conn, {"action": "interim", "ids": [a], "value": {}, "preview": True})
