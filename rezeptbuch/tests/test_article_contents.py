"""Tests: Artikelinhalte im Planer – Rezept/Rohstoff mit Artikeln verknüpfen (Michael 02.12.2026, 11:54 / 12:26)."""

import pytest

from app.articles import service
from app.errors import NotFoundError, ValidationError
from conftest import add_raw_material, add_recipe


def art(conn, no, name, ppw=None):
    return conn.execute("INSERT INTO sales_article (register_no, name, pieces_per_whole) VALUES (?, ?, ?)",
                        (no, name, ppw)).lastrowid


@pytest.fixture
def data(conn):
    kirsch, _ = add_recipe(conn, 10, "Kirschfüllung")
    teig, _ = add_recipe(conn, 11, "Mürbeteig")
    mehl = add_raw_material(conn, 100, "Weizenmehl 550")
    a1 = art(conn, 287, "Kirschstreusel", 12)
    a2 = art(conn, 300, "Kirschtasche")
    a3 = art(conn, 301, "Kirschkuchen", 14)
    service.set_lines(conn, a1, [{"kind": "recipe", "recipe_id": teig, "amount_g": 900},
                                 {"kind": "recipe", "recipe_id": kirsch, "amount_g": 700},
                                 {"kind": "raw", "raw_material_id": mehl, "amount_g": 50}])
    service.set_lines(conn, a2, [{"kind": "recipe", "recipe_id": kirsch, "amount_g": 30}])
    return {"kirsch": kirsch, "teig": teig, "mehl": mehl, "a1": a1, "a2": a2, "a3": a3}


def test_counts_and_view(conn, data):
    c = service.content_link_counts(conn)
    assert c["recipe"][str(data["kirsch"])] == 2 and c["recipe"][str(data["teig"])] == 1
    assert c["raw"][str(data["mehl"])] == 1
    v = service.content_links(conn, "recipe", data["kirsch"])
    assert v["item"]["name"] == "Kirschfüllung"
    assert [(ln["name"], ln["amount_g"], ln["per"]) for ln in v["links"]] == [
        ("Kirschstreusel", 700, "Ganzes"), ("Kirschtasche", 30, "Stück")]


def test_set_changes_removes_and_adds_without_touching_other_lines(conn, data):
    v = service.content_links(conn, "recipe", data["kirsch"])
    by = {ln["name"]: ln for ln in v["links"]}
    res = service.set_content_links(conn, "recipe", data["kirsch"], {"links": [
        {"line_id": by["Kirschstreusel"]["line_id"], "amount_g": 750},   # Menge geändert
        {"article_id": data["a3"], "amount_g": 1200},                    # neu
    ]})                                                                  # Kirschtasche entfernt
    assert res["changed_articles"] == 3
    assert [(ln["name"], ln["amount_g"]) for ln in res["links"]] == [("Kirschkuchen", 1200), ("Kirschstreusel", 750)]
    a1 = service.get_article(conn, data["a1"])
    assert [(ln["kind"], ln["name"], ln["amount_g"]) for ln in a1["lines"]] == [
        ("recipe", "Mürbeteig", 900), ("recipe", "Kirschfüllung", 750), ("raw", "Weizenmehl 550", 50)]
    assert service.get_article(conn, data["a2"])["lines"] == []
    a3 = service.get_article(conn, data["a3"])
    assert a3["lines"][0]["name"] == "Kirschfüllung" and a3["lines"][0]["position"] == 1


def test_raw_material_links(conn, data):
    res = service.set_content_links(conn, "raw", data["mehl"], {"links": [
        {"line_id": service.content_links(conn, "raw", data["mehl"])["links"][0]["line_id"], "amount_g": 60},
        {"article_id": data["a2"], "amount_g": 5}]})
    assert sorted((ln["name"], ln["amount_g"]) for ln in res["links"]) == [("Kirschstreusel", 60), ("Kirschtasche", 5)]
    assert [ln["kind"] for ln in service.get_article(conn, data["a2"])["lines"]] == ["recipe", "raw"]


def test_invalid_amount_rolls_back_everything(conn, data):
    v = service.content_links(conn, "recipe", data["kirsch"])
    with pytest.raises(ValidationError) as exc:
        service.set_content_links(conn, "recipe", data["kirsch"], {"links": [
            {"line_id": v["links"][0]["line_id"], "amount_g": 800},
            {"line_id": v["links"][1]["line_id"], "amount_g": 0}]})
    assert "Kirschtasche" in exc.value.message
    assert [ln["amount_g"] for ln in service.content_links(conn, "recipe", data["kirsch"])["links"]] == [700, 30]


def test_unknown_line_and_kind(conn, data):
    with pytest.raises(ValidationError):
        service.set_content_links(conn, "recipe", data["kirsch"], {"links": [{"line_id": 999999, "amount_g": 5}]})
    with pytest.raises(ValidationError):
        service.content_links(conn, "article", data["kirsch"])
    with pytest.raises(NotFoundError):
        service.content_links(conn, "recipe", 999999)


def test_api_routes(conn, data):
    fastapi = pytest.importorskip("fastapi")
    from app.articles import router
    paths = {r.path for r in router.router.routes}
    assert "/api/v1/articles/content-links" in paths
    assert "/api/v1/admin/articles/content-links/{kind}/{item_id}" in paths
    order = [r.path for r in router.router.routes]
    assert order.index("/api/v1/articles/content-links") < order.index("/api/v1/articles/{article_id}")
