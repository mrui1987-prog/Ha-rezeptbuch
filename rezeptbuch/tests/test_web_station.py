"""Stationsoberfläche (Modul 10 Teil C1): Seiten, gemeinsame Dateien, Wetter-Endpunkt, sichere Ausgabe."""

import re
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from app.display.router import get_weather_cache  # noqa: E402,F401
from app.main import app  # noqa: E402

client = TestClient(app)
STATIC = Path(__file__).resolve().parents[1] / "app" / "web" / "static"


def test_start_page_offers_station_choice():
    res = client.get("/")
    assert res.status_code == 200
    assert "rezeptbuch_station" in res.text and 'href="ui/common.css"' in res.text


@pytest.mark.parametrize("station", [1, 2])
def test_station_pages(station):
    res = client.get(f"/station/{station}")
    assert res.status_code == 200
    assert res.headers["cache-control"] == "no-store"
    # relative Pfade (HA-Ingress, K10-2)
    assert 'href="../ui/common.css"' in res.text and 'src="../ui/common.js"' in res.text


@pytest.mark.parametrize("path", ["/station/0", "/station/3"])
def test_unknown_station(path):
    assert client.get(path).status_code == 404


def test_ui_files():
    css = client.get("/ui/common.css")
    js = client.get("/ui/common.js")
    assert css.status_code == 200 and css.headers["content-type"].startswith("text/css")
    assert js.status_code == 200 and js.headers["content-type"].startswith("text/javascript")
    assert client.get("/ui/../main.py").status_code == 404
    assert client.get("/ui/fremd.js").status_code == 404


def test_weather_endpoint_without_home_assistant(monkeypatch):
    class Fake:
        def get(self):
            return {"available": False}

    monkeypatch.setattr(app.state, "weather", Fake(), raising=False)
    res = client.get("/api/v1/display/weather")
    assert res.status_code == 200 and res.json() == {"available": False}


@pytest.mark.parametrize("name", ["station.html", "start.html", "ui/common.js"])
def test_no_browser_dialogs_and_no_html_injection(name):
    text = (STATIC / name).read_text(encoding="utf-8")
    assert not re.search(r"\b(alert|confirm|prompt)\s*\(", text), "keine Browser-Dialoge (iOS-App)"
    assert "innerHTML" not in text and "insertAdjacentHTML" not in text and "eval(" not in text


def test_corner_keeps_clock_below():
    # M10-15 (geändert 15:31): oben Datum und Wetter (Bild-im-Bild darf überdecken), Uhrzeit darunter frei
    text = (STATIC / "station.html").read_text(encoding="utf-8")
    corner = text[text.index('<div id="corner">'):text.index("</div>\n<header")]
    assert corner.index('id="date"') < corner.index('id="weather"') < corner.index('id="clock"')


def test_layout_0_10_6():
    # Zutat oben groß, Infotafel rechts, ausblendbare untere Leiste, Kompaktansicht (Michael 17:27–18:01)
    text = (STATIC / "station.html").read_text(encoding="utf-8")
    for needle in ('id="n-title"', 'id="head"', 'id="s-more"', 'id="b-compact"', 'id="compact"', "bar-hidden"):
        assert needle in text, needle


def test_compact_buttons_0_10_10():
    # Kompaktansicht: Tara, Behälter, Behälter wechseln, Zutat überspringen oben (Michael 21:43)
    text = (STATIC / "station.html").read_text(encoding="utf-8")
    for needle in ('id="c-tara"', 'id="c-cont"', 'id="c-change"', 'id="c-skip"', 'id="c-ack"', 'id="c-exit"', "function skipCurrent"):
        assert needle in text, needle


def test_scan_page():
    """Scan-Seite (Strichcode S1): ohne PIN erreichbar, nicht zwischengespeichert, Kachel auf der Startseite;
    die Prüfseite /kameratest ist entfallen."""
    res = client.get("/scannen")
    assert res.status_code == 200
    assert res.headers["cache-control"] == "no-store"
    assert 'id="modes"' in res.text and 'capture="environment"' in res.text
    assert 'href="scannen"' in client.get("/").text
    assert 'href="kameratest"' not in client.get("/").text


def test_preselect_c2a_0_10_56():
    """Vorwahl C2-a: Skript eingebunden, Taste aktiv, Handquittung und Betriebsart in der Oberfläche."""
    text = (STATIC / "station.html").read_text(encoding="utf-8")
    assert '<button type="button" id="b-select">Vorwahl</button>' in text
    assert 'src="../ui/preselect.js"' in text and "RBPre.create" in text
    for needle in ('"station-modes"', "/quit", "Quittieren (Handquittung)", 'S.view === "preselect"'):
        assert needle in text, needle
    js = (STATIC / "ui" / "preselect.js").read_text(encoding="utf-8")
    for needle in ('"calculation"', '"calculation/stock"', '"orders"', "In Produktionsliste", "Jetzt starten",
                   "Zugang buchen", "Fest an dieser Waage", "Zusammenfassung"):
        assert needle in js, needle
    assert "innerHTML" not in js and "alert(" not in js and "confirm(" not in js
    scales = (STATIC / "scales.html").read_text(encoding="utf-8")
    assert "station-modes" in scales and "Handquittung" in scales


