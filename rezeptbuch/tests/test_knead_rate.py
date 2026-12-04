"""Tests Knet-Erwärmung nach Knetzeit (0.10.74, docs/konzept-knetwaerme.md, Michael 04.12.2026):
ΔT_K = Rate × (langsam + Gewicht × schnell); die ersten 3 gemessenen Teige mit dem Startwert, danach eigener Wert;
Rezept ohne Knetzeit: fester ΔT_K wie bisher; Wasser-Fenster fragt fehlende Knetzeit mit ab."""

import pytest

from app.errors import ValidationError
from app.recipes import get_recipe
from app.water import service
from app.water import settings as ws
from app.water.link import WaterLink

from prod_helpers import clock, hub, recipes, rm, runner, unlock  # noqa: F401  (Fixtures)
from test_water import FakeWater, set_soll, start, weigh


@pytest.fixture
def water():
    return FakeWater()


def temp_row(conn, batch_id):
    return conn.execute("SELECT * FROM dough_temperature WHERE batch_id = ?", (batch_id,)).fetchone()


def set_knead(conn, recipe_id, slow, fast):
    conn.execute("UPDATE recipe_version SET knead_slow_min = ?, knead_fast_min = ? WHERE id = "
                 "(SELECT current_version_id FROM recipe WHERE id = ?)", (slow, fast, recipe_id))


def measured_dough(conn, recipe_id, runner, hub, water, end_c):
    """Ein ganzer Teig: Start, Mehl, Salz, Wasser fertig, Teigendtemperatur."""
    hub.offset[1] = 0                                                          # neuer Kessel, Waage genullt
    data, setup = start(conn, recipe_id, runner, hub, water)
    weigh(conn, data["id"], runner, hub, 1000)
    weigh(conn, data["id"], runner, hub, 20)
    water.set(data["batch_no"], zustand="fertig", ist_l=0.6, progress=None)
    WaterLink(water, broadcast=lambda e: None).poll_once(conn)
    out = service.record_end_temp(conn, data["id"], {"temp_c": end_c})
    conn.execute("UPDATE batch SET finish_ack_at = '2026-12-04T08:00:00Z' WHERE id = ?", (data["id"],))  # Behälter runter
    return data, setup, out


def test_weighted_knead_minutes():
    assert service.knead_minutes(5, 6, 3.0) == 23.0
    assert service.knead_minutes(5, None, 3.0) == 5.0
    assert service.knead_minutes(0, 0, 3.0) is None and service.knead_minutes(None, None, 3.0) is None


def test_start_value_from_settings_times_knead_time(conn, recipes, runner, hub, water, rm):
    ws.save(conn, {"water_raw_material_id": rm["wasser"]})
    set_soll(conn, recipes["brot"], 26, None)                      # Brot: 5 min langsam, 6 min schnell
    data, _ = start(conn, recipes["brot"], runner, hub, water)
    row = temp_row(conn, data["id"])
    assert row["knead_min"] == 23.0 and row["knead_rate"] == 0.3 and row["knead_k"] == 6.9
    assert "Startwert Einstellung (0 von 3 Teigen gemessen)" in service.batch_view(conn, data["id"])["temp"]["knead_source"]


def test_settings_rate_and_fast_weight(conn, recipes, runner, hub, water, rm):
    out = ws.save(conn, {"water_raw_material_id": rm["wasser"], "knead_rate_k_min": "0,25", "knead_fast_weight": 2})
    assert {n["key"]: n["value"] for n in out["numbers"]}["knead_rate_k_min"] == 0.25
    with pytest.raises(ValidationError):
        ws.save(conn, {"knead_fast_weight": 0})
    set_soll(conn, recipes["brot"], 26, None)
    data, _ = start(conn, recipes["brot"], runner, hub, water)
    row = temp_row(conn, data["id"])
    assert row["knead_min"] == 17.0 and row["knead_k"] == 4.25                  # 0,25 × (5 + 2 × 6)


