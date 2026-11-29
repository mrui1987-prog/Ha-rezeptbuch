import pytest

from conftest import make_config

from app.config import DEFAULT_STRANDS, validate_config
from app.mixing import mix_temperature, plan, seconds_for, warm_temperature


def cfg(mode="mixed_same_valve", **kw):
    c = make_config(mode)
    c.update(kw)
    return validate_config(c)


def strands(**over):
    s = {k: dict(v) for k, v in DEFAULT_STRANDS.items()}
    for name, values in over.items():
        s[name].update(values)
    return s


def keys(items):
    return [m["key"] for m in items]


def test_seconds_for_uses_flow_and_dead_time():
    assert seconds_for({"flow_lpm": 20.0, "dead_s": 0.5}, 10) == pytest.approx(30.5)


def test_heater_formula_18kw():
    c = cfg()
    # 12 °C + 18 kW × 60 ÷ (4.19 × 10 l/min) = 12 + 25.78 → below set point 45 → limited
    t, limited = warm_temperature(c, 10.0)
    assert t == pytest.approx(12 + 18 * 60 / (4.19 * 10))
    assert limited is True
    t, limited = warm_temperature(c, 5.0)            # low flow: set point wins
    assert t == 45.0 and limited is False


def test_tank_temperature():
    c = cfg(warm_source={"type": "tank", "temp": 60.0})
    assert warm_temperature(c, 10.0) == (60.0, False)


def test_mixed_split_and_preflow():
    c = cfg()
    s = strands(warm={"flow_lpm": 8.0, "preflow_l": 0.5})
    t_warm = 12 + 18 * 60 / (4.19 * 8)               # 44.2 °C
    p = plan(c, s, 20.0, 30.0, {"warm": 3})
    assert p["ok"] and not p["needs_confirm"]
    hot = 20 * (30 - 12) / (t_warm - 12)
    warm, cold = p["parts"]
    assert warm["strand"] == "warm" and warm["litres"] == pytest.approx(hot + 0.5)
    assert warm["two_stage"] is False                 # warm always in one go
    assert cold["strand"] == "cold" and cold["litres"] == pytest.approx(20 - hot - 0.5)
    assert cold["two_stage"] is True
    assert p["t_expected"] == pytest.approx(30.0)
    assert "warm_unmeasured" not in keys(p["warnings"])


def test_warm_unmeasured_warning():
    p = plan(cfg(), strands(), 10.0, 20.0, {})
    assert "warm_unmeasured" in keys(p["warnings"])


def test_target_below_cold_needs_confirm():
    p = plan(cfg(), strands(), 10.0, 10.0)
    assert p["needs_confirm"] and p["confirm"]["key"] == "target_below_cold"
    assert [x["strand"] for x in p["parts"]] == ["cold"]


def test_target_above_heater_needs_confirm():
    p = plan(cfg(), strands(), 10.0, 40.0)            # 10 l/min → only 37.8 °C
    assert p["needs_confirm"] and p["confirm"]["key"] == "target_above_heater"
    assert [x["strand"] for x in p["parts"]] == ["warm"] and p["parts"][0]["two_stage"] is False


def test_target_above_tank_needs_confirm():
    p = plan(cfg(warm_source={"type": "tank", "temp": 50.0}), strands(), 10.0, 55.0)
    assert p["confirm"]["key"] == "target_above_warm"


def test_limits_and_hints():
    c = cfg()
    assert keys(plan(c, strands(), 31.0, 20.0)["errors"]) == ["volume_too_much"]
    assert keys(plan(c, strands(), 0, 20.0)["errors"]) == ["volume_invalid"]
    assert keys(plan(c, strands(), True, 20.0)["errors"]) == ["volume_invalid"]
    assert "use_cup" in keys(plan(c, strands(), 0.8, 20.0)["warnings"])
    assert keys(plan(c, strands(), 10.0, None)["errors"]) == ["target_missing"]


def test_two_stage_threshold():
    c = cfg("fixed")
    assert plan(c, strands(), 4.9, 40.0)["parts"][0]["two_stage"] is False
    p = plan(c, strands(), 5.0, 40.0)
    part = p["parts"][0]
    assert part["two_stage"] is True
    assert part["stages"] == pytest.approx([12.0, 3.0])   # 15 s, 80 % / 20 %


def test_fixed_temperature_warning():
    c = cfg("fixed")
    assert "fixed_temp_off" not in keys(plan(c, strands(), 10, 41.5)["warnings"])
    assert "fixed_temp_off" in keys(plan(c, strands(), 10, 43.0)["warnings"])
    assert plan(c, strands(), 10, None)["ok"]


def test_calc_only_without_target_is_cold():
    p = plan(cfg("calc_only"), strands(), 10.0, None)
    assert p["ok"] and [x["strand"] for x in p["parts"]] == ["cold"]


def test_preflow_larger_than_hot_share():
    s = strands(warm={"flow_lpm": 8.0, "preflow_l": 5.0})
    p = plan(cfg(), s, 4.0, 40.0)
    assert "preflow_limits" in keys(p["warnings"])
    assert [x["strand"] for x in p["parts"]] == ["warm"]


def test_mix_temperature():
    assert mix_temperature(10, 5, 40, 10) == pytest.approx(25)
    assert mix_temperature(10, 20, 40, 10) == pytest.approx(40)
    assert mix_temperature(0, 0, 40, 10) == 10
