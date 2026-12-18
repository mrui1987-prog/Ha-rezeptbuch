"""API-Tests W-B Teil 2: Einstellungen, Teigstart mit Wasserauftrag, Wasser-Knopf, Abbruch, Teigendtemperatur
(laufen im GitHub-Testlauf, das Wasser-Add-on ist eine Attrappe)."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from app.db import connect  # noqa: E402
from app.main import app  # noqa: E402

from test_prod_api import auth, client, put, recipe  # noqa: E402,F401  (Fixtures)
from test_water import FakeWater  # noqa: E402


@pytest.fixture
def water(client):
    client.portal.call(app.state.water.stop)          # Abfrage im Test von Hand (poll_once)
    fake = FakeWater()
    app.state.water.client = fake
    return fake


def test_settings_start_button_cancel_and_temperature(client, auth, recipe, water):
    conn = connect(client.db_path)
    water_id = conn.execute("SELECT id FROM raw_material WHERE name = 'Wasser'").fetchone()[0]
    conn.execute("UPDATE recipe_version SET dough_temp_c = 26, knead_rise_k = 6")
    conn.close()
    assert client.put("/api/v1/admin/water-settings", json={"water_raw_material_id": water_id}).status_code == 401
    r = client.put("/api/v1/admin/water-settings", headers=auth, json={"water_raw_material_id": water_id,
                                                                        "ice_temp_c": "-5"})
    assert r.status_code == 200, r.text
    s = client.get("/api/v1/water-settings").json()
    assert s["active"] and s["materials"][0]["raw_material"]["name"] == "Wasser" and s["panel"].startswith("/app/")

    order = client.post("/api/v1/orders", json={"recipe_id": recipe, "basis_type": "total", "value": 1620}).json()
    put(client, 700)
    r = client.post(f"/api/v1/orders/{order['id']}/start", json={"station": 1})
    assert r.status_code == 201, r.text
    batch = r.json()
    assert batch["water"]["order"]["state"] == "open" and batch["water"]["temp"]["target_c"] == 26
    assert [i["kind"] for i in batch["items"]][1] == "water"
    bid = batch["id"]

    r = client.post(f"/api/v1/batches/{bid}/water", json={"station": 1, "action": "kalt"})
    assert r.status_code == 409 and r.json()["code"] == "water_state"
    r = client.post(f"/api/v1/batches/{bid}/water", json={"station": 1, "action": "start"})
    assert r.status_code == 200 and r.json()["order"]["zustand"] == "laeuft"
    assert client.get(f"/api/v1/batches/{bid}").json()["water"]["order"]["zustand"] == "laeuft"
    r = client.post(f"/api/v1/batches/{bid}/cancel", json={"station": 1, "confirm": True})
    assert r.status_code == 409 and r.json()["code"] == "water_running"

    water.set(batch["batch_no"], zustand="bereit")
    app.state.water.poll_once(connect(client.db_path))
    r = client.post(f"/api/v1/batches/{bid}/cancel", json={"station": 1, "confirm": True})
    assert r.status_code == 200, r.text
    assert water.orders[batch["batch_no"]]["zustand"] == "verworfen"
    assert client.get(f"/api/v1/batches/{bid}/water").json()["order"]["state"] == "discarded"

    r = client.post(f"/api/v1/batches/{bid}/dough-temp", json={"station": 1, "temp_c": 27})
    assert r.status_code == 409                                           # abgebrochen: nichts zu lernen
    assert client.get("/api/v1/dough-temperatures?station=1").json() == {"rows": []}   # abgebrochen: nicht fertig gewogen
    assert client.get("/api/v1/admin/dough-temperatures").status_code == 401
    rows = client.get("/api/v1/admin/dough-temperatures", headers=auth).json()["rows"]
    assert rows[0]["batch_no"] == batch["batch_no"] and rows[0]["end_temp_c"] is None
