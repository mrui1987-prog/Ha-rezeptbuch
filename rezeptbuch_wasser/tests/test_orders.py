"""0.1.5: water orders from the recipe server – queue like a printer (W-B)."""

import json
import threading
import urllib.error
import urllib.request

import pytest

from app.engine import EngineError
from app.orders import OrderError, Orders
from app.server import App, make_server


@pytest.fixture
def q(make_rig):
    rig = make_rig()
    rig.store.save_strand("warm", {"flow_lpm": 20.0, "preflow_l": 0.5})
    rig.orders = Orders(rig.store, rig.engine)
    return rig


def order(o, id_, volume=20.0, temp=20.0, **extra):
    return o.submit({"id": id_, "teig": "Weizen", "station": "1", "menge_l": volume,
                     "temp_c": temp, **extra})


def press_cold_when_asked(rig, id_, after_s=60):
    seen = {}

    def press():
        seen["view"] = rig.orders.get(id_)
        rig.orders.step(id_, "kalt")
    rig.ha.at(rig.clock.now + after_s, press)
    return seen


def test_supply_range_mixed_and_fixed(q, make_rig):
    r = q.orders.supply_range()
    assert r["t_min"] == 12.0 and r["dosing"] is True and r["queue"] == 0
    assert r["t_max"] > 20          # 18 kW at 20 l/min ≈ 24,9 °C
    small = q.orders.supply_range(2.0)["t_max"]
    big = q.orders.supply_range(20.0)["t_max"]
    assert small < big <= r["t_max"]          # the cold preflow weighs more on small amounts
    fixed = Orders(make_rig("fixed").store, q.engine)
    assert fixed.supply_range(5)["t_fixed"] == 40.0


def test_queue_order_of_arrival_and_duplicate(q):
    new, a = order(q.orders, "T1")
    assert new and a["zustand"] == "bereit" and a["platz"] == 1 and a["strang"] == "warm"
    assert a["plan"]["ok"]
    new, b = order(q.orders, "T2", 10, 25)
    assert b["zustand"] == "wartet" and b["platz"] == 2
    again, same = order(q.orders, "T1", 99)            # same id: no duplicate, nothing changed
    assert again is False and same["menge_l"] == 20.0
    assert [o["id"] for o in q.orders.queue()] == ["T1", "T2"]


def test_invalid_orders(q):
    for body in ({"id": "a b", "menge_l": 5, "temp_c": 20}, {"id": "x", "menge_l": "5"},
                 {"id": "x", "menge_l": 5, "temp_c": True}):
        with pytest.raises(OrderError):
            q.orders.submit(body)
    with pytest.raises(EngineError):                   # over the maximum: nothing queued
        order(q.orders, "big", 999)
    with pytest.raises(EngineError):                   # mixing needs a temperature
        q.orders.submit({"id": "nt", "menge_l": 5})
    assert q.orders.queue() == []


def test_only_first_can_start(q):
    order(q.orders, "T1")
    order(q.orders, "T2")
    with pytest.raises(OrderError) as e:
        q.orders.step("T2", "start")
    assert e.value.status == 409 and e.value.key == "order_not_first"
    with pytest.raises(OrderError):
        q.orders.step("T1", "kalt")                    # nothing to switch yet
    with pytest.raises(OrderError) as e:
        q.orders.step("nix", "start")
    assert e.value.status == 404


def test_full_run_warm_ack_cold_then_next_moves_up(q):
    order(q.orders, "T1")
    order(q.orders, "T2", 8, 25)
    seen = press_cold_when_asked(q, "T1")
    out = q.orders.step("T1", "start")
    assert seen["view"]["zustand"] == "bereit_kalt" and seen["view"]["strang"] == "warm"
    assert seen["view"]["progress"]["strands"]["warm"]["est"] > 0
    assert out["zustand"] == "fertig" and out["ist_l"] == pytest.approx(20.0, abs=0.2)
    assert out["result"]["by_strand"]["cold"] > 0 and out["result"]["t_estimated"] is not None
    nxt = q.orders.queue()
    assert [o["id"] for o in nxt] == ["T2"] and nxt[0]["zustand"] == "bereit"
    assert q.store.run(out["run_id"])["kind"] == "dose"


