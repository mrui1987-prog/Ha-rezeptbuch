"""Tests W-B Teil 2: Anbindung des Wasser-Add-ons im Rezeptserver (docs/konzept-wasser-anbindung.md 3, 5).

Rechnung (Konzept-Beispiele), Vorgaben der Wärmekapazität, Einstellungen, Teigstart mit Auftrag und Eiszeile,
Wasserzeile beim Wiegen übersprungen, Übernahme von ``fertig``/``gestoppt``, Hand bei fehlender Antwort,
Teigabbruch, Teigendtemperatur und ΔT_K lernen.
"""

import json
from datetime import date, timedelta

import pytest

from app.errors import ConflictError, ValidationError
from app.production import batches, orders
from app.raw_materials import scanner
from app.raw_materials.service import get_raw_material, update_raw_material
from app.recipes import get_recipe
from app.water import calc, heat, service
from app.water import settings as ws
from app.water.client import WaterRefused, WaterUnavailable
from app.water.link import WaterLink

from prod_helpers import clock, hub, recipes, rm, runner, unlock  # noqa: F401  (Fixtures)

TODAY = "2026-12-02"


class FakeWater:
    """Attrappe der Auftrags-API von Wasser 0.1.5."""

    def __init__(self, t_min=15.0, t_max=45.0):
        self.range = {"mode": "mix", "dosing": True, "t_min": t_min, "t_max": t_max, "t_fixed": None,
                      "locked": False, "busy": False, "queue": 0}
        self.orders: dict[str, dict] = {}
        self.calls: list[tuple] = []
        self.down = False

    def _check(self):
        if self.down:
            raise WaterUnavailable("timeout")

    def supply_range(self, volume_l):
        self._check()
        self.calls.append(("range", round(volume_l, 3)))
        return dict(self.range)

    def submit(self, order):
        self._check()
        self.calls.append(("submit", dict(order)))
        if order["id"] in self.orders:
            return dict(self.orders[order["id"]])
        self.orders[order["id"]] = {**order, "zustand": "bereit", "platz": 1, "strang": "warm", "progress": None}
        return dict(self.orders[order["id"]])

    def get(self, order_id):
        self._check()
        if order_id not in self.orders:
            raise WaterRefused(404, "order_unknown", "unbekannt")
        return dict(self.orders[order_id])

    def step(self, order_id, step):
        self._check()
        o = self.orders[order_id]
        if (step, o["zustand"]) not in (("start", "bereit"), ("kalt", "bereit_kalt")):
            raise WaterRefused(409, "order_state", "falscher Schritt")
        o["zustand"] = "laeuft"
        return dict(o)

    def discard(self, order_id):
        self._check()
        self.calls.append(("discard", order_id))
        o = self.orders[order_id]
        if o["zustand"] in ("laeuft", "bereit_kalt"):
            raise WaterRefused(409, "order_running", "läuft")
        if o["zustand"] in ("wartet", "bereit"):
            o["zustand"] = "verworfen"
        return dict(o)

    def set(self, order_id, **values):
        self.orders[order_id].update(values)


def total(recipe_id, grams, **kw):
    return {"recipe_id": recipe_id, "basis_type": "total", "value": grams, "planned_date": TODAY, **kw}


def st(station=1, **kw):
    return {"station": station, **kw}


def set_soll(conn, recipe_id, temp=26.0, knead=6.0):
    conn.execute("UPDATE recipe_version SET dough_temp_c = ?, knead_rise_k = ? WHERE id = "
                 "(SELECT current_version_id FROM recipe WHERE id = ?)", (temp, knead, recipe_id))


@pytest.fixture
def water():
    return FakeWater()


@pytest.fixture
def cold_store(conn, rm):
    """Mehl im Lagerort „Mehllager“ mit fester Temperatur 15 °C."""
    loc = scanner.create_location(conn, {"name": "Mehllager", "temperature_c": "15"})
    update_raw_material(conn, rm["mehl"], {"location1_id": loc["id"]})
    return loc


