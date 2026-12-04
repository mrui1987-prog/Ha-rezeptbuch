"""Mixing and time calculation (no water, no Home Assistant).

Model per strand: litres = flow × (seconds − dead time) ÷ 60 − offset, litres
already in scale litres (1 l = 1 kg, density is inside the strand's correction
factor; the offset is what the counter shows more than the scale per opening).
The flow is the gross flow (counter × factor per minute).
"""

from __future__ import annotations

WATER_HEAT = 4.19  # kJ/(kg·K)
EPS = 1e-9


def msg(key: str, **params) -> dict:
    return {"key": key, "params": params}


def seconds_for(cal: dict, litres: float) -> float:
    """Commanded opening time for ``litres`` on a strand."""
    return cal["dead_s"] + (litres + cal.get("offset_l", 0.0)) / cal["flow_lpm"] * 60.0


def litres_for(cal: dict, seconds: float) -> float:
    gross = max(0.0, seconds - cal["dead_s"]) * cal["flow_lpm"] / 60.0
    return max(0.0, gross - cal.get("offset_l", 0.0))


def effective_preflow(cal: dict, minutes_since_warm: float | None) -> float:
    """Warm preflow depending on the history of the pipe (0.1.1, point 2).

    ``minutes_since_warm`` is None when the pipe is cold (last opening was cold
    or there was none). With ``cooldown_min`` = 0 the history is ignored.
    """
    cold = cal["preflow_l"]
    cooldown = cal.get("cooldown_min", 0.0)
    if cooldown <= 0 or minutes_since_warm is None:
        return cold
    share = min(1.0, max(0.0, minutes_since_warm) / cooldown)
    hot = cal.get("preflow_hot_l", 0.0)
    return hot + (cold - hot) * share


def warm_temperature(cfg: dict, warm_flow_lpm: float) -> tuple[float, bool]:
    """Effective warm temperature and whether the heater's power limits it (WD-3).

    A warm temperature measured at the outlet replaces the estimate (0.1.1)."""
    ws = cfg["warm_source"]
    if ws.get("measured") is not None:
        return ws["measured"], False
    if ws["type"] == "tank":
        return ws["temp"], False
    cold = cfg["temps"]["cold"]
    by_power = cold + ws["power_kw"] * 60.0 / (WATER_HEAT * warm_flow_lpm)
    if by_power < ws["setpoint"]:
        return by_power, True
    return ws["setpoint"], False


def mix_temperature(volume: float, hot_litres: float, t_warm: float, t_cold: float) -> float:
    if volume <= EPS:
        return t_cold
    hot = min(max(hot_litres, 0.0), volume)
    return (hot * t_warm + (volume - hot) * t_cold) / volume


def _part(strand: str, litres: float, cal: dict, limits: dict, single: bool) -> dict:
    seconds = seconds_for(cal, litres)
    two_stage = (not single) and litres >= limits["two_stage_min_l"]
    stages = [seconds * limits["stage1_share"], seconds * (1 - limits["stage1_share"])] if two_stage else [seconds]
    return {"strand": strand, "litres": litres, "seconds": seconds,
            "two_stage": two_stage, "stages": stages}


