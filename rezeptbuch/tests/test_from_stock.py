"""Tests Unterrezepte „aus Vorrat“ (docs/aus-vorrat.md, Entscheidungen Michael 30.11.2026).

Teil 2: Haken und Toleranz am Rezept, Hauptteig ohne Unterauftrag, Zeile wird gewogen und bucht nichts,
L13 (nicht gewogenen Unterauftrag beim Abhaken schließen und mit Soll abbuchen), Gruppe „Sauerteig“ geschützt.
Teil 3: Tagesansatz (siehe unten).
"""

import pytest

from app.calculation.service import calculate
from app.errors import ConflictError, ValidationError
from app.production import batches, orders
from app.recipes import create_group, delete_group, get_recipe, rename_group
from app.recipes.service import set_planning

from prod_helpers import clock, hub, recipes, rm, runner, unlock  # noqa: F401  (Fixtures)

TODAY = "2026-11-20"


def total(recipe_id, grams, **kw):
    data = {"recipe_id": recipe_id, "basis_type": "total", "value": grams, "planned_date": TODAY}
    data.update(kw)
    return data


def st(station=1, **kw):
    return {"station": station, **kw}


def start(conn, runner, order_id, station=1, **kw):
    return batches.start_dough(conn, order_id, st(station, **kw), runner, today=TODAY)


def stock_of(conn, rm_id):
    return conn.execute("SELECT stock_g FROM raw_material WHERE id = ?", (rm_id,)).fetchone()[0]


@pytest.fixture
def managed(conn, rm):
    """Alle Rohstoffe bestandsgeführt mit 100 kg."""
    conn.execute("UPDATE raw_material SET stock_g = 100000")
    return rm


# -- Haken und Toleranz am Rezept (AV-1, AV-3) ----------------------------------------------------

def test_planning_flags_from_stock_and_tolerance(conn, recipes):
    r = get_recipe(conn, recipes["vorteig"])
    assert (r["from_stock"], r["stock_tolerance_g"]) == (False, 20)
    r = set_planning(conn, recipes["vorteig"], {"from_stock": True, "stock_tolerance_g": "35"})
    assert (r["from_stock"], r["stock_tolerance_g"], r["version_no"]) == (True, 35, 1)
    assert set_planning(conn, recipes["vorteig"], {"stock_tolerance_g": ""})["stock_tolerance_g"] == 20
    for bad in ("2,5", "-1", "abc", 200001):
        with pytest.raises(ValidationError):
            set_planning(conn, recipes["vorteig"], {"stock_tolerance_g": bad})
    with pytest.raises(ValidationError):
        set_planning(conn, recipes["vorteig"], {"from_stock": "ja"})


def test_group_sauerteig_protected(conn):
    g = create_group(conn, "Sauerteig")
    with pytest.raises(ConflictError) as exc:
        rename_group(conn, g["id"], "Sauerteige")
    assert exc.value.code == "protected_group"
    with pytest.raises(ConflictError):
        delete_group(conn, g["id"])
    assert rename_group(conn, g["id"], "Sauerteig")["name"] == "Sauerteig"      # gleicher Name: nichts zu tun
    other = create_group(conn, "Füllungen")
    assert rename_group(conn, other["id"], "Füllung")["name"] == "Füllung"


# -- Rechnung: keine Unteraufträge, keine Rückfrage, Bestand ohne Vorrat (AV-C, L8) -------------

def test_calculation_from_stock_line(conn, recipes, rm):
    set_planning(conn, recipes["vorteig"], {"from_stock": True})
    res = calculate(conn, {"recipe_id": recipes["misch"], "basis_type": "total", "value": 5000, "order_limit": 2500,
                           "split_mode": "fill"})
    assert res["sub_orders"] == [] and res["split"]["sub_question"] is False
    line = res["items"][0]
    assert line["from_stock"] is True and line["tolerance"]["tolerance_g"] == 20
    roggen = next(r for r in res["order_summary"] if r["raw_material"]["id"] == rm["roggen"])
    assert roggen["target_g"] == roggen["stock_g"] == 1000                   # 2 Teige × 500 g, alles aus Vorrat
    stock_rows = batches.preview_stock(conn, {"recipe_id": recipes["misch"], "basis_type": "total", "value": 2500})
    assert rm["roggen"] not in [i["raw_material_id"] for i in stock_rows["items"]]


# -- Hauptteig: Zeile wiegen, nichts buchen, keine Sperre (AV-C, L6) ------------------------------