def start(conn, recipe_id, runner, hub, water, grams=1620):
    order = orders.create_order(conn, total(recipe_id, grams))
    hub.put(1, 0)
    data = batches.start_dough(conn, order["id"], st(), runner, today=TODAY)
    return data, service.setup_batch(conn, data["id"], water)


def weigh(conn, batch_id, runner, hub, grams):
    hub.put(1, (hub.gross.get(1) or 0) + grams)
    return batches.ack_weighed(conn, batch_id, st(), runner)


# -- Rechnung ------------------------------------------------------------------------------------

def test_concept_example_water_temperature():
    # Konzept 3.1: 10 kg Mehl 18 °C + 6,5 l, Soll 26 °C, ΔT_K 6 K → ≈ 21,25 °C
    p = calc.plan([calc.Part(10, 1.7, 18)], 6.5, 26, 6, 15, 45)
    assert p.case == "ok" and p.ice_kg == 0 and p.water_temp_c == 21.2
    assert round(p.raw_temp_c, 2) == 21.25


def test_concept_summer_example_needs_ice():
    # Konzept 3.1: 10 kg Mehl 28 °C + 6,5 l, Soll 24 °C, ΔT_K 8 K, T_Kalt 17,2 °C → ≈ 0,57 kg Eis, 5,93 l kalt
    p = calc.plan([calc.Part(10, 1.7, 28)], 6.5, 24, 8, 17.2, 45, ice_temp_c=-5)
    assert p.case == "ice" and round(p.raw_temp_c, 1) == 8.5
    assert round(p.ice_kg, 2) == 0.57 and round(p.water_kg, 2) == 5.93 and p.water_temp_c == 17.2
    assert p.expected_c == 24.0                         # mit dem Eis wird das Soll genau erreicht


def test_too_warm_runs_t_max_with_expected_temperature():
    p = calc.plan([calc.Part(10, 1.7, 5)], 6.5, 30, 2, 15, 35)
    assert p.case == "too_warm" and p.water_temp_c == 35 and p.expected_c < 30 and p.notes


def test_without_ice_material_only_warning():
    p = calc.plan([calc.Part(10, 1.7, 28)], 6.5, 24, 8, 17.2, 45, ice_available=False)
    assert p.case == "no_ice" and p.ice_kg == 0 and p.water_temp_c == 17.2 and p.expected_c > 24


def test_fixed_ice_counts_and_mix_temperature_roundtrip():
    parts = [calc.Part(10, 1.7, 28)]
    p = calc.plan(parts, 6.0, 24, 8, 10, 45, fixed_ice_kg=0.5, ice_temp_c=-5)
    assert p.case == "ok"
    mix = calc.mix_temperature(parts, 6.0, p.raw_temp_c, 0.5, -5)
    assert round(mix, 6) == 16.0                      # Soll − ΔT_K


def test_heat_capacity_defaults_by_kind():
    assert heat.default_kind("Weizenmehl 550", "flour") == ("Mehl/Schrot", 1.7)
    assert heat.default_kind("Wasser", "standard")[1] == 4.19
    assert heat.default_kind("Vollmilch", "standard")[1] == 3.9
    assert heat.default_kind("Vollei", "standard")[1] == 3.2
    assert heat.default_kind("Butter", "standard")[1] == 2.0
    assert heat.default_kind("Zucker fein", "standard")[1] == 1.25
    assert heat.default_kind("Speisesalz", "standard")[1] == 0.9
    assert heat.default_kind("Hefe frisch", "standard")[1] == 3.0
    assert heat.default_kind("Scherbeneis", "standard")[1] == 2.1
    assert heat.default_kind("Reis gekocht", "standard") == heat.FALLBACK       # „Reis“ ist kein Eis
    assert heat.default_kind("Einkorn", "standard") == heat.FALLBACK            # „Ei…“ ist kein Ei


