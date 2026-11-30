"""HTTP interface against the simulated Home Assistant (local server, port 0)."""

import json
import threading
import urllib.error
import urllib.request

import pytest

from fake_ha import COUNTER, DEVICE_ID, VALVE

from app.server import App, hcu_timer_for, make_server


@pytest.fixture
def web(rig):
    app = App(rig.store, rig.engine, rig.ha, lang="de", peers={"127.0.0.1"})
    server = make_server(app, host="127.0.0.1", port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(method, path, body=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                ctype = resp.headers.get("Content-Type", "")
                payload = resp.read()
                return resp.status, json.loads(payload) if "json" in ctype else payload
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())
    call.app = app
    call.rig = rig
    yield call
    server.shutdown()
    server.server_close()


def test_page_and_static(web):
    status, page = web("GET", "/")
    assert status == 200 and b"static/app.js" in page
    assert web("GET", "/static/app.js")[0] == 200
    assert web("GET", "/static/../server.py")[0] == 404


def test_info_and_translations(web):
    status, info = web("GET", "/api/info")
    assert status == 200 and info["version"] == "0.1.3" and info["configured"] is True
    status, tr = web("GET", "/api/i18n")
    assert tr["tab_dose"] == "Dosieren"


def test_config_roundtrip_and_errors(web):
    status, data = web("GET", "/api/config")
    cfg = data["config"]
    assert cfg["mode"] == "mixed_same_valve" and data["strands"]["cold"]["factor"] == 0.976
    cfg["limits"]["max_volume_l"] = 25
    status, out = web("PUT", "/api/config", {"config": cfg})
    assert status == 200 and out["config"]["limits"]["max_volume_l"] == 25.0
    cfg["device"]["valve"] = "light.kueche"
    status, err = web("PUT", "/api/config", {"config": cfg})
    assert status == 400 and err["error"]["key"] == "config_entity_domain"
    assert "Falsche Art" in err["error"]["text"]


def test_bad_json_and_unknown_route(web):
    assert web("POST", "/api/plan", raw=b"{kaputt")[0] == 400
    assert web("GET", "/api/gibtsnicht")[0] == 404
    assert web("POST", "/api/plan", raw=b"[1,2]")[1]["error"]["key"] == "bad_request"


def test_entities_and_hcu_timer(web):
    status, data = web("GET", "/api/entities?domain=valve")
    assert [e["entity_id"] for e in data["entities"]] == [VALVE]
    assert data["entities"][0]["hcu"] is True
    status, data = web("GET", f"/api/hcu_timer?valve={VALVE}")
    body = data["timer"]["data"]["body"]
    assert body == {"deviceId": DEVICE_ID, "channelIndex": 1, "wateringActive": True,
                    "wateringTime": "{seconds}"}
    status, err = web("GET", f"/api/hcu_timer?valve={COUNTER}")
    assert status == 404 and err["error"]["key"] == "timer_hcu_missing"


def test_hcu_timer_needs_attributes():
    assert hcu_timer_for({"attributes": {}}) is None
    assert hcu_timer_for(None) is None


def test_plan_probe_runs_manual(web):
    status, p = web("POST", "/api/plan", {"volume": 20, "target": 20})
    assert status == 200 and p["ok"] and [x["strand"] for x in p["parts"]] == ["warm", "cold"]
    status, out = web("POST", "/api/probe", {"strand": "cold", "seconds": 15})
    assert status == 202
    status, st = web("GET", "/api/status")
    assert st["state"] == "idle" and st["last"]["status"] == "done"
    status, runs = web("GET", "/api/runs?limit=5")
    step = runs["runs"][0]["steps"][0]
    status, res = web("POST", f"/api/steps/{step['id']}/manual", {"kg": step["litres"]})
    assert status == 200 and res["outlier"] is False and abs(res["deviation_pct"]) < 1e-9


def test_engine_errors_map_to_http(web):
    status, err = web("POST", "/api/run", {"volume": 50, "target": 20})
    assert status == 400 and err["error"]["key"] == "volume_too_much"
    status, err = web("POST", "/api/run", {"volume": 10, "target": 60})
    assert err["error"]["key"] == "confirm_required"
    web.rig.store.set_locked(True)
    status, err = web("POST", "/api/probe", {"strand": "cold", "seconds": 5})
    assert status == 409 and err["error"]["key"] == "locked"
    assert web("POST", "/api/unlock")[1] == {"locked": False}


def test_config_change_refused_while_running(web):
    web.rig.engine._busy = True
    status, err = web("PUT", "/api/config", {"config": {}})
    assert status == 409 and err["error"]["key"] == "busy"
    web.rig.engine._busy = False


def test_stop_and_ack_when_idle(web):
    assert web("POST", "/api/stop")[1] == {"stopping": False}
    assert web("POST", "/api/ack")[1] == {"acknowledged": False}


def test_export_import(web):
    status, doc = web("GET", "/api/config/export")
    assert doc["format"] == "rezeptbuch_wasser.config"
    doc["strands"]["warm"]["preflow_l"] = 0.4
    status, out = web("POST", "/api/config/import", doc)
    assert status == 200 and out["strands"]["warm"]["preflow_l"] == 0.4
    status, err = web("POST", "/api/config/import", {"format": "anders"})
    assert status == 400 and err["error"]["key"] == "import_format"


def test_manual_calibration_endpoint(web):
    cfg = web("GET", "/api/config")[1]["config"]
    cfg["mode"] = "calc_only"
    web("PUT", "/api/config", {"config": cfg})
    status, out = web("POST", "/api/manual", {"strand": "cold", "seconds": 30, "kg": 10.14})
    assert status == 200 and out["strands"]["cold"]["flow_lpm"] == pytest.approx(20.28)
    assert web.rig.ha.calls == []


def test_foreign_peer_is_refused(rig):
    app = App(rig.store, rig.engine, rig.ha, peers={"172.30.32.2"})
    server = make_server(app, host="127.0.0.1", port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/api/info", timeout=5)
        assert e.value.code == 403
    finally:
        server.shutdown()
        server.server_close()


def test_strand_edit_and_reset(web):
    status, out = web("PUT", "/api/strands/warm", {"preflow_l": 0.6, "factor": 0.99})
    assert status == 200 and out["strand"]["preflow_l"] == 0.6
    assert web("PUT", "/api/strands/warm", {"factor": 9})[0] == 400
    assert web("PUT", "/api/strands/eis", {})[0] == 404
    status, out = web("POST", "/api/strands/warm/reset")
    assert out["strands"]["warm"]["flow_lpm"] == 10.0 and out["strands"]["warm"]["preflow_l"] == 0.6
