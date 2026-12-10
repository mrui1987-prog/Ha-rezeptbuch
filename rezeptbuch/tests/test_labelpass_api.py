"""API-Tests Kennzeichnungspass C2-I (laufen im GitHub-Testlauf)."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.readers import client as reader  # noqa: E402

from test_labelpass import answer  # noqa: E402

H = "X-Rezeptbuch-Session"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("REZEPTBUCH_DB", str(tmp_path / "rezeptbuch.db"))
    with TestClient(app) as c:
        yield c


@pytest.fixture
def auth(client):
    return {H: client.post("/api/v1/admin/login", json={"pin": "1234"}).json()["session"]}


def test_preview_commit_label_pdf_unlink(client, auth, monkeypatch):
    monkeypatch.setattr(reader, "read", lambda r, pdf, name: answer())
    url = "/api/v1/admin/imports/labelpass/preview"
    assert client.post(url, content=b"%PDF-1").status_code == 401
    pre = client.post(url, content=b"%PDF-1", headers=dict(auth, **{"X-Dateiname": "pass.pdf"}))
    assert pre.status_code == 200 and pre.json()["kind"] == "new"
    res = client.post("/api/v1/admin/imports/labelpass/commit", headers=auth, json={"entries": [
        {"token": pre.json()["token"], "action": "create", "name": "Haselnüsse"}]})
    assert res.status_code == 200, res.text
    rm = res.json()["items"][0]["raw_material_id"]
    lab = client.get(f"/api/v1/raw-materials/{rm}/label")                  # ohne PIN lesbar (K04-4)
    assert lab.status_code == 200 and lab.json()["has_label"] and lab.json()["pdf"]
    item = client.get(f"/api/v1/raw-materials/{rm}").json()
    assert item["source"] == "datenlink" and item["label_valid_from"] == "2015-04-13"
    assert client.get("/api/v1/raw-materials?no_label=true").json() == []
    pdf = client.get(f"/api/v1/admin/raw-materials/{rm}/label.pdf", headers=auth)
    assert pdf.status_code == 200 and pdf.content == b"%PDF-1"
    assert client.delete(f"/api/v1/admin/raw-materials/{rm}/label").status_code == 401
    assert client.delete(f"/api/v1/admin/raw-materials/{rm}/label", headers=auth).status_code == 204
    assert client.get(f"/api/v1/raw-materials/{rm}").json()["source"] == "own"


def test_reader_status_unreachable(client, auth, monkeypatch):
    monkeypatch.setenv("REZEPTBUCH_READER_URL", "http://127.0.0.1:9")
    res = client.get("/api/v1/admin/readers/status", headers=auth)
    assert res.status_code == 200 and res.json()["reachable"] is False
    pre = client.post("/api/v1/admin/imports/labelpass/preview", content=b"%PDF-1", headers=auth)
    assert pre.status_code == 409 and pre.json()["code"] == "reader_unreachable"