def test_recipe_start_value_is_spread_over_knead_time(conn, recipes, runner, hub, water, rm):
    ws.save(conn, {"water_raw_material_id": rm["wasser"]})
    set_soll(conn, recipes["brot"], 26, 6)
    data, _ = start(conn, recipes["brot"], runner, hub, water)
    row = temp_row(conn, data["id"])
    assert row["knead_rate"] == round(6 / 23, 4) and row["knead_k"] == 6.0


def test_first_three_doughs_use_start_value_then_own_rate(conn, recipes, runner, hub, water, rm):
    ws.save(conn, {"water_raw_material_id": rm["wasser"]})
    set_soll(conn, recipes["brot"], 26, None)
    rates = []
    for end in ("27,0", "28,0", "26,5"):
        data, _, out = measured_dough(conn, recipes["brot"], runner, hub, water, end)
        assert temp_row(conn, data["id"])["knead_rate"] == 0.3                 # Startwert
        assert out["learned_rate"] == round(out["learned_k"] / 23, 4)
        rates.append(out["learned_rate"])
    assert out["rate_count"] == 3 and out["rate_start_doughs"] == 3
    hub.offset[1] = 0
    data, _ = start(conn, recipes["brot"], runner, hub, water)                 # 4. Teig: eigener Wert
    row = temp_row(conn, data["id"])
    mean = round(sum(rates) / 3, 4)
    assert row["knead_rate"] == mean and row["knead_k"] == round(mean * 23, 2)
    assert "eigener Wert (3 Teige)" in service.batch_view(conn, data["id"])["temp"]["knead_source"]
    table = service.table(conn)
    assert table[1]["learned_rate"] == rates[-1] and table[0]["knead_min"] == 23.0


def test_recipe_without_knead_time_keeps_fixed_value(conn, recipes, runner, hub, water, rm):
    ws.save(conn, {"water_raw_material_id": rm["wasser"]})
    set_soll(conn, recipes["brot"], 26, 6)
    set_knead(conn, recipes["brot"], None, 0)
    data, _, out = measured_dough(conn, recipes["brot"], runner, hub, water, "27,0")
    row = temp_row(conn, data["id"])
    assert row["knead_min"] is None and row["knead_rate"] is None and row["knead_k"] == 6.0
    assert out["learned_rate"] is None and out["learned_k"] is not None


def test_window_asks_knead_time_when_missing(conn, recipes, runner, hub, water, rm):
    ws.save(conn, {"water_raw_material_id": rm["wasser"]})
    set_knead(conn, recipes["brot"], None, None)
    data, _ = start(conn, recipes["brot"], runner, hub, water)
    view = service.batch_view(conn, data["id"])
    assert view["choice"] == "ask" and view["knead_missing"] is True
    with pytest.raises(ValidationError):
        service.choose(conn, data["id"], {"mode": "auto", "temp_c": 26, "knead_slow_min": "abc"}, water)
    service.choose(conn, data["id"], {"mode": "auto", "temp_c": 26, "knead_slow_min": "5", "knead_fast_min": "6"}, water)
    r = get_recipe(conn, recipes["brot"])
    assert r["version_no"] == 2 and r["knead_slow_min"] == 5 and r["knead_fast_min"] == 6 and r["dough_temp_c"] == 26.0
    assert temp_row(conn, data["id"])["knead_min"] == 23.0                     # gilt gleich für diesen Teig


def test_window_keeps_existing_knead_time(conn, recipes, runner, hub, water, rm):
    ws.save(conn, {"water_raw_material_id": rm["wasser"]})
    data, _ = start(conn, recipes["brot"], runner, hub, water)
    assert service.batch_view(conn, data["id"])["knead_missing"] is False
    service.choose(conn, data["id"], {"mode": "auto", "temp_c": 26, "knead_slow_min": 9, "knead_fast_min": 9}, water)
    r = get_recipe(conn, recipes["brot"])
    assert (r["knead_slow_min"], r["knead_fast_min"]) == (5, 6)
