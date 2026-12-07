# Änderungen – HA-Rezeptbuch Leser

## 0.2.1 – Anpassung an die aktuellen App-Regeln von Home Assistant

- Dockerfile mit festem `FROM ghcr.io/home-assistant/base-python:3.12-alpine3.22` (Mehrarchitektur-Abbild); `build.yaml` entfällt, `BUILD_FROM` wird nicht mehr gebraucht. Grund: Seit Supervisor 2026.04 wird `BUILD_FROM` nicht mehr automatisch übergeben.
- Neu: `icon.png` und `logo.png` für die Anzeige im App-Store.
- GitHub-Probebau ohne `build.yaml`. Am Lesen und an der Schnittstelle ändert sich nichts.

## 0.2.0 – Vorschaubild der Zuordnung (Wunsch Michael 27.11.2026)

- BÄKO-Belegleser: jede Position hat `bereich` (`seite`, `oben`, `unten` in Punkten, alle Zeilen der Position), der Beleg `seitenmasse` (Breite/Höhe je Seite). Neue Felder, Schema 1 bleibt.
- Neu: `POST /v1/seitenbild?seite=N` (Körper: PDF) → Seite als PNG in Graustufen (130 dpi, meist 20–40 KB), eigener Prozess wie das Lesen; fehlende Seite → 404. Speichert nichts.

## 0.1.1 – BÄKO-Belegleser: Packungs-Preiseinheit (z. B. KT)

- Fehler behoben: Positionen mit Preiseinheit wie `KT` statt EIN/HDT/TSD (Beispiel AB AT1003549, Pos. „Pru Pasteten m Deckel“: 120 ST, 27,95 je KT, Klammer „(2 KT)“) wurden verworfen, Beleg war „unlesbar“
- Preiseinheit jetzt jede 1–4-Buchstaben-Einheit; bei Packungseinheit wird Menge × Preis über die Klammerzeile „(2 KT)“ geprüft (2 × 27,95 = 55,90); fehlt die Klammer, steht ein Hinweis in `plausibilitaet`
- AT1003549.pdf: 33 Positionen, Netto 1.423,54 €, 7 %-Summe 1.174,18 €, keine Warnungen

## 0.1.0 – Modul 04 Teil C2-L (Add-on 3, M04-23) – freigegeben 21.11.2026 (M04-27)

- Neues Add-on: PDF rein, JSON raus (Vertrag Fassung 1), schreibt nichts
- **Kennzeichnungspass-Leser** aus `tools/kennzeichnungspass/` übernommen, Leser-Code unverändert (freigegeben 18.11.2026); `tools/kennzeichnungspass/` ruft ihn nur noch auf
- HTTP-Server (Standardbibliothek) auf Port 8100, nur internes Netz; `GET /v1/gesundheit`, `POST /v1/lesen/kennzeichnungspass`
- Jede Datei in eigenem Prozess mit Zeitlimit 30 s; Grenzen 10 MB / 20 Seiten
- Selbsttest beim Bau des Images (pdfplumber auf Alpine)
- **BÄKO-Belegleser** (`POST /v1/lesen/baeko-beleg`, Schema 1): Auftragsbestätigung, Rechnung (2026 und 2024 mit Skonto je Position, Strecke), Gutschrift; prüft Netto-Summe, MwSt.-Sätze, Überträge und Warengruppen auf den Cent – sonst `unlesbar`; trennt im PDF übereinander gedruckte Bezeichnungen; Name/Anschrift des Kunden werden nicht übernommen
- Geprüft an 6 echten Belegen (165 Positionen, alle Summen stimmen)
