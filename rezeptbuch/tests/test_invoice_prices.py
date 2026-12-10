"""Tests W2b: Preisübernahme aus der Rechnung (docs/wareneingang.md 5, K03-25, M04-14)."""

import pytest

from app.errors import ConflictError
from app.raw_materials import service as rms
from app.receiving import service as rec
from tests.test_booking import inv, upload, wpos
from tests.test_receiving import env, load, mehl, position  # noqa: F401  (Fixture env)


def price(conn, rm_id):
    return conn.execute("SELECT price_cents_per_kg FROM raw_material WHERE id = ?", (rm_id,)).fetchone()[0]


def src_price(conn, rm_id):
    return conn.execute("SELECT price_cents_per_kg, price_changed_at FROM raw_material_source WHERE raw_material_id = ?",
                        (rm_id,)).fetchone()


def kg(nr, art, bez, menge, netto, wg="101"):
    return wpos(nr, wg, art, bez, netto, menge=menge, me="KG")


def setup_mehl(conn, env):
    rm = mehl(conn)
    load(conn, env, [position(1, "109037", "Weizenmehl 550", 25000)], {"1": {"action": "assign", "raw_material_id": rm}})
    return rm


def test_price_per_kg_from_invoice_applied_to_active_source(conn, env):
    rm = setup_mehl(conn, env)
    _, d = upload(conn, env, inv("RE1", [kg(1, "109037", "Weizenmehl 550", 400000, 34360)]))   # 400 kg, 343,60 €
    p = rec.invoice_prices(conn, d["id"])
    assert len(p) == 1 and p[0]["raw_material_id"] == rm
    assert p[0]["old_cents"] is None and p[0]["new_cents"] == 86 and p[0]["status"] == "change" and p[0]["checked"]
    assert p[0]["active"] is True
    res = rec.apply_prices(conn, d["id"], {"raw_material_ids": [rm]})
    assert res["applied"][0]["new_cents"] == 86
    assert price(conn, rm) == 86 and src_price(conn, rm)[0] == 86 and src_price(conn, rm)[1]
    assert res["prices"][0]["status"] == "same" and not res["prices"][0]["checked"]
    doc = next(x for x in rec.list_documents(conn) if x["id"] == d["id"])
    assert doc["prices_applied_at"]
    assert rec.assignment(conn, d["id"])["prices"][0]["status"] == "same"


def test_two_lines_same_material_are_averaged_and_skonto_ignored(conn, env):
    rm = setup_mehl(conn, env)
    a = kg(1, "109037", "Weizenmehl 550", 100000, 8000)
    a["skonto"] = {"cent": -160}                       # Netto vor Skonto zählt
    b = kg(2, "109037", "Weizenmehl 550", 300000, 27000)
    _, d = upload(conn, env, inv("RE2", [a, b]))
    p = rec.invoice_prices(conn, d["id"])[0]
    assert p["line_nos"] == [1, 2] and p["qty_milli"] == 400000 and p["new_cents"] == round(35000 / 400)


def test_unit_needs_weight_then_price(conn, env):
    rm = mehl(conn, "Sahne")
    load(conn, env, [position(1, "501", "Sahne", 10000, me="L")],
         {"1": {"action": "assign", "raw_material_id": rm, "grams_per_unit": 1000}})
    conn.execute("UPDATE raw_material_source SET grams_per_unit = NULL WHERE raw_material_id = ?", (rm,))
    _, d = upload(conn, env, inv("RE3", [wpos(1, "301", "501", "Sahne", 3500, menge=10000, me="L")]))
    p = rec.invoice_prices(conn, d["id"])[0]
    assert p["status"] == "gpu_missing" and not p["checked"]
    with pytest.raises(ConflictError):
        rec.apply_prices(conn, d["id"], {"raw_material_ids": [rm]})
    p = rec.set_price_gpu(conn, d["id"], {"raw_material_id": rm, "grams_per_unit": 1020})[0]
    assert p["status"] == "change" and p["new_cents"] == round(3500 * 1000 / 10200)


def test_aid_price_per_packaging_unit(conn, env):
    aid = rms.create_raw_material(conn, {"name": "Tüten", "type": "aid", "unit_label": "VE"})["id"]
    load(conn, env, [position(1, "800", "Tüten", 3000, me="KT")], {"1": {"action": "aid_assign", "raw_material_id": aid}})
    _, d = upload(conn, env, inv("RE4", [wpos(1, "801", "800", "Tüten", 4500, mwst=19, menge=3000, me="KT")]),
                  {"1": {"booking_group_id": 9}})
    p = rec.invoice_prices(conn, d["id"])[0]
    assert p["per"] == "VE" and p["new_cents"] == 1500
    rec.apply_prices(conn, d["id"], {"raw_material_ids": [aid]})
    assert price(conn, aid) == 1500


def test_inactive_source_keeps_material_price(conn, env):
    rm = setup_mehl(conn, env)
    rms_src = conn.execute("SELECT id FROM raw_material_source WHERE raw_material_id = ?", (rm,)).fetchone()["id"]
    other = conn.execute("INSERT INTO dealer (name) VALUES ('Mühle')").lastrowid
    conn.execute("UPDATE raw_material_source SET is_active = 0 WHERE id = ?", (rms_src,))
    conn.execute("INSERT INTO raw_material_source (raw_material_id, dealer_id, price_cents_per_kg, is_active) "
                 "VALUES (?, ?, 70, 1)", (rm, other))
    conn.execute("UPDATE raw_material SET price_cents_per_kg = 70 WHERE id = ?", (rm,))
    _, d = upload(conn, env, inv("RE5", [kg(1, "109037", "Weizenmehl 550", 100000, 9000)]))
    p = rec.invoice_prices(conn, d["id"])[0]
    assert p["active"] is False
    rec.apply_prices(conn, d["id"], {"raw_material_ids": [rm]})
    assert price(conn, rm) == 70
    assert conn.execute("SELECT price_cents_per_kg FROM raw_material_source WHERE id = ?", (rms_src,)).fetchone()[0] == 90


def test_older_invoice_not_prechecked_after_newer_applied(conn, env):
    rm = setup_mehl(conn, env)
    _, new = upload(conn, env, inv("RE6", [kg(1, "109037", "Weizenmehl 550", 100000, 9000)], date="2026-12-01"))
    rec.apply_prices(conn, new["id"], {"raw_material_ids": [rm]})
    _, old = upload(conn, env, inv("RE5", [kg(1, "109037", "Weizenmehl 550", 100000, 8000)], date="2026-11-01"))
    p = rec.invoice_prices(conn, old["id"])[0]
    assert p["newer_doc"] == "RE6" and p["status"] == "change" and not p["checked"]
    rec.apply_prices(conn, old["id"], {"raw_material_ids": []})            # nur durchgesehen
    assert price(conn, rm) == 90


def test_zero_price_and_credit_note_give_no_price(conn, env):
    rm = setup_mehl(conn, env)
    _, d = upload(conn, env, inv("RE7", [kg(1, "109037", "Weizenmehl 550", 1000, 0)]))
    assert rec.invoice_prices(conn, d["id"])[0]["status"] == "no_price"
    _, g = upload(conn, env, inv("GS1", [kg(1, "109037", "Weizenmehl 550", 1000, -90)], art="gutschrift"))
    assert rec.invoice_prices(conn, g["id"]) == []
    with pytest.raises(ConflictError):
        rec.apply_prices(conn, g["id"], {"raw_material_ids": []})
