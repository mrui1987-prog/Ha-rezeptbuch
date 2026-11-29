"""0.1.1: offset, history-dependent preflow, measured warm temperature,
measurement after a run with suggestions, migration of the 0.1.0 database."""

import sqlite3

import pytest

from fake_ha import VALVE

from app.config import DEFAULT_STRANDS, validate_config
from app.learn import fit_counter, hot_litres, temperature_suggestions
from app.mixing import effective_preflow, litres_for, plan, seconds_for, warm_temperature
from app.store import Store


def cal(**kw):
    out = dict(DEFAULT_STRANDS["warm"])
    out.update(kw)
    return out


# ---- model ----------------------------------------------------------------------

def test_offset_in_time_and_litres():
    c = cal(flow_lpm=12.0, offset_l=0.2)
    assert seconds_for(c, 5.8) == pytest.approx(30.0)          # (5.8 + 0.2) / 12 × 60
    assert litres_for(c, 30.0) == pytest.approx(5.8)
    assert litres_for(c, 0.5) == 0.0


def test_preflow_depends_on_history():
    c = cal(preflow_l=2.0, preflow_hot_l=0.8, cooldown_min=30.0)
    assert effective_preflow(c, None) == 2.0                    # pipe cold
    assert effective_preflow(c, 0.0) == pytest.approx(0.8)      # right after warm
    assert effective_preflow(c, 15.0) == pytest.approx(1.4)
    assert effective_preflow(c, 90.0) == pytest.approx(2.0)
    assert effective_preflow(cal(preflow_l=2.0, preflow_hot_l=0.8), 0.0) == 2.0  # cooldown 0 = off


def test_measured_warm_temperature_replaces_setpoint():
    cfg = validate_config({"mode": "mixed_same_valve", "device": {"valve": VALVE, "counter": "sensor.x"},
                           "warm_source": {"setpoint": 35.0, "power_kw": 30.0, "measured": 36.7}})
    assert warm_temperature(cfg, 11.3) == (36.7, False)
    cfg["warm_source"]["measured"] = None
    assert warm_temperature(cfg, 11.3) == (35.0, False)


def test_plan_reports_preflow_and_uses_history():
    cfg = validate_config({"mode": "calc_only", "temps": {"cold": 17.2},
                           "warm_source": {"setpoint": 36.7}})
    strands = {"cold": dict(DEFAULT_STRANDS["cold"]),
               "warm": cal(flow_lpm=11.3, preflow_l=1.9, preflow_hot_l=0.8, cooldown_min=20.0),
               "fixed": dict(DEFAULT_STRANDS["fixed"])}
    cold_pipe = plan(cfg, strands, 15.0, 22.0)
    hot_pipe = plan(cfg, strands, 15.0, 22.0, minutes_since_warm=2.0)
    assert cold_pipe["preflow"] == pytest.approx(1.9) and hot_pipe["preflow"] < 1.0
    warm = lambda p: next(x["litres"] for x in p["parts"] if x["strand"] == "warm")  # noqa: E731
    assert warm(cold_pipe) - warm(hot_pipe) == pytest.approx(1.9 - hot_pipe["preflow"])
    assert cold_pipe["t_expected"] == pytest.approx(22.0)


# ---- fits -----------------------------------------------------------------------

def test_fit_counter_factor_only_and_with_offset():
    only = fit_counter([(5.7, 5.40), (5.6, 5.462)])            # too close together → factor
    assert only["with_offset"] is False and only["offset_l"] == 0.0
    assert only["factor"] == pytest.approx((5.40 + 5.462) / 11.3, abs=1e-4)
    both = fit_counter([(4.0, 3.82), (15.0, 14.38)])           # kg = 0.96 × l − 0.02
    assert both["with_offset"] is True
    assert both["factor"] == pytest.approx(0.96, abs=1e-3) and both["offset_l"] == pytest.approx(0.02, abs=1e-3)
    assert fit_counter([]) is None


def test_hot_litres():
    assert hot_litres(14.5, 24.4, 36.7, 17.2) == pytest.approx(14.5 * 7.2 / 19.5)
    assert hot_litres(10, 20, 17, 17) is None


def test_temperature_suggestions_for_probes():
    cfg = validate_config({"mode": "mixed_same_valve", "device": {"valve": VALVE, "counter": "sensor.x"},
                           "temps": {"cold": 14.0}, "warm_source": {"setpoint": 35.0}})
    strands = {"warm": cal(preflow_l=0.0)}
    cold = temperature_suggestions("probe", {"strand": "cold"}, cfg, strands, 3.67, None, 17.2)
    assert cold[0]["key"] == "sug_cold" and cold[0]["apply"] == {"kind": "temps", "values": {"cold": 17.2}}
    ctx = {"strand": "warm", "t_cold": 17.2, "t_warm": 36.7}
    warm = temperature_suggestions("probe", ctx, cfg, strands, 3.65, 3.65, 24.2)
    assert warm[0]["key"] == "sug_preflow_l"
    assert warm[0]["apply"]["values"]["preflow_l"] == pytest.approx(3.65 * (1 - 7.0 / 19.5), abs=0.01)
    hotter = temperature_suggestions("probe", ctx, cfg, strands, 5.0, 5.0, 38.0)
    assert hotter[0]["apply"] == {"kind": "temps", "values": {"warm_measured": 38.0}}


# ---- engine and HTTP ------------------------------------------------------------

