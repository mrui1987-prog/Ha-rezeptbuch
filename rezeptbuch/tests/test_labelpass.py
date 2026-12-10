"""C2-I Kennzeichnungspass-Import (docs/kennzeichnungspass-import.md 4, 6, 10) mit Ersatz-Leser."""

import copy

import pytest

from app.errors import ConflictError, ValidationError
from app.labelpass import convert, service as lp
from app.readers import client

from conftest import add_raw_material


def pass_daten(dl="DL-CFE-BC3", gueltig="2015-04-13", enthalten=None, kreuz="keine", salz=0.01,
               zutaten=None):
    return {
        "schema": 2, "quelle": {"art": "pdf", "datei": "x.pdf"}, "datenquelle": "datenlink",
        "hersteller": {"name": "BACK EUROP", "plz": "50189", "ort": "Elsdorf", "land": "Deutschland"},
        "produkt": {"datenlink_id": dl, "name": "Haselnusskerne", "gueltig_ab": gueltig,
                    "nummern": [{"typ": "MANUFACTURER", "wert": "100125"}]},
        "lebensmittel": {
            "bezeichnung": "Haselnüsse",
            "naehrwerte": {"bezug": {"wert": 100.0, "einheit": "g"}, "zustand": "UNPREPARED",
                           "werte": {"energie_kj": {"wert": 2629.0, "einheit": "kJ", "kleiner_als": False},
                                     "fett": {"wert": 61.0, "einheit": "g", "kleiner_als": False},
                                     "salz": {"wert": salz, "einheit": "g", "kleiner_als": True}},
                           "nicht_angegeben": ["ballaststoffe"]},
            "allergene": {"enthalten": [{"key": "schalenfruechte", "unter": ["haselnuesse"]}]
                          if enthalten is None else enthalten,
                          "kreuzkontamination": None if kreuz == "keine" else kreuz},
            "zutaten": zutaten or {"struktur": "STRUCTURED", "text": None,
                                   "eintraege": [{"name": "Haselnüsse", "anteil_text": "99,5 %", "unterzutaten": []},
                                                 {"name": "Öl", "anteil_text": None, "unterzutaten": []}]},
        },
        "plausibilitaet": [], "warnungen": [],
    }


def answer(daten=None, status="ok"):
    return {"format": "rezeptbuch-leser", "format_version": 1, "addon_version": "0.2.1",
            "leser": "kennzeichnungspass", "leser_schema": 2, "status": status, "meldung": None,
            "daten": daten if daten is not None else pass_daten(), "warnungen": [], "plausibilitaet": []}


@pytest.fixture
def env(conn, db_path, monkeypatch):
    monkeypatch.setenv("REZEPTBUCH_DB", str(db_path))
    answers = []
    monkeypatch.setattr(client, "read", lambda reader, pdf, name: answers.pop(0))
    return answers


def pdf(n=1):
    return b"%PDF-1.4 test " + str(n).encode()


def test_convert_storage_form():
    label, problems = convert.from_reader(pass_daten())
    assert problems == []
    assert label["ingredients_text"] == "Haselnüsse (99,5 %), Öl"
    assert label["allergens"]["contained"] == [["haselnuesse", 0], ["schalenfruechte", 0]]
    assert label["allergens_cross_state"] == "none"
    assert label["nutrients"]["energy_kj"] == ["value", 2629000, 0]
    assert label["nutrients"]["salt"] == ["value", 10, 1]
    assert label["nutrients"]["fibre"] == ["none", None, 0]
    assert label["nutrition_basis"] == "100g" and label["manufacturer_city"] == "50189 Elsdorf"


def test_convert_rejects_missing_id_and_odd_basis():
    d = pass_daten(dl=None)
    d["lebensmittel"]["naehrwerte"]["bezug"] = {"wert": 50, "einheit": "g"}
    label, problems = convert.from_reader(d)
    assert label is None and len(problems) == 2


def test_parent_not_marked_kept_under_parent():
    label, _ = convert.from_reader(pass_daten(enthalten=[
        {"key": "gluten", "unter": ["weizen"], "oberbegriff_nicht_angekreuzt": True}]))
    assert label["allergens"]["contained"] == [["gluten", 1], ["weizen", 0]]