def test_stop_finishes_order_as_stopped(q):
    order(q.orders, "T1")
    q.ha.at(q.clock.now + 10, q.engine.stop)
    q.ha.at(q.clock.now + 40, lambda: q.engine.decide("abort"))
    out = q.orders.step("T1", "start")
    assert out["zustand"] == "gestoppt" and out["message"] == "stopped"
    assert out.get("ist_l") is None          # 0.1.7: aborted water not into the dough log
    assert q.orders.queue() == []


def test_discard_waiting_and_not_running(q):
    order(q.orders, "T1")
    order(q.orders, "T2")
    assert q.orders.discard("T1")["zustand"] == "verworfen"
    assert q.orders.queue()[0]["id"] == "T2" and q.orders.queue()[0]["zustand"] == "bereit"
    assert q.orders.discard("T1")["zustand"] == "verworfen"   # twice is harmless
    q.store.update_order("T2", status="laeuft", run_id=1)
    with pytest.raises(OrderError) as e:
        q.orders.discard("T2")
    assert e.value.key == "order_running"


def test_hand_run_blocks_start_but_keeps_queue(q):
    order(q.orders, "T1")
    q.engine._busy = True                              # a hand run is in progress
    view = q.orders.get("T1")
    assert view["zustand"] == "bereit" and view["blockiert"] is True
    with pytest.raises(EngineError) as e:
        q.orders.step("T1", "start")
    assert e.value.key == "busy"
    q.engine._busy = False
    assert q.orders.get("T1")["zustand"] == "bereit"   # still waiting, nothing lost


def test_cold_only_order_below_cold_runs_without_question(q):
    order(q.orders, "Eis", 6, 12.0)                     # with ice: recipe server sends T_min
    assert q.orders.get("Eis")["strang"] == "cold"
    out = q.orders.step("Eis", "start")
    assert out["zustand"] == "fertig"
    run = q.store.run(out["run_id"])
    assert {s["strand"] for s in run["steps"]} == {"cold"}


def test_restart_marks_running_orders(q):
    order(q.orders, "T1")
    q.store.update_order("T1", status="laeuft", run_id=5)
    assert q.store.fail_running_orders() == 1
    assert q.orders.get("T1")["zustand"] == "fehler"


def test_finished_orders_are_purged_after_a_week(q):
    order(q.orders, "alt")
    q.orders.discard("alt")
    q.clock.now += 8 * 24 * 3600
    order(q.orders, "neu")
    with pytest.raises(OrderError):
        q.orders.get("alt")


# ---- HTTP ---------------------------------------------------------------------

@pytest.fixture
def web(q):
    app = App(q.store, q.engine, q.ha, lang="de", peers={"127.0.0.1"}, orders=q.orders)
    server = make_server(app, host="127.0.0.1", port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())
    call.app = app
    yield call
    server.shutdown()
    server.server_close()


def test_http_order_api(web):
    status, r = web("GET", "/api/lieferbereich?menge_l=6,5")
    assert status == 200 and r["t_min"] == 12.0
    body = {"id": "20261202-001", "teig": "Weizen", "menge_l": 6.5, "temp_c": 21.3}
    assert web("POST", "/api/auftrag", body)[0] == 201
    assert web("POST", "/api/auftrag", body)[0] == 200          # no duplicate
    status, q = web("GET", "/api/auftraege")
    assert [o["id"] for o in q["auftraege"]] == ["20261202-001"]
    assert web("GET", "/api/auftrag/20261202-001")[1]["zustand"] == "bereit"
    status, err = web("POST", "/api/auftrag/20261202-001/weiter", {"schritt": "kalt"})
    assert status == 409 and err["error"]["key"] == "order_state"
    status, err = web("GET", "/api/auftrag/gibtsnicht")
    assert status == 404 and "unbekannt" in err["error"]["text"]
    status, out = web("POST", "/api/auftrag/20261202-001/verwerfen")
    assert status == 200 and out["zustand"] == "verworfen"
    assert web("POST", "/api/auftrag", {"id": "x", "menge_l": 999, "temp_c": 20})[0] == 400


def test_addon_network_only_for_order_api(web):
    app = web.app
    assert app.peer_allowed("172.30.33.5", "/api/auftrag")
    assert app.peer_allowed("172.30.33.5", "/api/auftrag/T1/weiter")
    assert app.peer_allowed("172.30.33.5", "/api/lieferbereich")
    assert not app.peer_allowed("172.30.33.5", "/api/stop")
    assert not app.peer_allowed("172.30.33.5", "/api/config")
    assert not app.peer_allowed("192.168.1.20", "/api/auftrag")
    assert app.peer_allowed("127.0.0.1", "/api/config")
