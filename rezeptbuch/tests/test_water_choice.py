"""Tests Wasser-Fenster beim Teigstart (0.10.70, docs/konzept-wasser-anbindung.md 8): Hand oder Automatik,
am Rezept gemerkt, Automatik legt eine neue Version mit Soll-Teigtemperatur an und richtet den Auftrag ein."""

import pytest

from app.errors import ConflictError, ValidationError
from app.production import batches
from app.recipes import get_recipe, save_recipe
from app.recipes.service import set_planning
from app.water import service
from app.water import settings as ws

from prod_helpers import clock, hub, recipes, rm, runner, unlock  # noqa: F401  (Fixtures)
from test_water import FakeWater, start, st, weigh


@pytest.fixture
def water():
    return FakeWater()


def view(conn, batch_id):
    return service.batch_view(conn, batch_id) or {"choice": None, "order": None, "temp": None}


def configured(conn, rm):
    ws.save(conn, {"water_raw_material_id": rm["wasser"]})


def test_undecided_recipe_asks_and_weighs_as_before(conn, recipes, runner, hub, water, rm):
    configured(conn, rm)
    data, setup = start(conn, recipes["brot"], runner, hub, water)
    assert setup is None and water.calls == []
    assert view(conn, data["id"])["choice"] == "ask"
    assert [i["kind"] for i in batches.get_batch(conn, data["id"], runner)["items"]] == ["weigh", "weigh", "weigh"]


def test_no_setting_or_no_water_line_means_no_window(conn, recipes, runner, hub, water, rm):
    data, _ = start(conn, recipes["brot"], runner, hub, water)               # Einstellung „Dosierwasser“ fehlt
    assert service.choice_state(conn, data["id"]) is None
    batches.cancel(conn, data["id"], st(confirm=True), runner)
    configured(conn, rm)
    data, _ = start(conn, recipes["brot"], runner, hub, water)
    weigh(conn, data["id"], runner, hub, 1000)
    weigh(conn, data["id"], runner, hub, 600)                                   # Wasser schon von Hand gewogen
    assert service.choice_state(conn, data["id"]) is None


def test_hand_is_remembered_and_never_asked_again(conn, recipes, runner, hub, water, rm):
    configured(conn, rm)
    data, _ = start(conn, recipes["brot"], runner, hub, water)
    assert service.choose(conn, data["id"], {"mode": "hand"}, water) == "hand"
    assert get_recipe(conn, recipes["brot"])["water_hand"] is True
    assert view(conn, data["id"])["choice"] == "hand"                          # Station bietet „Automatik einrichten“
    assert water.calls == []
    batches.cancel(conn, data["id"], st(confirm=True), runner)
    data2, setup = start(conn, recipes["brot"], runner, hub, water)
    assert setup is None and view(conn, data2["id"])["choice"] == "hand"
    assert not [c for c in water.calls if c[0] == "submit"]


def test_hand_wins_over_an_old_target_temperature(conn, recipes, runner, hub, water, rm):
    configured(conn, rm)
    conn.execute("UPDATE recipe_version SET dough_temp_c = 26 WHERE id = "
                 "(SELECT current_version_id FROM recipe WHERE id = ?)", (recipes["brot"],))
    set_planning(conn, recipes["brot"], {"water_hand": True})
    data, setup = start(conn, recipes["brot"], runner, hub, water)
    assert setup is None and service.choice_state(conn, data["id"]) == "hand"


