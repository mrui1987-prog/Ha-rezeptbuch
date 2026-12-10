"""Kennzeichnungspass-Import C2-I (docs/kennzeichnungspass-import.md 4, 6; M04-8, M04-10, M04-16, K04-6–K04-9).

Ablauf: PDF → Add-on 3 → Probelauf-Eintrag (Datei unter /data/kennzeichnungspaesse/probelauf, nichts in der
Datenbank) → Bericht je Pass → Import aller gewählten Einträge in einer Transaktion. Beim Import wird jeder
Eintrag noch einmal gegen den aktuellen Datenbankstand geprüft; hat sich seit dem Probelauf etwas geändert,
wird nichts gespeichert (Abschnitt 6, Schritt 5).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import sqlite3
import time
from pathlib import Path

from ..db import transaction
from ..db.connection import default_db_path
from ..errors import ConflictError, NotFoundError, ValidationError
from ..raw_materials import service as raw_materials
from ..readers import client
from . import convert

logger = logging.getLogger(__name__)

READER = "kennzeichnungspass"
FORMAT_VERSIONS = {1}          # JSON-Vertrag, den Add-on 1 versteht (15.3)
SCHEMAS = {2}                  # Schema des Kennzeichnungspass-Lesers
MAX_PER_RUN = 50               # M04-10
TMP_MAX_AGE_S = 24 * 3600
_TOKEN = re.compile(r"[0-9a-f]{64}")
_WORD = re.compile(r"[0-9a-zäöüß]+")
HAFTUNG = "Angaben des Datengebers, ohne Gewähr; ersetzt nicht die Prüfung durch den Betrieb."


def labels_dir() -> Path:
    """PDF-Ablage (K04-6): je Rohstoff der zuletzt importierte Pass, in der HA-Sicherung enthalten."""
    return default_db_path().parent / "kennzeichnungspaesse"


def _tmp_dir() -> Path:
    d = labels_dir() / "probelauf"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cleanup_tmp() -> None:
    limit = time.time() - TMP_MAX_AGE_S
    for f in _tmp_dir().iterdir():
        try:
            if f.stat().st_mtime < limit:
                f.unlink()
        except OSError:
            pass


def pdf_path(raw_material_id: int) -> Path:
    return labels_dir() / f"{int(raw_material_id)}.pdf"


# -- gespeicherten Stand lesen -------------------------------------------------------------

def stored_label(conn: sqlite3.Connection, raw_material_id: int) -> dict | None:
    row = conn.execute("SELECT l.*, r.datenlink_id FROM raw_material_label l JOIN raw_material r "
                       "ON r.id = l.raw_material_id WHERE l.raw_material_id = ?", (raw_material_id,)).fetchone()
    if row is None:
        return None
    label = {k: row[k] for k in convert.LABEL_FIELDS}
    label["datenlink_id"] = row["datenlink_id"]
    label["allergens"] = {"contained": [], "cross": []}
    for a in conn.execute("SELECT kind, allergen_code, parent_not_marked FROM raw_material_allergen "
                          "WHERE raw_material_id = ?", (raw_material_id,)):
        label["allergens"][a["kind"]].append([a["allergen_code"], a["parent_not_marked"]])
    label["nutrients"] = {n["nutrient_code"]: [n["state"], n["value_milli"], n["less_than"]] for n in conn.execute(
        "SELECT nutrient_code, state, value_milli, less_than FROM raw_material_nutrient WHERE raw_material_id = ?",
        (raw_material_id,))}
    label["plausibility"] = json.loads(row["plausibility"]) if row["plausibility"] else []
    label["file_name"] = row["file_name"]
    label["file_sha256"] = row["file_sha256"]
    label["imported_at"] = row["imported_at"]
    return label


def _allergen_names(conn) -> dict:
    return {r["code"]: r["name"] for r in conn.execute("SELECT code, name FROM allergen")}


# -- Vergleich alt → neu (R04-6) ------------------------------------------------------------

_FIELD_TEXT = {
    "data_source": "Datenquelle", "manufacturer_name": "Hersteller", "manufacturer_city": "Ort",
    "manufacturer_country": "Land", "product_no": "Produktnummer", "gtin": "GTIN",
    "product_name": "Bezeichnung im Pass", "valid_from": "Gültig ab", "ingredients_text": "Zutaten",
    "nutrition_basis": "Nährwerte je", "nutrition_preparation": "Zustand",
}


def _codes(label: dict | None, kind: str) -> set | None:
    if label is None:
        return set()
    if label[f"allergens_{kind}_state"] == "none":
        return None
    return {c for c, _ in label["allergens"][kind]}


def _nutrient_text(v) -> str:
    if v is None:
        return "–"
    state, milli, lt = v
    return "keine Angabe" if state == "none" else ("< " if lt else "") + convert.milli_text(milli)


def compare(conn, old: dict | None, new: dict) -> dict:
    """Änderungen als Text, neue/wegfallende Allergene markiert (R04-6)."""
    names = _allergen_names(conn)
    changes = []
    for f, text in _FIELD_TEXT.items():
        a, b = (old or {}).get(f), new.get(f)
        if f == "ingredients_text":
            a = a if (old or {}).get("ingredients_state") == "text" else ("keine Angabe" if old else None)
            b = b if new["ingredients_state"] == "text" else "keine Angabe"
        if a != b:
            changes.append({"field": f, "label": text, "old": a, "new": b})
    added, removed = [], []
    for kind, text in (("contained", "enthalten"), ("cross", "Spuren")):
        a, b = _codes(old, kind), _codes(new, kind)
        if a != b:
            fmt = lambda s: "keine Angabe" if s is None else (", ".join(sorted(names.get(c, c) for c in s)) or "keine")  # noqa: E731
            changes.append({"field": f"allergens_{kind}", "label": f"Allergene ({text})", "old": fmt(a) if old else None,
                            "new": fmt(b)})
        if b is not None and old is not None:
            for c in sorted(b - (a or set())):
                added.append(f"{names.get(c, c)} ({text})")
        if a is not None and old is not None:
            for c in sorted(a - (b or set())):
                removed.append(f"{names.get(c, c)} ({text})")
    for code in convert.NUTRIENT_ORDER:
        a = (old or {}).get("nutrients", {}).get(code) if old else None
        b = new["nutrients"].get(code)
        if a != b:
            lbl, unit = convert.NUTRIENT_LABELS[code]
            changes.append({"field": "nutrient_" + code, "label": f"{lbl} ({unit})",
                            "old": _nutrient_text(a) if old else None, "new": _nutrient_text(b)})
    return {"changes": changes, "allergens_added": added, "allergens_removed": removed}


# -- Probelauf (Abschnitt 6, Schritte 1–4) ------------------------------------------------

def _suggestions(conn, text: str, limit: int = 6) -> list[dict]:
    words = set(_WORD.findall((text or "").casefold()))
    scored = []
    for r in conn.execute("SELECT id, number, name, display_name FROM raw_material WHERE archived = 0 "
                          "AND datenlink_id IS NULL AND type IN ('standard', 'flour')"):
        score = len(words & set(_WORD.findall(f"{r['name']} {r['display_name'] or ''}".casefold())))
        if score:
            scored.append((-score, r["number"], {"id": r["id"], "number": r["number"], "name": r["name"]}))
    scored.sort(key=lambda x: x[:2])
    return [x[2] for x in scored[:limit]]


def _match(conn, datenlink_id: str | None):
    """Rohstoff mit dieser datenlink-ID – aktive zuerst, sonst archiviert (M04-16, R04-5)."""
    if not datenlink_id:
        return None
    return conn.execute("SELECT id, number, name, archived FROM raw_material WHERE datenlink_id = ? "
                        "ORDER BY archived, id LIMIT 1", (datenlink_id,)).fetchone()


def _compatible(res: dict) -> bool:
    """JSON-Vertrag und Schema, die Add-on 1 versteht (15.3); andere werden mit Meldung abgelehnt."""
    return res.get("format") in (None, "rezeptbuch-leser") and res.get("format_version", 1) in FORMAT_VERSIONS \
        and res.get("leser_schema", 2) in SCHEMAS


def _entry(conn, token: str, saved: dict) -> dict:
    res = saved["reader"]
    file_name = saved.get("file_name")
    entry = {"token": token, "file_name": file_name, "status": res.get("status"),
             "message": res.get("meldung"), "warnings": res.get("warnungen") or [],
             "plausibility": res.get("plausibilitaet") or [], "selectable": False, "selected": False,
             "hints": []}
    if not _compatible(res):
        entry["status"] = "fehler"
        entry["message"] = "Leser passt nicht zu dieser Version – Add-on „HA-Rezeptbuch Leser“ aktualisieren."
        return entry
    daten = res.get("daten") or {}
    produkt = daten.get("produkt") or {}
    entry.update({"datenlink_id": produkt.get("datenlink_id"),
                  "product_name": produkt.get("name") or (daten.get("lebensmittel") or {}).get("bezeichnung"),
                  "manufacturer": (daten.get("hersteller") or {}).get("name"),
                  "valid_from": produkt.get("gueltig_ab")})
    if res.get("status") != "ok":
        entry["message"] = res.get("meldung") or "Pass nicht lesbar – nichts wird übernommen."
        return entry
    label, problems = convert.from_reader(daten, res.get("plausibilitaet"))
    if label is None:
        entry["status"] = "unlesbar"
        entry["message"] = " ".join(problems)
        return entry
    hit = _match(conn, label["datenlink_id"])
    old = stored_label(conn, hit["id"]) if hit else None
    entry["selectable"] = True
    entry["selected"] = True
    if hit:
        diff = compare(conn, old, label)
        entry.update({"kind": "update", "raw_material": {"id": hit["id"], "number": hit["number"],
                                                         "name": hit["name"], "archived": bool(hit["archived"])},
                      "base": convert.fingerprint(old), **diff})
        if hit["archived"]:
            entry["hints"].append("Rohstoff ist archiviert – wird aktualisiert und bleibt archiviert.")
        if not diff["changes"]:
            entry["unchanged"] = True
            entry["selected"] = False
            entry["hints"].append("unverändert")
        if old and old.get("valid_from") and label.get("valid_from") and label["valid_from"] < old["valid_from"]:
            entry["selected"] = False
            entry["hints"].append(f"älterer Pass als gespeichert (gespeichert: gültig ab {old['valid_from']}).")
    else:
        entry.update({"kind": "new", "suggestions": _suggestions(conn, entry.get("product_name") or ""),
                      "name_proposal": (entry.get("product_name") or "").strip()[:100],
                      "changes": compare(conn, None, label)["changes"], "allergens_added": [],
                      "allergens_removed": [], "base": None})
        entry["hints"].append("Neu: einem vorhandenen Rohstoff zuordnen oder neu anlegen.")
    return entry


def preview(conn: sqlite3.Connection, pdf: bytes, file_name: str | None) -> dict:
    """Ein PDF → Add-on 3 → Bericht (nichts in der Datenbank gespeichert)."""
    if not pdf.startswith(b"%PDF-"):
        raise ValidationError("Kein PDF.", code="not_pdf")
    _cleanup_tmp()
    res = client.read(READER, pdf, file_name)
    token = hashlib.sha256(pdf).hexdigest()
    tmp = _tmp_dir()
    (tmp / f"{token}.pdf").write_bytes(pdf)
    saved = {"file_name": file_name, "reader": res}
    (tmp / f"{token}.json").write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    return _entry(conn, token, saved)


def _load(token: str) -> dict:
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise ValidationError("Ungültige Probelauf-Kennung.", code="bad_token")
    f = _tmp_dir() / f"{token}.json"
    if not f.exists():
        raise ConflictError("Probelauf abgelaufen – bitte die PDFs neu laden.", code="preview_expired")
    return json.loads(f.read_text(encoding="utf-8"))


# -- Import (Abschnitt 6, Schritte 5–6) ---------------------------------------------------

def _write_label(conn, raw_material_id: int, label: dict, file_name: str | None, sha: str) -> None:
    conn.execute("DELETE FROM raw_material_allergen WHERE raw_material_id = ?", (raw_material_id,))
    conn.execute("DELETE FROM raw_material_nutrient WHERE raw_material_id = ?", (raw_material_id,))
    conn.execute("DELETE FROM raw_material_label WHERE raw_material_id = ?", (raw_material_id,))
    cols = ["raw_material_id", *convert.LABEL_FIELDS, "plausibility", "file_name", "file_sha256"]
    vals = [raw_material_id, *(label[k] for k in convert.LABEL_FIELDS),
            json.dumps(label["plausibility"], ensure_ascii=False) if label["plausibility"] else None,
            file_name, sha]
    conn.execute(f"INSERT INTO raw_material_label ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", vals)
    for kind in ("contained", "cross"):
        for code, pnm in label["allergens"][kind]:
            conn.execute("INSERT INTO raw_material_allergen (raw_material_id, kind, allergen_code, parent_not_marked) "
                         "VALUES (?, ?, ?, ?)", (raw_material_id, kind, code, pnm))
    for code, (state, milli, lt) in label["nutrients"].items():
        conn.execute("INSERT INTO raw_material_nutrient (raw_material_id, nutrient_code, state, value_milli, less_than) "
                     "VALUES (?, ?, ?, ?, ?)", (raw_material_id, code, state, milli, lt))
    conn.execute("UPDATE raw_material SET source = 'datenlink', datenlink_id = ?, "
                 "updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ?",
                 (label["datenlink_id"], raw_material_id))


def _summary(label: dict | None, reader_version=None) -> dict | None:
    if label is None:
        return None
    out = {"datenlink_id": label.get("datenlink_id"), "valid_from": label.get("valid_from"),
           "manufacturer": label.get("manufacturer_name"), "product_no": label.get("product_no"),
           "allergens_contained": None if label["allergens_contained_state"] == "none"
           else [c for c, _ in label["allergens"]["contained"]]}
    if reader_version:
        out["reader_version"] = reader_version
    return out


def _log(conn, raw_material_id: int, old: dict | None, new: dict | None, source: str) -> None:
    conn.execute("INSERT INTO change_log (source, entity, entity_id, action, old_values, new_values) "
                 "VALUES (?, 'raw_material_label', ?, 'update', ?, ?)",
                 (source, raw_material_id, json.dumps({"label": old}, ensure_ascii=False),
                  json.dumps({"label": new}, ensure_ascii=False)))


def commit(conn: sqlite3.Connection, payload: dict) -> dict:
    """Gewählte Einträge in einem Schritt speichern (M04-10). ``entries``: je Eintrag ``token``, ``action``
    (``update`` / ``assign`` mit ``raw_material_id`` / ``create`` mit ``name``) und ``base`` aus dem Probelauf."""
    entries = (payload or {}).get("entries")
    if not isinstance(entries, list) or not entries:
        raise ValidationError("Keine Pässe gewählt.", code="nothing_selected")
    if len(entries) > MAX_PER_RUN:
        raise ValidationError(f"Höchstens {MAX_PER_RUN} Pässe je Durchgang.", code="too_many")
    prepared, seen = [], {}
    for e in entries:
        if not isinstance(e, dict):
            raise ValidationError("Ungültiger Eintrag.")
        saved = _load(e.get("token"))
        res = saved["reader"]
        if res.get("status") != "ok" or not _compatible(res):
            raise ConflictError(f"{saved.get('file_name') or 'PDF'}: nicht übernehmbar.", code="not_selectable")
        label, problems = convert.from_reader(res.get("daten") or {}, res.get("plausibilitaet"))
        if label is None:
            raise ConflictError(f"{saved.get('file_name') or 'PDF'}: " + " ".join(problems), code="not_selectable")
        dl = label["datenlink_id"]
        if dl in seen:
            raise ConflictError(f"Pass {dl} ist zweimal gewählt ({seen[dl]} und {saved.get('file_name')}) – "
                                "nur den jüngsten übernehmen (R04-8).", code="duplicate_pass")
        seen[dl] = saved.get("file_name")
        prepared.append((e, saved, label))

    done = []
    with transaction(conn):
        for e, saved, label in prepared:
            name = saved.get("file_name") or label["datenlink_id"]
            action = e.get("action")
            hit = _match(conn, label["datenlink_id"])
            if action == "update":
                if hit is None or convert.fingerprint(stored_label(conn, hit["id"])) != e.get("base") \
                        or (e.get("raw_material_id") not in (None, hit["id"])):
                    raise ConflictError(f"{name}: Daten haben sich seit dem Probelauf geändert – bitte neu prüfen.",
                                        code="changed_since_preview")
                rm_id = hit["id"]
            elif action in ("assign", "create"):
                if hit is not None:
                    raise ConflictError(f"{name}: Pass gehört schon zu Rohstoff Nr. {hit['number']} "
                                        f"„{hit['name']}“ – bitte neu prüfen.", code="changed_since_preview")
                if action == "assign":
                    rm_id = e.get("raw_material_id")
                    row = conn.execute("SELECT id, number, name, datenlink_id, type FROM raw_material WHERE id = ?",
                                       (rm_id,)).fetchone() if isinstance(rm_id, int) else None
                    if row is None:
                        raise ValidationError(f"{name}: Rohstoff für die Zuordnung fehlt.", code="target_missing")
                    if row["datenlink_id"]:
                        raise ConflictError(f"{name}: Rohstoff Nr. {row['number']} „{row['name']}“ hat schon einen "
                                            "anderen Pass – anderer Hersteller/anderes Produkt: bitte neuen Rohstoff "
                                            "anlegen und „Rohstoff austauschen“ nutzen (R04-4).", code="other_pass")
                    if row["type"] not in ("standard", "flour"):
                        raise ValidationError(f"{name}: Pässe nur für Rohstoffe (Standard/Mehl).", code="wrong_type")
                else:
                    new_name = (e.get("name") or "").strip()
                    if not new_name:
                        raise ValidationError(f"{name}: Name für den neuen Rohstoff fehlt.", field="name")
                    # K04-7: Toleranz 0 % (Filter „0 %“ findet ihn), Typ Standard, nächste freie Nummer
                    rm_id = raw_materials.create_in_tx(conn, {"name": new_name, "type": "standard",
                                                              "tolerance_unit": "percent", "tolerance": "0"},
                                                       source="import")
            else:
                raise ValidationError(f"{name}: unbekannte Aktion.", code="bad_action")
            old = stored_label(conn, rm_id)
            _write_label(conn, rm_id, label, saved.get("file_name"), e["token"])
            _log(conn, rm_id, _summary(old), _summary(label, saved["reader"].get("addon_version")), "import")
            row = conn.execute("SELECT number, name, archived FROM raw_material WHERE id = ?", (rm_id,)).fetchone()
            done.append({"raw_material_id": rm_id, "number": row["number"], "name": row["name"],
                         "action": action, "token": e["token"], "created": action == "create"})
    # PDF ablegen (K04-6) erst nach erfolgreichem Speichern; ein Fehler hier ändert die Daten nicht mehr
    target = labels_dir()
    target.mkdir(parents=True, exist_ok=True)
    for d in done:
        src = _tmp_dir() / f"{d['token']}.pdf"
        try:
            shutil.copyfile(src, pdf_path(d["raw_material_id"]))
        except OSError as exc:
            logger.warning("Pass-PDF für Rohstoff %s nicht abgelegt: %s", d["raw_material_id"], exc)
    logger.info("Kennzeichnungspässe übernommen: %d", len(done))
    return {"imported": len(done), "items": [{k: v for k, v in d.items() if k != "token"} for d in done]}


# -- Anzeige, Zuordnung lösen -------------------------------------------------------------

def get_label(conn: sqlite3.Connection, raw_material_id: int) -> dict:
    rm = conn.execute("SELECT id, source, datenlink_id FROM raw_material WHERE id = ?", (raw_material_id,)).fetchone()
    if rm is None:
        raise NotFoundError("Rohstoff nicht gefunden.", code="not_found")
    label = stored_label(conn, raw_material_id)
    out = {"raw_material_id": rm["id"], "source": rm["source"], "datenlink_id": rm["datenlink_id"],
           "has_label": label is not None, "disclaimer": HAFTUNG}
    if label is None:
        return out

    def state(kind, code):
        if label[f"allergens_{kind}_state"] == "none":
            return "unknown"
        return "yes" if any(c == code for c, _ in label["allergens"][kind]) else "no"

    pnm = {c for kind in ("contained", "cross") for c, p in label["allergens"][kind] if p}
    allergens = [{"code": a["code"], "name": a["name"], "parent_code": a["parent_code"],
                  "contained": state("contained", a["code"]), "cross": state("cross", a["code"]),
                  "parent_not_marked": a["code"] in pnm}
                 for a in conn.execute("SELECT code, name, parent_code FROM allergen ORDER BY sort_order")]
    nutrients = []
    for code in convert.NUTRIENT_ORDER:
        lbl, unit = convert.NUTRIENT_LABELS[code]
        v = label["nutrients"].get(code)
        nutrients.append({"code": code, "label": lbl, "unit": unit,
                          "state": "missing" if v is None else v[0],
                          "value": None if v is None or v[0] == "none" else convert.milli_text(v[1]),
                          "value_milli": None if v is None else v[1], "less_than": bool(v and v[2])})
    out.update({k: label[k] for k in convert.LABEL_FIELDS})
    out.update({"allergens": allergens, "nutrients": nutrients, "plausibility": label["plausibility"],
                "file_name": label["file_name"], "imported_at": label["imported_at"],
                "pdf": pdf_path(raw_material_id).exists()})
    return out


def unlink(conn: sqlite3.Connection, raw_material_id: int) -> None:
    """„Zuordnung lösen“ (K04-9): Pass-Daten weg, Herkunft wieder „eigen“, datenlink-ID frei."""
    old = stored_label(conn, raw_material_id)
    rm = conn.execute("SELECT datenlink_id FROM raw_material WHERE id = ?", (raw_material_id,)).fetchone()
    if rm is None:
        raise NotFoundError("Rohstoff nicht gefunden.", code="not_found")
    if old is None and rm["datenlink_id"] is None:
        raise ConflictError("Dem Rohstoff ist kein Pass zugeordnet.", code="no_label")
    with transaction(conn):
        conn.execute("DELETE FROM raw_material_allergen WHERE raw_material_id = ?", (raw_material_id,))
        conn.execute("DELETE FROM raw_material_nutrient WHERE raw_material_id = ?", (raw_material_id,))
        conn.execute("DELETE FROM raw_material_label WHERE raw_material_id = ?", (raw_material_id,))
        conn.execute("UPDATE raw_material SET source = 'own', datenlink_id = NULL, "
                     "updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ?", (raw_material_id,))
        _log(conn, raw_material_id, _summary(old) or {"datenlink_id": rm["datenlink_id"]}, None, "admin")
    try:
        pdf_path(raw_material_id).unlink(missing_ok=True)
    except OSError:
        pass


def label_pdf(conn: sqlite3.Connection, raw_material_id: int) -> Path:
    p = pdf_path(raw_material_id)
    if not p.exists():
        raise NotFoundError("Kein gespeichertes Pass-PDF.", code="no_pdf")
    return p


def reader_status() -> dict:
    """Erreichbarkeit und Version von Add-on 3 (für die Seite)."""
    try:
        h = client.health()
    except ConflictError as exc:
        return {"reachable": False, "message": exc.message}
    schema = (h.get("leser") or {}).get(READER)
    ok = h.get("format_version") in FORMAT_VERSIONS and schema in SCHEMAS
    return {"reachable": True, "compatible": ok, "addon_version": h.get("addon_version"), "schema": schema,
            "message": None if ok else "Leser passt nicht zu dieser Version – Add-on „HA-Rezeptbuch Leser“ "
                                       "aktualisieren."}