def test_new_create_then_unchanged_then_changed(conn, env):
    env.append(answer())
    e = lp.preview(conn, pdf(), "a.pdf")
    assert e["kind"] == "new" and e["selectable"] and e["name_proposal"] == "Haselnusskerne"
    res = lp.commit(conn, {"entries": [{"token": e["token"], "action": "create", "name": "Haselnüsse gehackt"}]})
    rm_id = res["items"][0]["raw_material_id"]
    rm = conn.execute("SELECT * FROM raw_material WHERE id = ?", (rm_id,)).fetchone()
    assert rm["source"] == "datenlink" and rm["datenlink_id"] == "DL-CFE-BC3"
    assert rm["tolerance_unit"] == "percent" and rm["tolerance_value"] == 0       # K04-7
    assert lp.pdf_path(rm_id).read_bytes() == pdf()                                # K04-6
    shown = lp.get_label(conn, rm_id)
    hz = next(a for a in shown["allergens"] if a["code"] == "haselnuesse")
    assert hz["contained"] == "yes" and hz["cross"] == "unknown"                  # „keine Angabe“ ≠ „nein“
    assert next(a for a in shown["allergens"] if a["code"] == "milch")["contained"] == "no"

    env.append(answer())                                                           # gleicher Pass → unverändert
    e2 = lp.preview(conn, pdf(), "a.pdf")
    assert e2["kind"] == "update" and e2.get("unchanged") and not e2["selected"]

    d = pass_daten(gueltig="2020-01-01", enthalten=[{"key": "schalenfruechte", "unter": ["haselnuesse"]},
                                                    {"key": "milch", "unter": []}])
    env.append(answer(d))
    e3 = lp.preview(conn, pdf(2), "b.pdf")
    assert e3["selected"] and e3["allergens_added"] == ["Milch (einschl. Laktose) (enthalten)"]
    lp.commit(conn, {"entries": [{"token": e3["token"], "action": "update", "base": e3["base"]}]})
    assert lp.get_label(conn, rm_id)["valid_from"] == "2020-01-01"
    assert conn.execute("SELECT count(*) FROM change_log WHERE entity = 'raw_material_label'").fetchone()[0] == 2


def test_older_pass_not_preselected(conn, env):
    rm = add_raw_material(conn, 7, "Haselnüsse")
    env.append(answer(pass_daten(gueltig="2020-01-01")))
    e = lp.preview(conn, pdf(), None)
    lp.commit(conn, {"entries": [{"token": e["token"], "action": "assign", "raw_material_id": rm}]})
    env.append(answer(pass_daten(gueltig="2015-01-01", salz=0.5)))
    e2 = lp.preview(conn, pdf(2), None)
    assert not e2["selected"] and any("älterer Pass" in h for h in e2["hints"])


def test_changed_between_preview_and_commit(conn, env):
    rm = add_raw_material(conn, 7, "Haselnüsse")
    env.append(answer())
    e = lp.preview(conn, pdf(), None)
    lp.commit(conn, {"entries": [{"token": e["token"], "action": "assign", "raw_material_id": rm}]})
    env.append(answer(pass_daten(salz=0.2)))
    e2 = lp.preview(conn, pdf(2), None)
    env.append(answer(pass_daten(salz=0.3)))
    e3 = lp.preview(conn, pdf(3), None)
    lp.commit(conn, {"entries": [{"token": e3["token"], "action": "update", "base": e3["base"]}]})
    with pytest.raises(ConflictError) as exc:
        lp.commit(conn, {"entries": [{"token": e2["token"], "action": "update", "base": e2["base"]}]})
    assert exc.value.code == "changed_since_preview"


def test_assign_target_with_other_pass_rejected_all_or_nothing(conn, env):
    a = add_raw_material(conn, 1, "Haselnüsse")
    b = add_raw_material(conn, 2, "Mandeln")
    env.append(answer(pass_daten(dl="DL-1")))
    e1 = lp.preview(conn, pdf(1), None)
    lp.commit(conn, {"entries": [{"token": e1["token"], "action": "assign", "raw_material_id": a}]})
    env += [answer(pass_daten(dl="DL-2")), answer(pass_daten(dl="DL-3"))]
    e2, e3 = lp.preview(conn, pdf(2), None), lp.preview(conn, pdf(3), None)
    with pytest.raises(ConflictError) as exc:                                      # R04-4
        lp.commit(conn, {"entries": [{"token": e2["token"], "action": "assign", "raw_material_id": b},
                                     {"token": e3["token"], "action": "assign", "raw_material_id": a}]})
    assert exc.value.code == "other_pass"
    assert conn.execute("SELECT datenlink_id FROM raw_material WHERE id = ?", (b,)).fetchone()[0] is None