def test_raw_material_heat_capacity_and_location_temperature(conn, rm):
    data = get_raw_material(conn, rm["mehl"])
    assert data["heat_capacity"] is None and data["heat_effective"] == 1.7 and data["heat_kind"] == "Mehl/Schrot"
    update_raw_material(conn, rm["mehl"], {"heat_capacity": "1,55"})
    assert get_raw_material(conn, rm["mehl"])["heat_effective"] == 1.55
    update_raw_material(conn, rm["mehl"], {"heat_capacity": ""})
    assert get_raw_material(conn, rm["mehl"])["heat_capacity"] is None
    with pytest.raises(ValidationError):
        update_raw_material(conn, rm["mehl"], {"heat_capacity": "20"})
    loc = scanner.create_location(conn, {"name": "Kühlung", "temperature_c": "4,5"})
    assert loc["temperature_c"] == 4.5
    assert scanner.update_location(conn, loc["id"], {"temperature_c": ""})["temperature_c"] is None
    with pytest.raises(ValidationError):
        scanner.update_location(conn, loc["id"], {"temperature_c": "99"})


def test_recipe_version_target_temperature_kept_when_not_sent(conn, recipes):
    from app.recipes import save_recipe
    r = get_recipe(conn, recipes["brot"])
    data = {"name": r["name"], "knead_slow_min": 5, "knead_fast_min": 6, "note": r["note"], "note_display": "end",
            "items": [{"type": "raw_material", "raw_material_id": i["raw_material"]["id"], "amount_g": i["amount_g"]}
                      for i in r["items"]], "dough_temp_c": "26,5", "knead_rise_k": "7"}
    save_recipe(conn, recipes["brot"], data, revision=r["revision"], version_mode="overwrite")
    r = get_recipe(conn, recipes["brot"])
    assert r["dough_temp_c"] == 26.5 and r["knead_rise_k"] == 7.0
    data.pop("dough_temp_c"), data.pop("knead_rise_k")                       # ältere Aufrufer: Werte bleiben
    assert save_recipe(conn, recipes["brot"], data, revision=r["revision"])["save_result"]["result"] == "unchanged"
    with pytest.raises(ValidationError):
        save_recipe(conn, recipes["brot"], {**data, "dough_temp_c": "80"}, revision=r["revision"])


# -- Einstellungen -------------------------------------------------------------------------------

def test_settings_defaults_and_validation(conn, rm):
    s = ws.load(conn)
    assert s["water_raw_material_id"] is None and s["ice_temp_c"] == -5 and s["water_t_min_c"] == 17
    assert s["water_t_max_c"] == 40
    ice = rm["vanille"]
    out = ws.save(conn, {"water_raw_material_id": rm["wasser"], "ice_raw_material_id": ice, "ice_temp_c": "-6,5"})
    assert out["active"] and ws.load(conn)["ice_temp_c"] == -6.5
    with pytest.raises(ValidationError):
        ws.save(conn, {"ice_raw_material_id": rm["wasser"]})                  # beide gleich
    with pytest.raises(ValidationError):
        ws.save(conn, {"water_t_min_c": "45"})                                # T_min ≥ T_max
    ws.save(conn, {"water_raw_material_id": None})
    assert ws.load(conn)["water_raw_material_id"] is None


# -- Teigstart -----------------------------------------------------------------------------------

def test_no_setting_or_no_target_keeps_everything_as_before(conn, recipes, runner, hub, water, rm):
    data, setup = start(conn, recipes["brot"], runner, hub, water)
    assert setup is None and water.calls == []
    batches.cancel(conn, data["id"], st(confirm=True), runner)
    ws.save(conn, {"water_raw_material_id": rm["wasser"]})
    data, setup = start(conn, recipes["brot"], runner, hub, water)              # ohne Soll-Teigtemperatur
    assert setup is None and water.calls == []
    assert [i["kind"] for i in data["items"]] == ["weigh", "weigh", "weigh"]


