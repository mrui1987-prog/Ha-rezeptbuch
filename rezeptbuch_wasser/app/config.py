"""Configuration of the water dosing add-on: defaults, validation, import/export.

Everything except the language lives in the app (setup wizard), not in the
add-on options. Values here are start values; all limits are adjustable.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

MODES = ("calc_only", "fixed", "mixed_same_valve")
STRANDS = ("cold", "warm", "fixed")
WARM_SOURCES = ("instant", "tank")
EXPORT_FORMAT = "rezeptbuch_wasser.config"
EXPORT_VERSION = 1
SECONDS_PLACEHOLDER = "{seconds}"

DEFAULT_LIMITS = {
    "max_volume_l": 30.0,     # WD-1: fixed maximum per run
    "buffer_pct": 5.0,        # WD-1: close deadline = time + 5 %
    "buffer_min_s": 15.0,     # WD-1: ... but at least 15 s (HA reports the close ≈ 6–7 s late, 0.1.1)
    "stage1_share": 0.8,      # two-stage run, stage 1 = 80 % of the time
    "pause_min_s": 5.0,       # minimum measuring pause (0.1.1: the counter report decides)
    "pause_timeout_s": 60.0,  # time limit for the final counter value
    "two_stage_min_l": 5.0,   # T3: two stages from 5 l
    "cup_hint_l": 1.0,        # T4: below 1 l use the measuring cup
    "fixed_tol_c": 2.0,       # T5: warning for fixed temperature
    "avg_runs": 5,            # T6: flow = mean of the last 5 valid runs
    "outlier_pct": 5.0,       # T6: manual value deviates more than 5 %
    "lock_after": 3,          # WD-9a: 3 runs in a row without reading
    "poll_s": 0.5,            # polling of HA states during a run
    "close_retries": 3,       # emergency close attempts
    "close_retry_s": 2.0,     # spacing of the attempts
    "warm_first_pct": 100.0,  # 0.1.3: warm part runs to this % first, 100 = off (no re-run)
    "warm_trim_min_l": 0.2,   # 0.1.3: re-run warm when at least this much is missing
    "trim_min_l": 0.05,       # 0.1.9: top up once when this much is missing after a part, 0 = off
    "flow_warn_pct": 0.0,     # 0.1.3: warn when the measured flow differs by more %, 0 = off
    "min_part_l": 0.3,        # 0.1.6: smallest share per strand the valve doses
    "small_part_mode": 0,     # 0.1.6: smaller share: 0 = leave out, 1 = add by hand, 2 = run anyway
}

DEFAULT_CONFIG = {
    "mode": "calc_only",
    "device": {
        "valve": "",           # valve.* or switch.*
        "counter": "",         # total counter in litres (sensor)
        "flow_sensor": "",     # optional, display only
        "connection": "",      # optional binary_sensor, must be "on"
        "duty_cycle": "",      # optional binary_sensor, must be "off"
        "timer": None,         # {"service": "domain.service", "data": {...}} with "{seconds}"
    },
    "temps": {"cold": 12.0, "fixed": 40.0},
    # measured: warm water measured at the outlet (°C); when set it replaces the
    # setpoint/power estimate (0.1.1, Michael 29.11.: "Soll" vs. measured value)
    "warm_source": {"type": "instant", "setpoint": 45.0, "power_kw": 18.0, "temp": 60.0,
                    "measured": None},
    "limits": copy.deepcopy(DEFAULT_LIMITS),
}

# offset_l: counter shows this much more than the scale per opening (scale =
# counter × factor − offset). preflow_l: warm preflow with a cold pipe;
# preflow_hot_l: directly after a warm run; cooldown_min: time until the pipe
# counts as cold again (0 = always preflow_l). 0.1.1
_STRAND_BASE = {"dead_s": 0.0, "preflow_l": 0.0, "offset_l": 0.0,
                "preflow_hot_l": 0.0, "cooldown_min": 0.0}
DEFAULT_STRANDS = {
    "cold": {**_STRAND_BASE, "flow_lpm": 20.0, "factor": 0.976},
    "warm": {**_STRAND_BASE, "flow_lpm": 10.0, "factor": 1.0},
    "fixed": {**_STRAND_BASE, "flow_lpm": 20.0, "factor": 0.976},
}

# Plausible ranges (min, max) – values outside are rejected.
LIMIT_RANGES = {
    "max_volume_l": (0.5, 100.0),
    "buffer_pct": (0.0, 50.0),
    "buffer_min_s": (2.0, 120.0),
    "stage1_share": (0.5, 0.95),
    "pause_min_s": (0.0, 120.0),
    "pause_timeout_s": (5.0, 600.0),
    "two_stage_min_l": (0.0, 100.0),
    "cup_hint_l": (0.0, 10.0),
    "fixed_tol_c": (0.0, 20.0),
    "avg_runs": (1, 50),
    "outlier_pct": (0.5, 100.0),
    "lock_after": (1, 20),
    "poll_s": (0.1, 5.0),
    "close_retries": (1, 10),
    "close_retry_s": (0.5, 10.0),
    "warm_first_pct": (50.0, 100.0),
    "warm_trim_min_l": (0.05, 5.0),
    "trim_min_l": (0.0, 2.0),
    "flow_warn_pct": (0.0, 100.0),
    "min_part_l": (0.0, 5.0),
    "small_part_mode": (0, 2),
}
STRAND_RANGES = {
    "flow_lpm": (0.5, 100.0),
    "dead_s": (-5.0, 30.0),
    "factor": (0.5, 1.5),
    "preflow_l": (0.0, 10.0),
    "offset_l": (0.0, 2.0),
    "preflow_hot_l": (0.0, 10.0),
    "cooldown_min": (0.0, 1440.0),
}


class ConfigError(ValueError):
    """Invalid configuration; ``key`` is a translation key, ``field`` the path."""

    def __init__(self, key: str, field: str = ""):
        super().__init__(f"{key}:{field}")
        self.key = key
        self.field = field


def _merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (extra or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _number(value, field: str, lo: float, hi: float, integer: bool = False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError("config_number", field)
    if not (lo <= value <= hi):
        raise ConfigError("config_range", field)
    return int(value) if integer else float(value)


def _entity(value, field: str, domains: tuple[str, ...], required: bool) -> str:
    if value in (None, ""):
        if required:
            raise ConfigError("config_entity_missing", field)
        return ""
    if not isinstance(value, str) or "." not in value or " " in value:
        raise ConfigError("config_entity", field)
    if value.split(".", 1)[0] not in domains:
        raise ConfigError("config_entity_domain", field)
    return value


def _has_placeholder(data) -> bool:
    if data == SECONDS_PLACEHOLDER:
        return True
    if isinstance(data, dict):
        return any(_has_placeholder(v) for v in data.values())
    if isinstance(data, list):
        return any(_has_placeholder(v) for v in data)
    return False


def fill_seconds(data, seconds: float):
    """Replace every ``"{seconds}"`` value by the number of seconds."""
    if data == SECONDS_PLACEHOLDER:
        return seconds
    if isinstance(data, dict):
        return {k: fill_seconds(v, seconds) for k, v in data.items()}
    if isinstance(data, list):
        return [fill_seconds(v, seconds) for v in data]
    return data


def validate_config(raw: dict) -> dict:
    """Return a complete, checked configuration or raise ConfigError."""
    if not isinstance(raw, dict):
        raise ConfigError("config_invalid")
    cfg = _merge(DEFAULT_CONFIG, raw)
    if cfg["mode"] not in MODES:
        raise ConfigError("config_mode", "mode")
    uses_valve = cfg["mode"] != "calc_only"
    dev = cfg["device"]
    if not isinstance(dev, dict):
        raise ConfigError("config_invalid", "device")
    dev["valve"] = _entity(dev.get("valve"), "device.valve", ("valve", "switch"), uses_valve)
    dev["counter"] = _entity(dev.get("counter"), "device.counter", ("sensor",), uses_valve)
    dev["flow_sensor"] = _entity(dev.get("flow_sensor"), "device.flow_sensor", ("sensor",), False)
    dev["connection"] = _entity(dev.get("connection"), "device.connection", ("binary_sensor",), False)
    dev["duty_cycle"] = _entity(dev.get("duty_cycle"), "device.duty_cycle", ("binary_sensor",), False)
    timer = dev.get("timer")
    if timer not in (None, {}):
        if not isinstance(timer, dict):
            raise ConfigError("config_timer", "device.timer")
        service = timer.get("service")
        if not isinstance(service, str) or service.count(".") != 1 or " " in service:
            raise ConfigError("config_timer", "device.timer.service")
        if not isinstance(timer.get("data"), dict) or not _has_placeholder(timer["data"]):
            raise ConfigError("config_timer_placeholder", "device.timer.data")
        dev["timer"] = {"service": service, "data": timer["data"]}
    else:
        dev["timer"] = None
    temps = cfg["temps"]
    temps["cold"] = _number(temps.get("cold"), "temps.cold", 0.0, 40.0)
    temps["fixed"] = _number(temps.get("fixed"), "temps.fixed", 1.0, 95.0)
    ws = cfg["warm_source"]
    if ws.get("type") not in WARM_SOURCES:
        raise ConfigError("config_warm_source", "warm_source.type")
    ws["setpoint"] = _number(ws.get("setpoint"), "warm_source.setpoint", 20.0, 95.0)
    ws["power_kw"] = _number(ws.get("power_kw"), "warm_source.power_kw", 1.0, 50.0)
    ws["temp"] = _number(ws.get("temp"), "warm_source.temp", 20.0, 95.0)
    if ws.get("measured") in (None, ""):
        ws["measured"] = None
    else:
        ws["measured"] = _number(ws.get("measured"), "warm_source.measured", 10.0, 95.0)
    limits = cfg["limits"]
    for key, (lo, hi) in LIMIT_RANGES.items():
        limits[key] = _number(limits.get(key), f"limits.{key}", lo, hi,
                              integer=isinstance(DEFAULT_LIMITS[key], int))
    unknown = set(limits) - set(LIMIT_RANGES)
    for key in unknown:
        del limits[key]
    return cfg


def validate_strand(raw: dict, name: str) -> dict:
    if name not in STRANDS:
        raise ConfigError("config_strand", name)
    out = _merge(DEFAULT_STRANDS[name], raw if isinstance(raw, dict) else {})
    clean = {}
    for key, (lo, hi) in STRAND_RANGES.items():
        clean[key] = _number(out.get(key), f"strands.{name}.{key}", lo, hi)
    return clean


def export_document(cfg: dict, strands: dict) -> dict:
    return {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "config": cfg,
        "strands": {name: {k: strands[name][k] for k in STRAND_RANGES} for name in STRANDS},
    }


def parse_import(doc) -> tuple[dict, dict]:
    if isinstance(doc, (str, bytes)):
        try:
            doc = json.loads(doc)
        except ValueError as exc:
            raise ConfigError("import_json") from exc
    if not isinstance(doc, dict) or doc.get("format") != EXPORT_FORMAT:
        raise ConfigError("import_format")
    if doc.get("version") != EXPORT_VERSION:
        raise ConfigError("import_version")
    cfg = validate_config(doc.get("config") or {})
    strands = {name: validate_strand((doc.get("strands") or {}).get(name, {}), name)
               for name in STRANDS}
    return cfg, strands


OPTIONS_FILE = Path("/data/options.json")


def load_options(path: Path = OPTIONS_FILE) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}