def test_every_ui_file_is_served_0_10_57():
    # 0.10.56: preselect.js lag im Ordner ui/, war aber nicht freigegeben → 404, Station unbedienbar.
    for f in sorted((STATIC / "ui").iterdir()):
        res = client.get(f"/ui/{f.name}")
        assert res.status_code == 200, f"/ui/{f.name} wird nicht ausgeliefert"
    # und jede Datei, die eine Seite per ui/… einbindet, gibt es wirklich
    for page in STATIC.glob("*.html"):
        for ref in re.findall(r'(?:src|href)="(?:\.\./)?ui/([^"]+)"', page.read_text(encoding="utf-8")):
            assert client.get(f"/ui/{ref}").status_code == 200, f"{page.name}: /ui/{ref}"


def test_production_list_ui_0_10_59():
    """C2-b: Produktionsliste ist eingebunden, ausgeliefert und die Taste „Start“ öffnet ohne Auswahl die Liste."""
    html = (STATIC / "station.html").read_text(encoding="utf-8")
    assert 'src="../ui/prodlist.js"' in html
    assert 'id="b-orders" disabled' not in html
    assert "RBList.create" in html and "startTarget()" in html
    js = (STATIC / "ui" / "prodlist.js").read_text(encoding="utf-8")
    assert "innerHTML" not in js and "alert(" not in js and "confirm(" not in js
    assert "orders/open-before" in js and "orders/order" in js and "/overrides" in js
    pre = (STATIC / "ui" / "preselect.js").read_text(encoding="utf-8")
    assert "frequent-recipes" in pre and "setLast" in pre
def test_design_foundation_0_10_57():
    # Oberfläche Stufe 1: Bausteine mit Vorsilbe rb-, Startseite nach Bereichen (docs/oberflaeche-konzept.md)
    css = (STATIC / "ui" / "common.css").read_text(encoding="utf-8")
    for cls in (".rb-page", ".rb-topbar", ".rb-tiles", ".rb-tile", ".rb-badge", "--tap", "--brand"):
        assert cls in css
    start = client.get("/").text
    assert start.index("Produktion") < start.index("Lager") < start.index("Verwaltung")
    assert 'href="planer"' in start and 'href="admin/login"' in start
    assert start.count('data-station="') == 2


def test_admin_pages_load_shared_style_stufe2():
    """Oberfläche Stufe 2: jede Admin-Seite lädt ui/admin.css nach ihrem eigenen Stil (Pfad relativ zur Ingress-Wurzel)."""
    css = (STATIC / "ui" / "admin.css").read_text(encoding="utf-8")
    assert "--a-accent" in css and "@media (max-width: 700px)" in css
    for name in ("admin", "recipes", "calc", "planner", "production", "scales"):
        html = (STATIC / f"{name}.html").read_text(encoding="utf-8")
        assert '"ui/admin.css"' in html, name
        assert html.index("ui/admin.css") > html.index("</style>"), name      # nach dem eigenen Stil


def test_admin_cards_script_stufe2_teil2():
    """Stufe 2 Teil 2: jede Admin-Seite lädt ui/admin.js; Karten-Ansicht am Handy nur per CSS, keine Logik."""
    js = (STATIC / "ui" / "admin.js").read_text(encoding="utf-8")
    assert "rb-cards" in js and "innerHTML" not in js and "data-label" in js
    assert "table.rb-cards" in (STATIC / "ui" / "admin.css").read_text(encoding="utf-8")
    for name in ("admin", "recipes", "calc", "planner", "production", "scales"):
        assert '"ui/admin.js"' in (STATIC / f"{name}.html").read_text(encoding="utf-8"), name


def test_station_extra_views_stufe3():
    """Stufe 3: drei Ansichten zum Ausprobieren (Fokus hell/dunkel, Kompakt plus), Normal und Kompakt bleiben."""
    html = (STATIC / "station.html").read_text(encoding="utf-8")
    assert 'src="../ui/stationviews.js"' in html and "RBViews.create" in html and "renderViews()" in html
    assert 'id="compact"' in html and 'id="c-exit"' in html                          # Kompaktansicht unverändert da
    js = (STATIC / "ui" / "stationviews.js").read_text(encoding="utf-8")
    assert "innerHTML" not in js and "alert(" not in js and "confirm(" not in js
    for mode in ("focus-light", "focus-dark", "plus", "compact", "normal"):
        assert f'"{mode}"' in js


def test_planner_bar_not_fixed_0_10_66():
    """Planer: Leiste unten ist letztes Element einer bildschirmhohen Seite mit eigenem Scrollbereich (HA-App, 01.12.2026)."""
    html = (STATIC / "plan.html").read_text(encoding="utf-8")
    assert 'id="page-scroll"' in html and "overflow-y: auto" in html
    assert "position: fixed; left: 0; right: 0; bottom: 0" not in html
    assert html.index('id="page-scroll"') < html.index('id="bar-input"')


