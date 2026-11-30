"""Tests Modul 09/10 Teil C2-a: Betriebsart „Handquittung“ je Station (M09-15) und Bestandsvorschau (K10-15).

Betriebsart in ``setting``; Handquittung: Ist = Soll, Bestand wird abgebucht, Protokoll „Handquittung“,
nach der letzten Quittung ist die Station frei. Bestandsvorschau vor dem Anlegen wie ``order_stock`` danach.
"""

import pytest

from app.errors import ConflictError, ValidationError
from app.production import batches, modes, orders
from app.raw_materials.stock import receipt

from prod_helpers import clock, hub, recipes, rm, runner, unlock  # noqa: F401  (Fixtures)

TODAY = "2026-11-30"


def total(recipe_id, grams, **kw):
    data = {"recipe_id": recipe_id, "basis_type": "total", "value": grams, "planned_date": TODAY}
    data.update(kw)
    return data


def st(station=1, **kw):
    return {"station": station, **kw}


def stock_of(conn, rm_id):
    return conn.execute("SELECT stock_g FROM raw_material WHERE id = ?", (rm_id,)).fetchone()[0]


# -- Betriebsart ---------------------------------------------------------------------------------

def test_default_mode_is_weigh_and_can_be_switched(conn):
    assert modes.station_mode(conn, 1) == "weigh" and modes.station_mode(conn, None) == "weigh"
    conn.execute("UPDATE station SET active = 1 WHERE id = 2")
    assert modes.set_station_mode(conn, 2, "hand")["text"] == "Handquittung"
    assert modes.station_modes(conn) == {1: "weigh", 2: "hand"}
    info = modes.describe_modes(conn)["modes"]
    assert [(m["station"], m["mode"], m["active"]) for m in info] == [(1, "weigh", True), (2, "hand", True)]
    modes.set_station_mode(conn, 2, "weigh")
    assert modes.station_mode(conn, 2) == "weigh"


def test_mode_must_be_known_and_station_configured(conn):
    with pytest.raises(ValidationError):
        modes.set_station_mode(conn, 1, "quatsch")
    with pytest.raises(ConflictError) as exc:                       # Waage 2 ist ab Werk nicht eingerichtet
        modes.set_station_mode(conn, 2, "hand")
    assert exc.value.code == "not_configured"


def test_mode_cannot_change_while_a_dough_runs(conn, recipes, runner, hub):
    order = orders.create_order(conn, total(recipes["brot"], 1620))
    hub.put(1, 0)
    batches.start_dough(conn, order["id"], st(), runner, today=TODAY)
    with pytest.raises(ConflictError) as exc:
        modes.set_station_mode(conn, 1, "hand")
    assert exc.value.code == "station_busy"
    assert modes.set_station_mode(conn, 1, "weigh")["mode"] == "weigh"         # gleiche Betriebsart schadet nicht


# -- Handquittung ----------------------------------------------------------------------------------

def hand_station(conn):
    modes.set_station_mode(conn, 1, "hand")


def test_quit_needs_hand_mode(conn, recipes, runner, hub):
    order = orders.create_order(conn, total(recipes["brot"], 1620))
    hub.put(1, 0)
    batch = batches.start_dough(conn, order["id"], st(), runner, today=TODAY)
    assert batch["mode"] == "weigh"
    with pytest.raises(ConflictError) as exc:
        batches.quit_item(conn, batch["id"], st(), runner)
    assert exc.value.code == "not_hand_mode"


def test_quit_all_items_books_stock_and_frees_station(conn, recipes, rm, hub):
    receipt(conn, rm["mehl"], {"amount_kg": "10"})
    hand_station(conn)
    order = orders.create_order(conn, total(recipes["brot"], 1620))
    batch = batches.start_dough(conn, order["id"], st(), None, today=TODAY)     # ohne Waage (Runner None)
    assert batch["mode"] == "hand" and "scale" not in batch and batch["status"] == "running"
    bid = batch["id"]
    total_items = len(batch["items"])
    for done in range(total_items):
        batch = batches.quit_item(conn, bid, st(), None)
        assert batch["progress"]["done"] == done + 1
    assert batch["status"] == "done" and batch["finish_ack_at"] is not None
    assert all(i["ack_text"] == "Handquittung" and i["ack_type"] == "hand" for i in batch["items"])
    assert [i["actual_g"] for i in batch["items"]] == [i["target_g"] for i in batch["items"]]
    assert stock_of(conn, rm["mehl"]) == 10000 - 1000                           # bestandsgeführt: abgebucht
    assert stock_of(conn, rm["wasser"]) is None                                 # ohne Führung unberührt
    assert orders.get_order(conn, order["id"])["status"] == "done"
    # Station sofort frei: nächster Teig geht ohne Abnehmen
    again = orders.create_order(conn, total(recipes["brot"], 1620))
    assert batches.start_dough(conn, again["id"], st(), None, today=TODAY)["status"] == "running"