def test_measure_probe_enters_hand_value_and_suggests(make_rig):
    rig = make_rig(temps={"cold": 14.0, "fixed": 40.0})
    run_id = rig.engine.start_probe("cold", 15)
    step = rig.run(run_id)["steps"][0]
    kg = round(step["litres_raw"] * 0.95, 3)
    out = rig.engine.measure_run(run_id, kg=kg, temp_c=17.2)
    run = rig.run(run_id)
    assert run["measured_kg"] == kg and run["measured_c"] == 17.2
    assert run["steps"][0]["manual_kg"] == kg
    keys = [s["key"] for s in out["suggestions"]]
    assert keys == ["sug_counter_factor", "sug_cold"]
    assert out["suggestions"][0]["params"]["strand"] == "Kalt"
    assert out["suggestions"][0]["apply"]["values"]["factor"] == pytest.approx(0.95, abs=0.01)


def test_warm_probe_remembers_pipe_state(make_rig):
    rig = make_rig()
    rig.store.save_strand("warm", {"preflow_l": 2.0, "preflow_hot_l": 0.8, "cooldown_min": 20.0})
    first = rig.run(rig.engine.start_probe("warm", 10))
    assert first["plan"]["minutes_since_warm"] is None and first["plan"]["preflow"] == 2.0
    second = rig.run(rig.engine.start_probe("warm", 10))
    assert second["plan"]["minutes_since_warm"] < 2 and second["plan"]["preflow"] < 1.0
    rig.engine.start_probe("cold", 10)
    assert rig.engine.minutes_since_warm() is None              # cold flushed the pipe
    out = rig.engine.measure_run(second["id"], temp_c=20.0)  # t_warm ≈ 24.6 (heater limit)
    assert [s["key"] for s in out["suggestions"]] == ["sug_preflow_hot_l"]


def test_measure_errors(rig):
    from app.engine import EngineError
    with pytest.raises(EngineError):
        rig.engine.measure_run(999, kg=1.0)
    run_id = rig.engine.start_probe("cold", 10)
    for kwargs in ({}, {"kg": -1}, {"temp_c": 120}, {"kg": True}):
        with pytest.raises(EngineError):
            rig.engine.measure_run(run_id, **kwargs)


def test_two_stage_with_offset_hits_volume(make_rig):
    rig = make_rig("fixed")
    rig.store.save_strand("fixed", {"offset_l": 0.2})
    run = rig.run(rig.engine.start_dose(10, 40))
    assert run["status"] == "done"
    assert run["result"]["delivered"] == pytest.approx(10.0, abs=0.12)
    assert rig.ha.delivered * 0.976 - 2 * 0.2 == pytest.approx(10.0, abs=0.15)


def test_http_temps_measure_and_entity_filter(make_rig, tmp_path):
    rig = make_rig()
    rig.ha.meta = {VALVE: {"area": "Backstube", "device": "Bewässerungsaktor", "device_id": "d1"}}
    import json
    import threading
    import urllib.error
    import urllib.request

    from app.server import App, make_server
    server = make_server(App(rig.store, rig.engine, rig.ha, peers={"127.0.0.1"}), host="127.0.0.1", port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(method, path, body=None):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                     method=method, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())
    try:
        status, out = call("PUT", "/api/temps", {"cold": 17.2, "warm_measured": 36.7})
        assert status == 200 and out["config"]["temps"]["cold"] == 17.2
        assert out["config"]["warm_source"]["measured"] == 36.7
        status, out = call("PUT", "/api/temps", {"warm_measured": None})
        assert out["config"]["warm_source"]["measured"] is None
        status, err = call("PUT", "/api/temps", {"cold": 80})
        assert status == 400 and err["error"]["key"] == "config_range"
        status, out = call("POST", "/api/probe", {"strand": "warm", "seconds": 10})
        status, out = call("POST", f"/api/runs/{out['run_id']}/measure", {"kg": 3.2, "temp_c": 25.0})
        assert status == 200 and "suggestions" in out and out["deviation_l"] is not None
        status, data = call("GET", "/api/entities?domain=valve")
        assert data["entities"][0]["area"] == "Backstube" and data["entities"][0]["device_id"] == "d1"
        rig.ha.fail_services.add("entity_meta")
        status, data = call("GET", "/api/entities?domain=valve")
        assert status == 200 and data["entities"][0]["area"] == ""
    finally:
        server.shutdown()
        server.server_close()


def test_migration_from_0_1_0(tmp_path):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE schema_version (version INTEGER NOT NULL);
        INSERT INTO schema_version VALUES (1);
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE strands (name TEXT PRIMARY KEY, flow_lpm REAL NOT NULL, dead_s REAL NOT NULL,
                              factor REAL NOT NULL, preflow_l REAL NOT NULL, updated_at REAL);
        INSERT INTO strands VALUES ('warm', 11.3333, 0, 1.0, 1.9, 0);
        CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, mode TEXT,
            volume_l REAL, target_c REAL, status TEXT NOT NULL, message TEXT, plan TEXT, result TEXT,
            started_at REAL NOT NULL, finished_at REAL);
        CREATE TABLE steps (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL, idx INTEGER NOT NULL,
            strand TEXT NOT NULL, cmd_s REAL NOT NULL, status_s REAL, z0 REAL, z1 REAL, litres_raw REAL,
            litres REAL, flow_lpm REAL, closure TEXT NOT NULL, flag TEXT, manual_kg REAL,
            valid INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL);
        INSERT INTO runs (kind, status, started_at) VALUES ('probe', 'done', 1);
    """)
    db.commit()
    db.close()
    store = Store(path)
    warm = store.strands()["warm"]
    assert warm["flow_lpm"] == 11.3333 and warm["preflow_l"] == 1.9
    assert warm["offset_l"] == 0.0 and warm["cooldown_min"] == 0.0
    assert store.run(1)["measured_kg"] is None
    assert store.db.execute("SELECT version FROM schema_version").fetchone()[0] == 2
    Store(path)  # opening again changes nothing
