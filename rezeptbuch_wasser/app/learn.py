"""Learning from a measurement after a run (0.1.1, points 1, 2, 5).

After a run the bucket is weighed (kg) and its temperature measured (stirred).
Nothing is changed automatically: the functions here return *suggestions*
("apply" = which values to save), the user confirms each one in the app.
"""

from __future__ import annotations

from .mixing import EPS, msg

MIN_SPREAD_L = 3.0      # counter fit with offset needs runs this far apart
FIT_POINTS = 10         # last N weighed openings per strand
FACTOR_STEP = 0.005     # smaller changes are not suggested
OFFSET_STEP = 0.03
PREFLOW_STEP = 0.05
TEMP_STEP = 0.2


def fit_counter(points: list[tuple[float, float]]) -> dict | None:
    """Scale kg = factor × counter litres − offset, from (counter, kg) pairs.

    With at least two openings far enough apart both are fitted, otherwise only
    the factor (offset 0). Implausible fits fall back to the factor alone.
    """
    pts = [(r, k) for r, k in points if r and r > EPS and k and k > EPS]
    if not pts:
        return None
    raws = [r for r, _ in pts]
    if len(pts) >= 2 and max(raws) - min(raws) >= MIN_SPREAD_L:
        n = len(pts)
        mr = sum(raws) / n
        mk = sum(k for _, k in pts) / n
        sxx = sum((r - mr) ** 2 for r in raws)
        sxy = sum((r - mr) * (k - mk) for r, k in pts)
        a = sxy / sxx
        b = mk - a * mr
        offset = -b
        if 0.5 <= a <= 1.5 and 0.0 <= offset <= 2.0:
            return {"factor": round(a, 4), "offset_l": round(offset, 3), "points": n,
                    "with_offset": True}
    factor = sum(k for _, k in pts) / sum(raws)
    if not 0.5 <= factor <= 1.5:
        return None
    return {"factor": round(factor, 4), "offset_l": 0.0, "points": len(pts), "with_offset": False}


def hot_litres(total: float, t_mix: float, t_warm: float, t_cold: float) -> float | None:
    """Litres of really warm water in a bucket of ``total`` litres at ``t_mix``."""
    if t_warm - t_cold < 1.0:
        return None
    return total * (t_mix - t_cold) / (t_warm - t_cold)


def _suggest(key: str, apply: dict, **params) -> dict:
    out = msg(key, **params)
    out["apply"] = apply
    return out


def preflow_field(ctx: dict, cal: dict) -> str:
    """Which preflow value a measurement belongs to: cold pipe or directly after warm."""
    minutes = ctx.get("minutes_since_warm")
    cooldown = cal.get("cooldown_min", 0.0)
    if minutes is not None and cooldown > 0 and minutes < cooldown:
        return "preflow_hot_l"
    return "preflow_l"


def temperature_suggestions(kind: str, ctx: dict, cfg: dict, strands: dict, total: float,
                            warm_litres: float | None, t_meas: float) -> list[dict]:
    """Suggestions from the measured bucket temperature.

    ``ctx`` holds the temperatures and preflow the run was planned with
    (``t_cold``, ``t_warm``, ``minutes_since_warm``, ``strand``)."""
    out: list[dict] = []
    mode = cfg["mode"]
    t_cold = ctx.get("t_cold", cfg["temps"]["cold"])
    t_warm = ctx.get("t_warm")
    strand = ctx.get("strand")
    if mode == "fixed" or strand == "fixed":
        if abs(t_meas - cfg["temps"]["fixed"]) >= TEMP_STEP:
            out.append(_suggest("sug_fixed", {"kind": "temps", "values": {"fixed": round(t_meas, 1)}},
                                old=cfg["temps"]["fixed"], new=round(t_meas, 1)))
        return out
    if kind == "probe" and strand == "cold":
        if abs(t_meas - cfg["temps"]["cold"]) >= TEMP_STEP:
            out.append(_suggest("sug_cold", {"kind": "temps", "values": {"cold": round(t_meas, 1)}},
                                old=cfg["temps"]["cold"], new=round(t_meas, 1)))
        return out
    if t_warm is None or warm_litres is None or total <= EPS:
        return out
    if t_meas > t_warm + TEMP_STEP:
        # warmer than "pure warm" – the warm water itself is hotter than assumed
        out.append(_suggest("sug_warm", {"kind": "temps", "values": {"warm_measured": round(t_meas, 1)}},
                            old=round(t_warm, 1), new=round(t_meas, 1)))
        return out
    hot = hot_litres(total, t_meas, t_warm, t_cold)
    if hot is None:
        return out
    preflow = max(0.0, min(10.0, warm_litres - hot))
    cal = strands["warm"]
    field = preflow_field(ctx, cal)
    if abs(preflow - cal[field]) >= PREFLOW_STEP:
        out.append(_suggest("sug_" + field, {"kind": "strand", "name": "warm",
                                             "values": {field: round(preflow, 2)}},
                            old=cal[field], new=round(preflow, 2)))
    return out


def counter_suggestion(strand: str, cal: dict, points: list[tuple[float, float]]) -> dict | None:
    fit = fit_counter(points[-FIT_POINTS:])
    if not fit:
        return None
    if (abs(fit["factor"] - cal["factor"]) < FACTOR_STEP
            and abs(fit["offset_l"] - cal.get("offset_l", 0.0)) < OFFSET_STEP):
        return None
    key = "sug_counter_offset" if fit["with_offset"] else "sug_counter_factor"
    return _suggest(key, {"kind": "strand", "name": strand,
                          "values": {"factor": fit["factor"], "offset_l": fit["offset_l"]}},
                    strand=strand, factor=fit["factor"], offset=fit["offset_l"], n=fit["points"])