def test_start_sends_order_and_skips_water_line(conn, recipes, runner, hub, water, rm, cold_store):
    ws.save(conn, {"water_raw_material_id": rm["wasser"]})
    set_soll(conn, recipes["brot"], 26, 6)
    data, setup = start(conn, recipes["brot"], runner, hub, water)
    # Mehl 1 kg 15 °C (Lagerort), Salz 20 g 20 °C (Backstube), Wasser 0,6 l → T_Wasser ≈ 23,4 °C
    assert setup["state"] == "open" and setup["water_temp_c"] == 23.4 and setup["ice_g"] == 0
    sent = [c[1] for c in water.calls if c[0] == "submit"][0]
    assert sent == {"id": data["batch_no"], "teig": "Weißbrot · Teig 1", "station": "Waage 1", "menge_l": 0.6,
                    "temp_c": 23.4}
    b = batches.get_batch(conn, data["id"], runner)
    water_item = next(i for i in b["items"] if i["position"] == 2)
    assert water_item["kind"] == "water"
    assert b["current_position"] == 1
    b = weigh(conn, data["id"], runner, hub, 1000)
    assert b["current_position"] == 3                                         # Wasser übersprungen
    b = weigh(conn, data["id"], runner, hub, 20)
    assert b["status"] == "running" and b["current_position"] == 2            # Teig wartet auf das Wasser
    for func in (batches.ack_weighed, batches.ack_hand, batches.quit_item):
        with pytest.raises(ConflictError):
            func(conn, data["id"], st(position=2), runner)
    with pytest.raises(ConflictError) as exc:
        batches.skip_item(conn, data["id"], st(position=2, confirm=True), runner)
    assert exc.value.code == "water_dosed"
    assert service.setup_batch(conn, data["id"], water) is None              # kein zweiter Auftrag


def test_water_finished_becomes_actual_and_learns_knead(conn, recipes, runner, hub, water, rm, cold_store):
    ws.save(conn, {"water_raw_material_id": rm["wasser"]})
    set_soll(conn, recipes["brot"], 26, 6)
    data, _ = start(conn, recipes["brot"], runner, hub, water)
    weigh(conn, data["id"], runner, hub, 1000)
    weigh(conn, data["id"], runner, hub, 20)
    link = WaterLink(water, broadcast=lambda e: events.append(e))
    events = []
    water.set(data["batch_no"], zustand="laeuft", strang="warm", progress={"total": {"est": 0.31}})
    link.poll_once(conn)
    assert link.live(data["id"])["progress_l"] == 0.3 and events[-1]["type"] == "water"
    water.set(data["batch_no"], zustand="fertig", ist_l=0.598, progress=None)
    link.poll_once(conn)
    b = batches.get_batch(conn, data["id"], runner)
    w = next(i for i in b["items"] if i["position"] == 2)
    assert w["actual_g"] == 598 and w["ack_text"] == "Wasser-Add-on" and b["status"] == "done"
    assert any(e.get("event") == "water_done" for e in events)
    view = service.batch_view(conn, data["id"])
    assert view["order"]["state"] == "done" and view["temp"]["missing"] is True
    # Teigendtemperatur 27,0 °C → ΔT_K = 27,0 − Mischtemperatur aus den Ist-Werten
    out = service.record_end_temp(conn, data["id"], {"temp_c": "27,0"})
    mix = (1.7 * 15 + 0.02 * 0.9 * 20 + 0.598 * 4.19 * 23.4) / (1.7 + 0.02 * 0.9 + 0.598 * 4.19)
    assert out["end_temp_c"] == 27.0 and out["learned_k"] == round(27.0 - mix, 2)
    assert out["learned_mean_k"] == out["learned_k"] and out["learned_count"] == 1
    assert service.batch_view(conn, data["id"])["temp"]["missing"] is False
    assert service.knead_for(conn, recipes["brot"], 6, 6)[0] == out["learned_k"]
    rows = service.table(conn)
    assert rows[0]["batch_no"] == data["batch_no"] and rows[0]["end_temp_c"] == 27.0


