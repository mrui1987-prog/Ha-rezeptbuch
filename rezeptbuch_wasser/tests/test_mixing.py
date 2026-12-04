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


# ---- 0.1.6: smallest share per strand ----------------------------------------------

def _small_cfg(mode, min_part=0.3):
    c = make_config("mixed_same_valve")
    c["temps"] = {"cold": 17.2, "fixed": 40.0}
    c["warm_source"] = {"type": "instant", "setpoint": 45.0, "power_kw": 18.0, "measured": 40.0}
    c["limits"] = {"min_part_l": min_part, "small_part_mode": mode}
    return validate_config(c)


def _small_strands():
    return strands(warm={"flow_lpm": 10.5, "preflow_l": 2.53})


def test_small_cold_share_left_out_by_default():
    p = plan(_small_cfg(0), _small_strands(), 9, 33.5)
    assert [x["strand"] for x in p["parts"]] == ["warm"]
    assert p["parts"][0]["litres"] == pytest.approx(9)
    assert any(w["key"] == "small_dropped_cold" for w in p["warnings"])
    assert not p["needs_confirm"]
    assert p["t_expected"] == pytest.approx(33.5, abs=0.2)


def test_small_cold_share_by_hand():
    p = plan(_small_cfg(1), _small_strands(), 9, 33.5)
    assert [x["strand"] for x in p["parts"]] == ["warm"]
    assert p["by_hand"]["strand"] == "cold" and p["by_hand"]["litres"] < 0.3
    assert any(w["key"] == "small_by_hand_cold" for w in p["warnings"])


def test_small_share_run_anyway_keeps_old_behaviour():
    p = plan(_small_cfg(2), _small_strands(), 9, 33.5)
    assert [x["strand"] for x in p["parts"]] == ["warm", "cold"]
    assert any(w["key"] == "cold_small" for w in p["warnings"])


def test_small_share_confirm_when_temperature_off():
    p = plan(_small_cfg(0, min_part=3.0), _small_strands(), 9, 30.0)
    assert [x["strand"] for x in p["parts"]] == ["warm"]
    assert p["needs_confirm"] and p["confirm"]["key"] == "small_temp_off"


def test_small_warm_share_left_out():
    s = strands(warm={"flow_lpm": 10.5, "preflow_l": 0.0})
    p = plan(_small_cfg(0), s, 9, 17.5)
    assert [x["strand"] for x in p["parts"]] == ["cold"]
    assert any(w["key"] == "small_dropped_warm" for w in p["warnings"])