def test_automatic_saves_new_version_and_sets_up_this_dough(conn, recipes, runner, hub, water, rm):
    configured(conn, rm)
    data, _ = start(conn, recipes["brot"], runner, hub, water)
    assert get_recipe(conn, recipes["brot"])["version_no"] == 1
    assert service.choose(conn, data["id"], {"mode": "auto", "temp_c": "26,5"}, water, station_name="Waage 1") == "auto"
    r = get_recipe(conn, recipes["brot"])
    assert r["version_no"] == 2 and r["dough_temp_c"] == 26.5 and r["water_hand"] is False   # gewogen → neue Version
    old = conn.execute("SELECT dough_temp_c FROM recipe_version WHERE recipe_id = ? AND version_no = 1",
                       (recipes["brot"],)).fetchone()
    assert old["dough_temp_c"] is None
    assert [c[1]["menge_l"] for c in water.calls if c[0] == "submit"] == [0.6]
    row = conn.execute("SELECT target_c FROM dough_temperature WHERE batch_id = ?", (data["id"],)).fetchone()
    assert row["target_c"] == 26.5
    v = view(conn, data["id"])
    assert v["choice"] is None and v["order"]["state"] == "open"
    assert next(i for i in batches.get_batch(conn, data["id"], runner)["items"] if i["position"] == 2)["kind"] == "water"
    with pytest.raises(ConflictError) as exc:                                   # nur einmal
        service.choose(conn, data["id"], {"mode": "auto", "temp_c": 25}, water)
    assert exc.value.code == "no_water_choice"


def test_next_dough_of_that_recipe_runs_automatic_without_asking(conn, recipes, runner, hub, water, rm):
    configured(conn, rm)
    data, _ = start(conn, recipes["brot"], runner, hub, water)
    service.choose(conn, data["id"], {"mode": "auto", "temp_c": 26}, water)
    batches.cancel(conn, data["id"], st(confirm=True), runner)
    data2, setup = start(conn, recipes["brot"], runner, hub, water)
    assert setup is not None and setup["state"] == "open" and view(conn, data2["id"])["choice"] is None


def test_automatic_from_remembered_hand_switches_flag_off(conn, recipes, runner, hub, water, rm):
    configured(conn, rm)
    data, _ = start(conn, recipes["brot"], runner, hub, water)
    service.choose(conn, data["id"], {"mode": "hand"}, water)
    service.choose(conn, data["id"], {"mode": "auto", "temp_c": 25}, water)
    r = get_recipe(conn, recipes["brot"])
    assert r["water_hand"] is False and r["dough_temp_c"] == 25.0
    assert view(conn, data["id"])["order"]["state"] == "open"


def test_choice_validation(conn, recipes, runner, hub, water, rm):
    configured(conn, rm)
    data, _ = start(conn, recipes["brot"], runner, hub, water)
    for bad in ({"mode": "x"}, {}, {"mode": "auto"}, {"mode": "auto", "temp_c": "80"}, {"mode": "auto", "temp_c": "abc"}):
        with pytest.raises(ValidationError):
            service.choose(conn, data["id"], bad, water)
    assert get_recipe(conn, recipes["brot"])["version_no"] == 1 and view(conn, data["id"])["choice"] == "ask"


def test_automatic_with_unreachable_water_still_saves_and_weighs_by_hand(conn, recipes, runner, hub, water, rm):
    configured(conn, rm)
    data, _ = start(conn, recipes["brot"], runner, hub, water)
    water.down = True
    service.choose(conn, data["id"], {"mode": "auto", "temp_c": 26}, water)
    assert get_recipe(conn, recipes["brot"])["dough_temp_c"] == 26.0
    assert view(conn, data["id"])["order"]["state"] == "hand"


def test_saving_a_target_temperature_in_the_recipe_mask_switches_hand_off(conn, recipes):
    set_planning(conn, recipes["brot"], {"water_hand": True})
    with pytest.raises(ValidationError):
        set_planning(conn, recipes["brot"], {"water_hand": "ja"})
    r = get_recipe(conn, recipes["brot"])
    assert r["water_hand"] is True
    data = {"name": r["name"], "knead_slow_min": 5, "knead_fast_min": 6, "note": r["note"], "note_display": "end",
            "items": [{"type": "raw_material", "raw_material_id": i["raw_material"]["id"], "amount_g": i["amount_g"]}
                      for i in r["items"]], "dough_temp_c": "26"}
    save_recipe(conn, recipes["brot"], data, revision=r["revision"], version_mode="overwrite")
    assert get_recipe(conn, recipes["brot"])["water_hand"] is False