def plan(cfg: dict, strands: dict, volume: float, target: float | None,
         measured: dict | None = None, minutes_since_warm: float | None = None) -> dict:
    """Split ``volume`` litres at ``target`` °C into parts per strand.

    Returns ``ok`` (no errors), ``parts``, ``warnings``, ``errors``,
    ``needs_confirm`` (target outside cold…warm, WD-9 b) and temperatures.
    """
    limits = cfg["limits"]
    mode = cfg["mode"]
    measured = measured or {}
    out = {"mode": mode, "volume": volume, "target": target, "parts": [],
           "warnings": [], "errors": [], "needs_confirm": False, "confirm": None,
           "t_cold": cfg["temps"]["cold"], "t_warm": None, "t_expected": None,
           "preflow": None, "minutes_since_warm": minutes_since_warm}
    if not isinstance(volume, (int, float)) or isinstance(volume, bool) or volume <= 0:
        out["errors"].append(msg("volume_invalid"))
        return _finish(out)
    if volume > limits["max_volume_l"] + EPS:
        out["errors"].append(msg("volume_too_much", max=limits["max_volume_l"]))
        return _finish(out)
    if volume < limits["cup_hint_l"]:
        out["warnings"].append(msg("use_cup", limit=limits["cup_hint_l"]))

    if mode == "fixed":
        t_fixed = cfg["temps"]["fixed"]
        out["t_warm"] = t_fixed
        out["t_expected"] = t_fixed
        if target is not None and abs(target - t_fixed) > limits["fixed_tol_c"]:
            out["warnings"].append(msg("fixed_temp_off", fixed=t_fixed, target=target))
        out["parts"].append(_part("fixed", volume, strands["fixed"], limits, single=False))
        return _finish(out)

    if mode == "calc_only" and target is None:
        out["parts"].append(_part("cold", volume, strands["cold"], limits, single=False))
        out["t_expected"] = out["t_cold"]
        return _finish(out)

    # mixed_same_valve, or calc_only with a target temperature
    if target is None:
        out["errors"].append(msg("target_missing"))
        return _finish(out)
    t_cold = cfg["temps"]["cold"]
    warm_cal = strands["warm"]
    t_warm, by_power = warm_temperature(cfg, warm_cal["flow_lpm"])
    out["t_warm"] = t_warm
    if not measured.get("warm"):
        out["warnings"].append(msg("warm_unmeasured", flow=warm_cal["flow_lpm"]))
    preflow = effective_preflow(warm_cal, minutes_since_warm)
    out["preflow"] = round(preflow, 3)

    if target <= t_cold + EPS:
        out["needs_confirm"] = True
        out["confirm"] = msg("target_below_cold", target=target, cold=t_cold)
        out["parts"].append(_part("cold", volume, strands["cold"], limits, single=False))
        out["t_expected"] = t_cold
        return _finish(out)
    if target >= t_warm - EPS:
        out["needs_confirm"] = True
        key = "target_above_heater" if by_power else "target_above_warm"
        out["confirm"] = msg(key, target=target, warm=round(t_warm, 1))
        out["parts"].append(_part("warm", volume, warm_cal, limits, single=True))
        out["t_expected"] = mix_temperature(volume, volume - preflow, t_warm, t_cold)
        return _finish(out)

    hot = volume * (target - t_cold) / (t_warm - t_cold)
    warm_run = hot + preflow
    if warm_run > volume:
        warm_run = volume
        out["warnings"].append(msg("preflow_limits", preflow=round(preflow, 2)))
    cold_run = volume - warm_run
    hot_eff = warm_run - preflow
    # 0.1.6 (Michael 04.12.): a share below the smallest dosable amount is left out
    # (default), added by hand or run anyway – configurable under limits
    mode_small = limits.get("small_part_mode", 0)
    min_part = limits.get("min_part_l", 0.0)
    by_hand = None
    adjusted = False
    if mode_small != 2 and min_part > 0:
        if EPS < cold_run < min_part:
            if mode_small == 0:
                out["warnings"].append(msg("small_dropped_cold", litres=round(cold_run, 2)))
                warm_run, hot_eff = volume, volume - preflow
            else:
                by_hand = {"strand": "cold", "litres": cold_run}
                out["warnings"].append(msg("small_by_hand_cold", litres=round(cold_run, 2)))
            cold_run = 0.0
            adjusted = True
        elif warm_run < min_part:
            if mode_small == 0:
                out["warnings"].append(msg("small_dropped_warm", litres=round(warm_run, 2)))
                cold_run = volume
            else:
                by_hand = {"strand": "warm", "litres": warm_run}
                out["warnings"].append(msg("small_by_hand_warm", litres=round(warm_run, 2)))
                cold_run = volume - warm_run
            warm_run, hot_eff = 0.0, 0.0
            adjusted = True
    if warm_run > EPS:
        out["parts"].append(_part("warm", warm_run, warm_cal, limits, single=True))
    if cold_run > EPS:
        out["parts"].append(_part("cold", cold_run, strands["cold"], limits, single=False))
        if cold_run < limits["cup_hint_l"]:
            out["warnings"].append(msg("cold_small", litres=round(cold_run, 2)))
    if by_hand:
        out["by_hand"] = {"strand": by_hand["strand"], "litres": round(by_hand["litres"], 3)}
        hot_eff = hot_eff + (by_hand["litres"] if by_hand["strand"] == "warm" else 0.0)
    out["t_expected"] = mix_temperature(volume, hot_eff, t_warm, t_cold)
    if adjusted and abs(out["t_expected"] - target) > limits["fixed_tol_c"] + EPS:
        out["needs_confirm"] = True
        out["confirm"] = msg("small_temp_off", expected=round(out["t_expected"], 1), target=target)
    return _finish(out)


def _finish(out: dict) -> dict:
    out["ok"] = not out["errors"]
    return out