def test_main_dough_weighs_from_stock_line_without_booking(conn, recipes, runner, hub, managed):
    set_planning(conn, recipes["vorteig"], {"from_stock": True, "stock_tolerance_g": 30})
    order = orders.create_order(conn, total(recipes["misch"], 2500))
    hub.put(1, 0)
    batch = start(conn, runner, order["id"])
    assert orders.get_order(conn, order["id"])["sub_orders"] == []
    first = batch["items"][0]
    assert (first["name"], first["kind"], first["blocked"], first["from_stock"]) == (
        "Vorteig (aus Vorrat)", "weigh", False, True)
    assert (first["target_g"], first["tolerance_g"]) == (1000, 30)
    with pytest.raises(ConflictError) as exc:
        batches.check_sub(conn, batch["id"], st(position=1, confirm=True), runner)
    assert exc.value.code == "from_stock"
    hub.put(1, 1025)
    batch = batches.ack_weighed(conn, batch["id"], st(), runner)
    assert (batch["items"][0]["actual_g"], batch["items"][0]["ack_type"]) == (1025, "manual_stable")
    assert stock_of(conn, managed["roggen"]) == 100000                       # Vorrat bucht nichts
    hub.put(1, 1025 + 1000)
    batch = batches.ack_weighed(conn, batch["id"], st(), runner)
    assert stock_of(conn, managed["mehl"]) == 99000                          # normale Zeile bucht


def test_hand_mode_station_quits_from_stock_line(conn, recipes, runner, hub):
    from app.production import modes
    set_planning(conn, recipes["vorteig"], {"from_stock": True})
    modes.set_station_mode(conn, 1, "hand")
    order = orders.create_order(conn, total(recipes["misch"], 2500))
    batch = start(conn, runner, order["id"])
    batch = batches.quit_item(conn, batch["id"], st(), runner)
    assert (batch["items"][0]["actual_g"], batch["items"][0]["ack_text"]) == (1000, "Handquittung")


def test_flag_only_for_orders_started_later(conn, recipes, runner, hub):
    """L9: bereits gestartete Aufträge behalten ihren Unterauftrag."""
    order = orders.create_order(conn, total(recipes["misch"], 2500))
    hub.put(1, 0)
    batch = start(conn, runner, order["id"])
    set_planning(conn, recipes["vorteig"], {"from_stock": True})
    batch = batches.get_batch(conn, batch["id"], runner)
    assert batch["items"][0]["from_stock"] is False and batch["items"][0]["blocked"] is True
    assert len(orders.get_order(conn, order["id"])["sub_orders"]) == 1


# -- L13: nicht gewogener Unterauftrag wird geschlossen und mit Soll abgebucht --------------------

def test_check_sub_closes_unstarted_sub_order_and_books(conn, recipes, runner, hub, managed):
    order = orders.create_order(conn, total(recipes["misch"], 2500))
    hub.put(1, 0)
    batch = start(conn, runner, order["id"])
    sub_id = orders.get_order(conn, order["id"])["sub_orders"][0]["id"]
    with pytest.raises(ConflictError) as exc:
        batches.check_sub(conn, batch["id"], st(position=1), runner)
    assert exc.value.code == "confirm_required" and "abbuchen" in exc.value.message
    batch = batches.check_sub(conn, batch["id"], st(position=1, confirm=True), runner)
    assert (batch["items"][0]["actual_g"], batch["items"][0]["ack_type"]) == (1000, "sub_checked")
    assert orders.get_order(conn, sub_id)["status"] == "done"
    assert stock_of(conn, managed["roggen"]) == 99500 and stock_of(conn, managed["wasser"]) == 99500
    note = conn.execute("SELECT note FROM weighing_event WHERE event_type = 'sub_checked'").fetchone()[0]
    assert note == "abgehakt, mit Soll abgebucht"


def test_check_sub_started_sub_order_keeps_old_behaviour(conn, recipes, runner, hub, managed):
    order = orders.create_order(conn, total(recipes["misch"], 2500))
    hub.put(1, 0)
    batch = start(conn, runner, order["id"])
    sub_id = orders.get_order(conn, order["id"])["sub_orders"][0]["id"]
    hub.put(2, 0)
    unlock(conn, recipes["vorteig"])
    conn.execute("UPDATE station SET active = 1 WHERE id = 2")
    batches.start_dough(conn, sub_id, st(2), runner, today=TODAY)               # Unterauftrag läuft an Waage 2
    with pytest.raises(ConflictError) as exc:
        batches.check_sub(conn, batch["id"], st(position=1), runner)
    assert "Trotzdem abhaken" in exc.value.message
    batches.check_sub(conn, batch["id"], st(position=1, confirm=True), runner)
    assert orders.get_order(conn, sub_id)["status"] == "in_progress"
    assert stock_of(conn, managed["roggen"]) == 100000
