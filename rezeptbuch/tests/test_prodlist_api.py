"""API-Tests Modul 10 C2-b: Produktionsliste (Reihenfolge, offen von früher, Mengenänderung, Häufig/Favoriten)."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from app.db import connect  # noqa: E402

from test_prod_api import H, auth, client, put, recipe  # noqa: E402,F401


def make(client, recipe, date, value=1620, **kw):
    r = client.post("/api/v1/orders", json={"recipe_id": recipe, "basis_type": "total", "value": value,
                                            "planned_date": date, **kw})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_set_order_and_list_sorting(client, recipe):
    a, b, c = (make(client, recipe, "2026-11-20") for _ in range(3))
    r = client.put("/api/v1/orders/order", json={"date": "2026-11-20", "ids": [c, a]})
    assert r.status_code == 200 and r.json()["ids"] == [c, a, b]
    ids = [o["id"] for o in client.get("/api/v1/orders", params={"date": "2026-11-20"}).json()["orders"]]
    assert ids == [c, a, b]
    other = make(client, recipe, "2026-11-21")
    assert client.put("/api/v1/orders/order", json={"date": "2026-11-20", "ids": [other]}).status_code == 400
    assert client.put("/api/v1/orders/order", json={"date": "2026-11-20", "ids": [a, a]}).status_code == 400
    assert client.put("/api/v1/orders/order", json={"date": "2026-11-20"}).status_code == 400


def test_open_before(client, recipe):
    old = make(client, recipe, "2026-11-18")
    make(client, recipe, "2026-11-20")
    done = make(client, recipe, "2026-11-17")
    conn = connect(client.db_path)
    conn.execute("UPDATE production_order SET status = 'cancelled' WHERE id = ?", (done,))
    conn.close()
    r = client.get("/api/v1/orders/open-before", params={"date": "2026-11-20"})
    assert r.status_code == 200
    assert [o["id"] for o in r.json()["orders"]] == [old]


def test_overview_and_overrides(client, recipe):
    """Feste Sollmenge (Michael 30.11.2026, 11:5x): die Zeile steht genau so im Teig, die übrigen bleiben."""
    oid = make(client, recipe, "2026-11-20")
    ov = client.get(f"/api/v1/orders/{oid}/overview").json()
    assert ov["editable"] is True and len(ov["doughs"]) == 1
    before = {i["position"]: i["target_g"] for i in ov["doughs"][0]["items"]}
    r = client.put(f"/api/v1/orders/{oid}/overrides", json={"overrides": {"3": 40}})
    assert r.status_code == 200, r.text
    dough = r.json()["doughs"][0]
    after = {i["position"]: i["target_g"] for i in dough["items"]}
    assert after == {1: before[1], 2: before[2], 3: 40}
    assert [i["overridden"] for i in dough["items"]] == [False, False, True]
    assert dough["items"][2]["planned_g"] == before[3]
    assert dough["sum_g"] == dough["planned_sum_g"] + 40 - before[3]
    assert client.get(f"/api/v1/orders/{oid}").json()["changed_count"] == 1
    r = client.put(f"/api/v1/orders/{oid}/overrides", json={"overrides": {}})        # zurücksetzen
    assert {i["position"]: i["target_g"] for i in r.json()["doughs"][0]["items"]} == before
    assert client.put(f"/api/v1/orders/{oid}/overrides", json={"overrides": {"9": 5}}).status_code == 400
    assert client.put(f"/api/v1/orders/{oid}/overrides", json={"overrides": {"1": "x"}}).status_code == 400
    assert client.put(f"/api/v1/orders/{oid}/overrides", json={"overrides": {"1": 0}}).status_code == 400
    assert client.put("/api/v1/orders/9999/overrides", json={"overrides": {}}).status_code == 404


def test_changed_amount_hint_in_batch(client, recipe):
    oid = make(client, recipe, "2026-11-20")
    assert client.put(f"/api/v1/orders/{oid}/overrides", json={"overrides": {"3": 40}}).status_code == 200
    put(client, 700)
    r = client.post(f"/api/v1/orders/{oid}/start", json={"station": 1})
    assert r.status_code == 201, r.text
    batch = client.get(f"/api/v1/batches/{r.json()['id']}").json()
    salt = next(i for i in batch["items"] if i["position"] == 3)
    assert salt["target_g"] == 40 and salt["changed"] == {"planned_g": 20}
    assert next(i for i in batch["items"] if i["position"] == 1)["changed"] is None
    assert batch["changed"] == [{"position": 3, "name": salt["name"], "target_g": 40, "planned_g": 20}]


def test_create_order_with_overrides_refused(client, recipe):
    r = client.post("/api/v1/orders", json={"recipe_id": recipe, "basis_type": "total", "value": 1620,
                                            "overrides": [{"position": 3, "amount_g": 40}]})
    assert r.status_code == 400 and r.json()["code"] == "overrides_not_allowed"


def test_overrides_only_while_open(client, recipe):
    oid = make(client, recipe, "2026-11-20")
    put(client, 700)
    assert client.post(f"/api/v1/orders/{oid}/start", json={"station": 1}).status_code == 201
    r = client.put(f"/api/v1/orders/{oid}/overrides", json={"overrides": {"3": 40}})
    assert r.status_code == 409 and r.json()["code"] == "order_started"


def test_frequent_and_favorites(client, auth, recipe):
    assert client.get("/api/v1/stations/1/frequent-recipes").json()["recipes"] == []
    oid = make(client, recipe, "2026-11-20")
    put(client, 700)
    client.post(f"/api/v1/orders/{oid}/start", json={"station": 1})
    r = client.get("/api/v1/stations/1/frequent-recipes").json()["recipes"]
    assert [x["id"] for x in r] == [recipe] and r[0]["favorite"] is False
    assert client.get("/api/v1/stations/2/frequent-recipes").status_code == 409     # Waage 2 nicht eingerichtet
    # Favoriten nur mit PIN
    assert client.put("/api/v1/admin/stations/1/favorites", json={"recipe_ids": [recipe]}).status_code == 401
    r = client.put("/api/v1/admin/stations/1/favorites", headers=auth, json={"recipe_ids": [recipe]})
    assert r.status_code == 200 and r.json()["recipe_ids"] == [recipe]
    assert client.get("/api/v1/stations/1/frequent-recipes").json()["recipes"][0]["favorite"] is True
    assert client.put("/api/v1/admin/stations/1/favorites", headers=auth,
                      json={"recipe_ids": [recipe, recipe]}).status_code == 400
    assert client.put("/api/v1/admin/stations/1/favorites", headers=auth,
                      json={"recipe_ids": [9999]}).status_code == 400


def test_frequent_all_with_starts_0_10_83(client, auth, recipe):
    """M10-24: ``limit=0`` liefert alle gestarteten Rezepte mit Anzahl Starts, Favoriten vorn (auch mit 0 Starts)."""
    other = client.post("/api/v1/admin/recipes", headers=auth, json={"name": "Roggenbrot", "items": []}).json()["id"]
    for _ in range(2):
        oid = make(client, recipe, "2026-11-20")
        put(client, 700)
        r = client.post(f"/api/v1/orders/{oid}/start", json={"station": 1})
        assert r.status_code == 201, r.text
        bid = r.json()["id"]
        assert client.post(f"/api/v1/batches/{bid}/cancel", json={"station": 1, "confirm": True}).status_code == 200
    r = client.get("/api/v1/stations/1/frequent-recipes", params={"limit": 0}).json()["recipes"]
    assert [(x["id"], x["starts"], x["favorite"]) for x in r] == [(recipe, 2, False)]
    client.put("/api/v1/admin/stations/1/favorites", headers=auth, json={"recipe_ids": [other]})
    r = client.get("/api/v1/stations/1/frequent-recipes", params={"limit": 0}).json()["recipes"]
    assert [(x["id"], x["starts"], x["favorite"]) for x in r] == [(other, 0, True), (recipe, 2, False)]
    r = client.get("/api/v1/stations/1/frequent-recipes", params={"limit": 1}).json()["recipes"]
    assert [x["id"] for x in r] == [other]


def test_batch_items_carry_step_0_10_83(client, auth):
    """M10-25: jede Zutat der Charge trägt den Rezeptschritt ihrer fixierten Rezeptzeile (leer ohne Schritt)."""
    ids = []
    for name in ("Mehl S", "Wasser S", "Salz S"):
        r = client.post("/api/v1/admin/raw-materials", headers=auth, json={"name": name, "type": "standard",
                                                                             "tolerance": "5"})
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    r = client.post("/api/v1/admin/recipes", headers=auth, json={
        "name": "Schrittbrot", "steps": [{"name": "Vorteig"}, {"name": "Hauptteig"}],
        "items": [{"type": "raw_material", "raw_material_id": ids[0], "amount_g": 500, "step_no": 1},
                  {"type": "raw_material", "raw_material_id": ids[1], "amount_g": 300, "step_no": 2},
                  {"type": "raw_material", "raw_material_id": ids[2], "amount_g": 10}]})
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    conn = connect(client.db_path)
    conn.execute("UPDATE recipe SET locked = 0 WHERE id = ?", (rid,))
    conn.close()
    oid = make(client, rid, "2026-11-20", value=810)
    put(client, 700)
    r = client.post(f"/api/v1/orders/{oid}/start", json={"station": 1})
    assert r.status_code == 201, r.text
    items = {i["position"]: (i["step_no"], i["step_name"]) for i in r.json()["items"]}
    assert items == {1: (1, "Vorteig"), 2: (2, "Hauptteig"), 3: (None, None)}