def test_compact_exit_cycles_views_0_10_66():
    """Kompaktansicht: Taste c-exit schaltet zur nächsten Ansicht statt immer auf Normal (01.12.2026)."""
    html = (STATIC / "station.html").read_text(encoding="utf-8")
    i = html.index('$("c-exit").addEventListener')
    assert "views.next()" in html[i:i + 200]


def test_preselect_filter_and_name_search_0_10_67():
    """Vorwahl: Gruppen als Filter zum Ausklappen, Kacheln und Suche nach Name (Michael 01.12.2026, 21:45)."""
    js = (STATIC / "ui" / "preselect.js").read_text(encoding="utf-8")
    assert "filterOpen" in js and '"Filter: "' in js and "Rezept suchen" in js
    assert "Nummer eingeben" not in js and "byName" not in js
    assert 'el("span", r.number' not in js and "rec.number + " not in js
    # Sortierung nach Name abgelöst durch M10-24 (0.10.83): Favoriten → Starts → Nummer
    assert 'localeCompare' not in js


def test_station_overview_without_numbers_0_10_68():
    """Station: keine Rezept-/Artikelnummern, Übersicht mit Artikeltabelle und Statusspalte (Michael 01.12.2026, 22:10)."""
    html = (STATIC / "station.html").read_text(encoding="utf-8")
    assert "recipe.number" not in html and "register_no + " not in html
    assert "art-table" in html and '"Ganze"' in html and "ov-st" in html and "erledigt" in html
    pl = (STATIC / "ui" / "prodlist.js").read_text(encoding="utf-8")
    assert "recipe.number" not in pl


def test_planner_article_contents_tab_0_10_70():
    """Planer: Reiter „Artikelinhalte“ mit Schreibweg über content-links (Michael 02.12.2026, 11:54 / 12:26)."""
    html = (STATIC / "planner.html").read_text(encoding="utf-8")
    assert 'id="tab-content"' in html and "Artikelinhalte" in html
    assert "admin/articles/content-links/" in html and "articles/content-links" in html
    assert 'id="c-kind"' in html and "Rohstoffe" in html


def test_planner_article_search_without_datalist_0_10_72():
    """Artikelinhalte: eigene kurze Trefferliste statt <datalist> (Michael 02.12.2026, 14:19)."""
    html = (STATIC / "planner.html").read_text(encoding="utf-8")
    assert "dl-articles" not in html and "<!-- eigene Trefferliste" in html
    assert 'id="ce-sugg"' in html and "slice(0, 6)" in html


def test_preselect_sorting_and_step_hint_0_10_83():
    """M10-24: kein Reiter „Häufig“, Start auf „Alle“, eine Reihenfolge. M10-25: Rezeptschritt über der Zutat, 3-s-Hinweis."""
    pre = (STATIC / "ui" / "preselect.js").read_text(encoding="utf-8")
    assert '"Häufig"' not in pre and '"freq"' not in pre
    assert 'group: "all"' in pre and "frequent-recipes?limit=0" in pre
    assert "Number(a.number)" in pre
    html = (STATIC / "station.html").read_text(encoding="utf-8")
    assert 'id="n-step"' in html and 'id="step-flash"' in html
    assert "setTimeout(hideStepFlash, 3000)" in html and "announceStep()" in html
    assert 'el("tr", null, "ov-step")' in html and "cur.step_name" in html
    views = (STATIC / "ui" / "stationviews.js").read_text(encoding="utf-8")
    assert views.count("cur.step_name") >= 2
    for js in (pre, html, views):
        assert "alert(" not in js and "confirm(" not in js


def test_dough_temp_in_batch_overview_0_10_84():
    """M10-26: keine Abfrage nach der letzten Zutat mehr; Teigtemperatur in der Chargenübersicht eintragbar."""
    st = (STATIC / "station.html").read_text(encoding="utf-8")
    w = (STATIC / "ui" / "water.js").read_text(encoding="utf-8")
    assert "askTemp" not in st and "askTemp" not in w
    assert "water.tempList(" in st and "tempBlock(main)" in st
    assert "Temperatur fehlt" in w and "dough-temperatures?station=" in w and "Teigtemperatur nach dem Kneten" in w
    assert '"Überspringen"' not in w


def test_batches_day_navigation_0_10_85():
    """Chargen: Tage durchblättern wie im Planer (Michael 19.12.2026, 11:07); Vorgabe heute, keine Zukunft."""
    st = (STATIC / "station.html").read_text(encoding="utf-8")
    assert "function dayBar(" in st and "function batchTable(" in st
    assert 'RB.api("orders?date=" + day + "&weighed=1")' in st
    assert "next.disabled = day >= today()" in st and "S.bday = null; render();" in st
    assert '"Chargen an Waage " + ST' in st and "(S.bday || \"\")" in st