def test_duplicate_pass_in_run_rejected(conn, env):
    env += [answer(), answer()]
    e1, e2 = lp.preview(conn, pdf(1), "a.pdf"), lp.preview(conn, pdf(2), "b.pdf")
    with pytest.raises(ConflictError) as exc:
        lp.commit(conn, {"entries": [{"token": e1["token"], "action": "create", "name": "A"},
                                     {"token": e2["token"], "action": "create", "name": "B"}]})
    assert exc.value.code == "duplicate_pass"


def test_unreadable_and_wrong_version_not_selectable(conn, env):
    env.append(answer(status="unlesbar"))
    assert not lp.preview(conn, pdf(1), None)["selectable"]
    bad = answer()
    bad["format_version"] = 2
    env.append(bad)
    e = lp.preview(conn, pdf(2), None)
    assert not e["selectable"] and "aktualisieren" in e["message"]
    with pytest.raises(ConflictError):
        lp.commit(conn, {"entries": [{"token": e["token"], "action": "create", "name": "X"}]})


def test_too_many_and_bad_token(conn, env):
    with pytest.raises(ValidationError):
        lp.commit(conn, {"entries": [{"token": "0" * 64, "action": "create"}] * 51})
    with pytest.raises(ValidationError):
        lp.commit(conn, {"entries": [{"token": "../x", "action": "create"}]})


def test_archived_raw_material_updated_stays_archived(conn, env):
    rm = add_raw_material(conn, 7, "Haselnüsse")
    env.append(answer())
    e = lp.preview(conn, pdf(), None)
    lp.commit(conn, {"entries": [{"token": e["token"], "action": "assign", "raw_material_id": rm}]})
    conn.execute("UPDATE raw_material SET archived = 1 WHERE id = ?", (rm,))
    env.append(answer(pass_daten(salz=0.4)))
    e2 = lp.preview(conn, pdf(2), None)
    assert e2["kind"] == "update" and any("archiviert" in h for h in e2["hints"])
    lp.commit(conn, {"entries": [{"token": e2["token"], "action": "update", "base": e2["base"]}]})
    assert conn.execute("SELECT archived FROM raw_material WHERE id = ?", (rm,)).fetchone()[0] == 1


def test_unlink(conn, env):
    rm = add_raw_material(conn, 7, "Haselnüsse")
    env.append(answer())
    e = lp.preview(conn, pdf(), None)
    lp.commit(conn, {"entries": [{"token": e["token"], "action": "assign", "raw_material_id": rm}]})
    lp.unlink(conn, rm)
    row = conn.execute("SELECT source, datenlink_id FROM raw_material WHERE id = ?", (rm,)).fetchone()
    assert tuple(row) == ("own", None)
    assert not lp.get_label(conn, rm)["has_label"] and not lp.pdf_path(rm).exists()
    with pytest.raises(ConflictError):
        lp.unlink(conn, rm)


def test_reader_unreachable(conn, db_path, monkeypatch):
    monkeypatch.setenv("REZEPTBUCH_DB", str(db_path))
    monkeypatch.setenv("REZEPTBUCH_READER_URL", "http://127.0.0.1:9")
    with pytest.raises(ConflictError) as exc:
        lp.preview(conn, pdf(), None)
    assert exc.value.code == "reader_unreachable"
    assert lp.reader_status()["reachable"] is False


def test_plain_text_ingredients_and_none():
    label, _ = convert.from_reader(pass_daten(zutaten={"struktur": "PLAINTEXT", "eintraege": [], "text": "Mehl, Salz"}))
    assert label["ingredients_text"] == "Mehl, Salz"
    d = copy.deepcopy(pass_daten())
    d["lebensmittel"]["zutaten"] = None
    d["lebensmittel"]["naehrwerte"] = None
    label, _ = convert.from_reader(d)
    assert label["ingredients_state"] == "none" and label["nutrients"] == {} and label["nutrition_basis"] is None