def test_quit_hand_need_has_no_actual_and_sub_recipe_is_refused(conn, recipes, rm):
    hand_station(conn)
    order = orders.create_order(conn, total(recipes["kuchen"], 2190))
    batch = batches.start_dough(conn, order["id"], st(), None, today=TODAY)
    kinds = {i["name"]: i["kind"] for i in batch["items"]}
    assert kinds["Vanille"] == "hand_need"
    bid = batch["id"]
    batches.select_item(conn, bid, st(position=3), None)
    done = batches.quit_item(conn, bid, st(), None)
    vanille = next(i for i in done["items"] if i["name"] == "Vanille")
    assert vanille["actual_g"] is None and vanille["ack_text"] == "Handquittung"


def test_quit_sub_recipe_row_is_refused(conn, recipes):
    hand_station(conn)
    order = orders.create_order(conn, total(recipes["misch"], 3000))
    batch = batches.start_dough(conn, order["id"], st(), None, today=TODAY)
    sub_row = next(i for i in batch["items"] if i["item_type"] == "sub_recipe")
    batches.select_item(conn, batch["id"], st(position=sub_row["position"]), None)
    with pytest.raises(ConflictError) as exc:
        batches.quit_item(conn, batch["id"], st(), None)
    assert exc.value.code == "is_sub_recipe"


def test_quit_wrong_station_and_done_item(conn, recipes):
    hand_station(conn)
    order = orders.create_order(conn, total(recipes["brot"], 1620))
    batch = batches.start_dough(conn, order["id"], st(), None, today=TODAY)
    with pytest.raises(ConflictError) as exc:
        batches.quit_item(conn, batch["id"], st(2), None)
    assert exc.value.code in ("other_station", "not_hand_mode")
    first = batches.quit_item(conn, batch["id"], st(), None)
    with pytest.raises(ConflictError) as exc:
        batches.quit_item(conn, batch["id"], st(position=first["items"][0]["position"]), None)
    assert exc.value.code == "item_done"


def test_pause_and_resume_work_without_scale(conn, recipes):
    hand_station(conn)
    order = orders.create_order(conn, total(recipes["brot"], 1620))
    batch = batches.start_dough(conn, order["id"], st(), None, today=TODAY)
    batches.quit_item(conn, batch["id"], st(), None)
    paused = batches.pause(conn, batch["id"], st(), None)
    assert paused["status"] == "paused"
    back = batches.resume(conn, batch["id"], st(), None)
    assert back["status"] == "running" and back["progress"]["done"] == 1 and back["resume_mode"] == "tare"


def test_automation_ignores_hand_station(conn, recipes, runner, hub):
    from app.production import automation
    hand_station(conn)
    order = orders.create_order(conn, total(recipes["brot"], 1620))
    batches.start_dough(conn, order["id"], st(), None, today=TODAY)
    hub.put(1, 5000, stable=True)
    runner.clock = runner.clock                                         # keine Pause/Auto-Quittung trotz Wert
    automation.tick(conn, runner)
    assert conn.execute("SELECT status FROM batch").fetchone()[0] == "running"
    assert conn.execute("SELECT COUNT(*) FROM batch_item WHERE ack_type IS NOT NULL").fetchone()[0] == 0


# -- Bestandsvorschau vor dem Anlegen --------------------------------------------------------------------

def test_preview_stock_matches_order_stock_after_creating(conn, recipes, rm):
    from app.raw_materials import update_raw_material
    receipt(conn, rm["mehl"], {"amount_kg": "0,5"})                         # Brot braucht 1 kg Mehl
    update_raw_material(conn, rm["wasser"], {"stock_alert_kg": "10"})
    receipt(conn, rm["wasser"], {"amount_kg": "10,5"})
    payload = total(recipes["brot"], 1620)
    preview = batches.preview_stock(conn, payload)
    by_id = {i["raw_material_id"]: i for i in preview["items"]}
    assert by_id[rm["mehl"]]["stock_status"] == "short" and by_id[rm["mehl"]]["need_g"] == 1000
    assert by_id[rm["wasser"]]["stock_status"] == "alert"
    assert [i["raw_material_id"] for i in preview["short"]] == [rm["mehl"]]
    order = orders.create_order(conn, payload)
    after = {i["raw_material_id"]: (i["need_g"], i["stock_status"])
             for i in batches.order_stock(conn, order["id"])["items"]}
    assert {k: (v["need_g"], v["stock_status"]) for k, v in by_id.items()} == after
    assert conn.execute("SELECT COUNT(*) FROM production_order").fetchone()[0] == 1       # Vorschau legt nichts an


def test_preview_stock_sums_all_doughs_and_sub_recipes(conn, recipes, rm):
    receipt(conn, rm["roggen"], {"amount_kg": "0,2"})                       # Vorteig braucht 500 g Roggen
    preview = batches.preview_stock(conn, total(recipes["misch"], 3000))
    by_id = {i["raw_material_id"]: i for i in preview["items"]}
    assert by_id[rm["roggen"]]["stock_status"] == "short"
    assert preview["items"] and all(i["need_g"] > 0 for i in preview["items"])


def test_preview_stock_rejects_bad_input(conn, recipes):
    with pytest.raises(ValidationError):
        batches.preview_stock(conn, {"recipe_id": recipes["brot"]})