def test_end_temperature_later_and_correctable_0_10_84(conn, recipes, runner, hub, water, rm):
    """M10-26: Teigtemperatur jederzeit nach dem Abwiegen eintragen, falschen Wert korrigieren (lernt neu)."""
    ws.save(conn, {"water_raw_material_id": rm["wasser"]})
    set_soll(conn, recipes["brot"])
    water.down = True
    data, setup = start(conn, recipes["brot"], runner, hub, water)
    assert setup["state"] == "hand"
    with pytest.raises(ConflictError):
        service.record_end_temp(conn, data["id"], {"temp_c": 27})            # erst nach der letzten Zutat
    for grams in (1000, 600, 20):
        b = weigh(conn, data["id"], runner, hub, grams)
    assert b["status"] == "done"
    assert service.batch_view(conn, data["id"])["temp"]["missing"] is True
    assert service.learned_knead(conn, recipes["brot"]) == (None, 0)
    with pytest.raises(ValidationError):
        service.record_end_temp(conn, data["id"], {"skip": True})            # Überspringen gibt es nicht mehr
    first = service.record_end_temp(conn, data["id"], {"temp_c": "27,0"})
    assert first["end_temp_c"] == 27.0 and service.batch_view(conn, data["id"])["temp"]["missing"] is False
    second = service.record_end_temp(conn, data["id"], {"temp_c": "29,5"})   # Korrektur
    assert second["end_temp_c"] == 29.5
    if first["learned_k"] is not None:
        assert second["learned_k"] != first["learned_k"]
        assert service.learned_knead(conn, recipes["brot"])[1] == 1          # ein Teig, neu gelernt
    with pytest.raises(ValidationError):
        service.record_end_temp(conn, data["id"], {"temp_c": 99})


def test_recent_dough_temperatures_today_and_yesterday_0_10_84(conn, recipes, runner, hub, water, rm):
    ws.save(conn, {"water_raw_material_id": rm["wasser"]})
    set_soll(conn, recipes["brot"])
    water.down = True
    data, _ = start(conn, recipes["brot"], runner, hub, water)
    assert service.recent(conn) == []                                          # noch nicht fertig gewogen
    for grams in (1000, 600, 20):
        weigh(conn, data["id"], runner, hub, grams)
    day = date(int(data["batch_no"][:4]), int(data["batch_no"][4:6]), int(data["batch_no"][6:8]))
    rows = service.recent(conn, today=day)
    assert [r["batch_id"] for r in rows] == [data["id"]] and rows[0]["end_temp_c"] is None
    assert rows[0]["recipe_name"] and rows[0]["dough_index"] == 1
    assert [r["batch_id"] for r in service.recent(conn, today=day + timedelta(days=1))] == [data["id"]]   # gestern
    assert service.recent(conn, today=day + timedelta(days=2)) == []
    service.record_end_temp(conn, data["id"], {"temp_c": 27})
    assert service.recent(conn, today=day)[0]["end_temp_c"] == 27.0


