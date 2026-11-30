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


# -- Teil 3: Tagesansatz (AV-D/E, L1–L5, L11) --------------------------------------------------------

from app.planner import stock_plan  # noqa: E402
from app.recipes.service import set_batch_sizes  # noqa: E402

MON, SAT = "2026-11-23", "2026-11-21"


def row_of(conn, day, rid):
    rows = [r for r in stock_plan.overview(conn, day)["rows"] if r["recipe_id"] == rid]
    return rows[0] if rows else None


def test_tagesansatz_counts_orders_creates_and_adjusts(conn, recipes):
    set_planning(conn, recipes["vorteig"], {"from_stock": True})
    unlock(conn, recipes["vorteig"])
    orders.create_order(conn, total(recipes["misch"], 2500))
    orders.create_order(conn, total(recipes["misch"], 2500))
    orders.create_order(conn, total(recipes["brot"], 1620))
    r = row_of(conn, TODAY, recipes["vorteig"])
    assert (r["demand_g"], r["state"], r["ansatz_date"], r["hint"]) == (2000, "none", TODAY, "noch kein Ansatz angelegt")
    assert [s["amount_g"] for s in r["sources"]] == [1000, 1000]
    assert r["options"]["exact"]["target_g"] == 2000 and "up" not in r["options"]        # ohne Obergrenze
    r = stock_plan.apply(conn, TODAY, recipes["vorteig"], {"mode": "exact"})["rows"][0]
    assert (r["state"], r["ansatz_g"], r["open_g"], r["hint"]) == ("open", 2000, 0, None)
    ansatz = orders.get_order(conn, r["existing"][0]["order_id"])
    assert ansatz["planned_date"] == TODAY and ansatz["recipe"]["name"] == "Vorteig"
    # Nachzügler vor dem Start: anpassen ersetzt den offenen Ansatz (L3)
    orders.create_order(conn, total(recipes["misch"], 2500))
    r = row_of(conn, TODAY, recipes["vorteig"])
    assert (r["demand_g"], r["open_g"], r["base_g"]) == (3000, 1000, 3000)
    r = stock_plan.apply(conn, TODAY, recipes["vorteig"], {"mode": "exact"})["rows"][0]
    assert (r["ansatz_g"], len(r["existing"])) == (3000, 1)
    # der Ansatz selbst zählt nicht als Verbraucher
    assert row_of(conn, TODAY, recipes["vorteig"])["demand_g"] == 3000


def test_tagesansatz_rest_and_late_order_after_start(conn, recipes, runner, hub):
    set_planning(conn, recipes["vorteig"], {"from_stock": True})
    unlock(conn, recipes["vorteig"])
    set_batch_sizes(conn, recipes["vorteig"], [{"label": "Eimer", "kind": "weight", "value": 1500, "is_limit": True}])
    orders.create_order(conn, total(recipes["misch"], 2500))
    orders.create_order(conn, total(recipes["misch"], 2500))
    r = row_of(conn, TODAY, recipes["vorteig"])
    opts = r["options"]
    assert (opts["up"]["target_g"], opts["down"]["target_g"], opts["down"]["rest_g"], opts["drop"]["rest_g"]) == (
        3000, 1500, 500, 2000)
    r = stock_plan.apply(conn, TODAY, recipes["vorteig"], {"mode": "down"})["rows"][0]
    assert (r["ansatz_g"], r["rest_g"], r["open_g"], r["hint"]) == (1500, 500, 0, None)     # L2: kein Hinweis
    hub.put(1, 0)
    start(conn, runner, r["existing"][0]["order_id"])                                       # Ansatz läuft
    orders.create_order(conn, total(recipes["misch"], 2500))
    r = row_of(conn, TODAY, recipes["vorteig"])
    assert (r["state"], r["open_g"], r["hint"], r["base_g"]) == ("started", 1000, "1000 g mehr Bedarf als angesetzt", 1000)
    r = stock_plan.apply(conn, TODAY, recipes["vorteig"], {"mode": "hand", "manual_g": 800})["rows"][0]
    assert (r["ansatz_g"], r["rest_g"], r["open_g"], len(r["existing"])) == (2300, 700, 0, 2)


def test_preproduce_sets_previous_production_day(conn, recipes):
    set_planning(conn, recipes["vorteig"], {"from_stock": True, "preproduce": True})
    unlock(conn, recipes["vorteig"])
    orders.create_order(conn, total(recipes["brot"], 1620, planned_date=SAT))           # Samstag wird gebacken
    orders.create_order(conn, total(recipes["misch"], 2500, planned_date=MON))
    r = row_of(conn, MON, recipes["vorteig"])
    assert (r["ansatz_date"], r["default_ansatz_date"]) == (SAT, SAT)                    # L4: Sonntag übersprungen
    r = stock_plan.apply(conn, MON, recipes["vorteig"], {"mode": "exact", "ansatz_date": "2026-11-22"})["rows"][0]
    assert r["ansatz_date"] == "2026-11-22"                                              # L5: änderbar
    assert orders.get_order(conn, r["existing"][0]["order_id"])["planned_date"] == "2026-11-22"
    with pytest.raises(ValidationError):
        stock_plan.apply(conn, MON, recipes["vorteig"], {"mode": "exact", "ansatz_date": "2026-11-24"})
    assert stock_plan.previous_production_day(conn, SAT) == "2026-11-20"                # nichts davor: Vortag


def test_nested_from_stock_counts_on_ansatz_day(conn, recipes, rm):
    from app.recipes import create_recipe
    anstell = create_recipe(conn, {"name": "Anstellgut", "items": [
        {"type": "raw_material", "raw_material_id": rm["roggen"], "amount_g": 100}]})
    sauer = create_recipe(conn, {"name": "Sauerteig", "items": [
        {"type": "sub_recipe", "sub_recipe_id": anstell["id"], "amount_g": 100},
        {"type": "raw_material", "raw_material_id": rm["roggen"], "amount_g": 900}]})
    brot = create_recipe(conn, {"name": "Kornbrot", "items": [
        {"type": "sub_recipe", "sub_recipe_id": sauer["id"], "amount_g": 1000},
        {"type": "raw_material", "raw_material_id": rm["mehl"], "amount_g": 1000}]})
    for r in (anstell, sauer, brot):
        unlock(conn, r["id"])
    set_planning(conn, anstell["id"], {"from_stock": True})
    set_planning(conn, sauer["id"], {"from_stock": True})
    orders.create_order(conn, total(brot["id"], 4000))
    assert row_of(conn, TODAY, anstell["id"]) is None                       # steckt im Sauerteig-Ansatz
    stock_plan.apply(conn, TODAY, sauer["id"], {"mode": "exact"})
    assert row_of(conn, TODAY, anstell["id"])["demand_g"] == 200            # 2 000 g Sauerteig → 200 g Anstellgut


def test_line_hint_while_ansatz_open(conn, recipes, runner, hub):
    set_planning(conn, recipes["vorteig"], {"from_stock": True})
    unlock(conn, recipes["vorteig"])
    order = orders.create_order(conn, total(recipes["misch"], 2500))
    stock_plan.apply(conn, TODAY, recipes["vorteig"], {"mode": "exact"})
    hub.put(1, 0)
    batch = start(conn, runner, order["id"])
    assert "noch nicht fertig gewogen" in batch["items"][0]["stock_hint"]
    assert batch["items"][0]["blocked"] is False
    assert batch["items"][1]["stock_hint"] is None