def test_too_cold_needed_inserts_ice_line_after_water(conn, recipes, runner, hub, water, rm):
    ice = rm["vanille"]                                                       # irgendein Rohstoff als Scherbeneis
    conn.execute("UPDATE raw_material SET name = 'Scherbeneis', tolerance_value = 20 WHERE id = ?", (ice,))
    ws.save(conn, {"water_raw_material_id": rm["wasser"], "ice_raw_material_id": ice, "bakery_temp_c": "28"})
    set_soll(conn, recipes["brot"], 22, 8)
    water.range.update(t_min=17.2)
    data, setup = start(conn, recipes["brot"], runner, hub, water, grams=16200)   # 10 kg Mehl, 6 l, 200 g Salz
    assert setup["case"] == "ice" and setup["ice_g"] > 0 and setup["water_temp_c"] == 17.2
    b = batches.get_batch(conn, data["id"], runner)
    names = [i["name"] for i in b["items"]]
    assert names == ["Weizenmehl 550", "Wasser", "Scherbeneis", "Salz"]       # Eis direkt hinter dem Wasser
    w = b["items"][1]
    assert w["target_g"] == 6000 - setup["ice_g"] and w["kind"] == "water"
    sent = [c[1] for c in water.calls if c[0] == "submit"][0]
    assert sent["menge_l"] == round((6000 - setup["ice_g"]) / 1000, 2) and sent["temp_c"] == 17.2
    assert b["items"][2]["kind"] == "weigh" and b["items"][2]["target_g"] == setup["ice_g"]
    b = weigh(conn, data["id"], runner, hub, 10000)
    assert b["current_position"] == b["items"][2]["position"]                # nach dem Mehl das Eis, nicht Salz


def test_too_warm_sends_t_max_with_warning(conn, recipes, runner, hub, water, rm):
    ws.save(conn, {"water_raw_material_id": rm["wasser"], "bakery_temp_c": "5"})
    set_soll(conn, recipes["brot"], 32, 2)
    water.range.update(t_max=35)
    data, setup = start(conn, recipes["brot"], runner, hub, water)
    assert setup["case"] == "too_warm" and setup["water_temp_c"] == 35 and "Erwartete Teigtemperatur" in setup["warning"]
    assert service.batch_view(conn, data["id"])["temp"]["warning"] == setup["warning"]


def test_unreachable_water_is_weighed_by_hand(conn, recipes, runner, hub, water, rm):
    ws.save(conn, {"water_raw_material_id": rm["wasser"]})
    set_soll(conn, recipes["brot"])
    water.down = True
    data, setup = start(conn, recipes["brot"], runner, hub, water)
    assert setup["state"] == "hand" and "antwortet nicht" in setup["message"]
    view = service.batch_view(conn, data["id"])
    assert view["temp"]["range_source"] == "fallback" and view["temp"]["t_min"] == 17
    b = batches.get_batch(conn, data["id"], runner)
    assert [i["kind"] for i in b["items"]] == ["weigh", "weigh", "weigh"]


def test_poll_without_answer_switches_waiting_order_to_hand(conn, recipes, runner, hub, water, rm, clock):
    ws.save(conn, {"water_raw_material_id": rm["wasser"]})
    set_soll(conn, recipes["brot"])
    data, _ = start(conn, recipes["brot"], runner, hub, water)
    link = WaterLink(water, clock=clock)
    water.down = True
    link.poll_once(conn)
    assert link.live(data["id"])["offline"] is True and service.order_row(conn, data["id"])["state"] == "open"
    clock.advance(16)
    link.poll_once(conn)
    assert service.order_row(conn, data["id"])["state"] == "hand"


def test_stopped_water_counts_as_partial_rest_by_hand(conn, recipes, runner, hub, water, rm):
    ws.save(conn, {"water_raw_material_id": rm["wasser"]})
    set_soll(conn, recipes["brot"])
    data, _ = start(conn, recipes["brot"], runner, hub, water)
    water.set(data["batch_no"], zustand="gestoppt", ist_l=0.25)
    WaterLink(water).poll_once(conn)
    w = service.order_row(conn, data["id"])
    assert w["state"] == "hand" and "0,25 l" in w["message"]
    b = batches.select_item(conn, data["id"], st(position=2), runner)
    item = next(i for i in b["items"] if i["position"] == 2)
    assert item["kind"] == "weigh" and item["partial_g"] == 250
    b = weigh(conn, data["id"], runner, hub, 350)                              # Rest 350 g → 600 g gesamt
    assert next(i for i in b["items"] if i["position"] == 2)["actual_g"] == 600


def test_step_and_hand_buttons(conn, recipes, runner, hub, water, rm):
    ws.save(conn, {"water_raw_material_id": rm["wasser"]})
    set_soll(conn, recipes["brot"])
    data, _ = start(conn, recipes["brot"], runner, hub, water)
    with pytest.raises(ConflictError) as exc:
        service.step(conn, data["id"], {"action": "kalt"}, water)             # falscher Schritt → 409
    assert exc.value.code == "water_state"
    assert service.step(conn, data["id"], {"action": "start"}, water)["zustand"] == "laeuft"
    with pytest.raises(ConflictError) as exc:
        service.step(conn, data["id"], {"action": "hand", "confirm": True}, water)
    assert exc.value.code == "water_running"
    water.set(data["batch_no"], zustand="bereit")
    with pytest.raises(ConflictError) as exc:
        service.step(conn, data["id"], {"action": "hand"}, water)
    assert exc.value.code == "confirm_required"
    assert service.step(conn, data["id"], {"action": "hand", "confirm": True}, water)["event"] == "water_hand"
    assert service.order_row(conn, data["id"])["state"] == "hand"


def test_cancel_discards_order_but_not_while_running(conn, recipes, runner, hub, water, rm):
    ws.save(conn, {"water_raw_material_id": rm["wasser"]})
    set_soll(conn, recipes["brot"])
    data, _ = start(conn, recipes["brot"], runner, hub, water)
    water.set(data["batch_no"], zustand="laeuft")
    service.apply_remote(conn, data["id"], water.get(data["batch_no"]))
    with pytest.raises(ConflictError) as exc:
        service.check_cancel(conn, data["id"])
    assert exc.value.code == "water_running"
    water.set(data["batch_no"], zustand="bereit")
    service.apply_remote(conn, data["id"], water.get(data["batch_no"]))
    service.check_cancel(conn, data["id"])
    batches.cancel(conn, data["id"], st(confirm=True), runner)
    service.discard(conn, data["id"], water)
    assert ("discard", data["batch_no"]) in water.calls
    assert service.order_row(conn, data["id"])["state"] == "discarded"
    assert water.orders[data["batch_no"]]["zustand"] == "verworfen"


def test_finished_water_waits_while_dough_paused(conn, recipes, runner, hub, water, rm):
    ws.save(conn, {"water_raw_material_id": rm["wasser"]})
    set_soll(conn, recipes["brot"])
    data, _ = start(conn, recipes["brot"], runner, hub, water)
    batches.pause(conn, data["id"], st(), runner)
    water.set(data["batch_no"], zustand="fertig", ist_l=0.6)
    link = WaterLink(water)
    link.poll_once(conn)
    assert service.order_row(conn, data["id"])["state"] == "open"
    hub.put(1, 0)
    batches.resume(conn, data["id"], st(), runner)
    link.poll_once(conn)
    assert service.order_row(conn, data["id"])["state"] == "done"


def test_calc_doc_is_stored(conn, recipes, runner, hub, water, rm):
    ws.save(conn, {"water_raw_material_id": rm["wasser"]})
    set_soll(conn, recipes["brot"])
    data, _ = start(conn, recipes["brot"], runner, hub, water)
    row = conn.execute("SELECT * FROM dough_temperature WHERE batch_id = ?", (data["id"],)).fetchone()
    doc = json.loads(row["calc_json"])
    assert [p["name"] for p in doc["parts"]] == ["Weizenmehl 550", "Salz"]
    assert doc["water_positions"] == [2]
    assert doc["knead_source"] == "0,26 K/min × 23 min, Startwert Rezept (0 von 3 Teigen gemessen)"   # 6 K ÷ (5 + 3 × 6)
