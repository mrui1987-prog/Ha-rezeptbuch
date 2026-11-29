# Teil I1 – Inventur mit Inventurwert (Detailkonzept)

Status: **Detailkonzept erstellt am 23.11.2026, 05:00 (Claude, Auftrag Michael 04:54: „Starte mit dem Inventurkonzept“).** Der Grundriss ist **bereits freigegeben** in `docs/strichcode.md` 5, 8, 9 (S7), 10, 14 (K03-57 bis K03-59) und 14d (O-3 bis O-5, Fußleiste) – Freigabe 22.11.2026, 08:09. Dieses Dokument macht daraus die Umsetzungsvorlage und schließt Lücken. **K03-63 bis K03-72 am 23.11.2026, 05:09 entschieden (Michael, Sprachchat; K03-65 ergänzt, K03-66 geändert: Zwischeninventur über Haken am Rohstoff). Detailkonzept freigegeben 23.11.2026, 05:09 (Michael: „Das Konzept gebe ich frei“).**
**Umgesetzt:** Grundriss in **0.10.35** (27.11.2026, Migration 0014, `docs/strichcode.md` 17); die übrigen Punkte dieses Dokuments in **0.10.52** (29.11.2026, Migration 0017, Abschnitt 16).
Betrifft: Modul 03 (Bestand, Rohstoffverwaltung, Scanner), Modul 02 (Migration, nächste freie Nummer), Modul 10 (Startseite, Touch-Grundsätze), Modul 12 (PIN zur Kenntnis), Modul 13 (Sicherung).
Ziel: **Jahresinventur zum 31.12.2026 mit dem System.**

## 1. Was schon entschieden ist (Kurzfassung, nicht neu)

- Inventur anlegen und abschließen **mit PIN**, zählen **ohne PIN** (K03-59); höchstens **eine offene** Inventur.
- Zählliste **nach Lagerort**, **blind** (ohne Preis, ohne Buchbestand); Rohstoff mit zwei Lagerorten steht an beiden.
- Zählen: Lagerort wählen **oder Ort-Code scannen, jederzeit** (O-3); Scan = +1 Gebinde bzw. Liefergebinde (F-1), Ziffernblock in kg/Gebinde, **„3 Sack + 12,5 kg“** (O-5); Taste **„Ort fertig“** setzt Ungezähltes am Ort auf 0, einzeln abwählbar (O-4); **Fußleiste** mit Ort und „noch zu zählen: n“.
- Einträge je Rohstoff werden über alle Orte addiert, einzeln löschbar solange offen; gezählt erst, wenn an **allen** Orten des Rohstoffs gezählt.
- **Zählzeitpunkt zählt:** neuer Bestand = gezählt + Bewegungen seit der Zählung; Backstube arbeitet weiter (S7).
- Ungezählte: vorgewählt „unverändert“, einzeln „auf 0“ (K03-57), Filter „noch nicht gezählt“.
- **Wert** = Menge × Preis der aktiven Bezugsquelle **beim Abschluss**, festgeschrieben (K03-58); Hilfs- und Betriebsstoffe je Verpackungseinheit (H-B), eigene Zwischensumme (M03-26).
- Export .xlsx mit Blatt „ohne Preis“; abgeschlossene Inventuren unveränderlich im Archiv.

## 2. Ablauf im Überblick

```
 Admin (PIN)                 Lager (ohne PIN, Handy/Tablet)          Admin (PIN)
 ───────────                 ─────────────────────────────          ───────────
 Inventur anlegen  ──▶  Zählliste drucken ──▶ zählen je Ort ──▶  Vorschau prüfen ──▶ Abschließen ──▶ Export
 (Stichtag, Umfang)      (optional)          (Scan / Ziffern,      (Differenzen,       (eine Trans-      (.xlsx,
                                              „Ort fertig“)         ungezählt, Wert)    aktion)           Archiv)
                                      └─ jederzeit: Inventur verwerfen (PIN, nichts gebucht) ─┘
```

## 3. Inventur anlegen (PIN)

Unterreiter **Bestand → Inventur**, Taste „Neue Inventur“:

| Feld | Inhalt |
|---|---|
| Bezeichnung | Vorgabe „Inventur <Datum>“, z. B. „Jahresinventur 2026“ |
| Stichtag | Datum (Vorgabe heute); maßgeblich ist das **Ende des Stichtags, 24:00 Ortszeit** (K03-64) |
| Umfang | **alle bestandsgeführten** · **alle aktiven** · **Zwischeninventur** = nur Rohstoffe mit Haken „Zwischeninventur“ (K03-66) |
| Hilfs- und Betriebsstoffe | Haken, Vorgabe an |
| Notiz | frei |

Beim Anlegen wird die **Liste der Positionen** festgehalten (welche Rohstoffe an welchen Orten zu zählen sind). Rohstoffe **ohne Lagerort** stehen unter dem Ort **„ohne Lagerort“** (K03-68). Bei der **Zwischeninventur** steht jeder Rohstoff mit Haken **an allen seinen Lagerorten** in der Liste, sortiert nach Ort; Rohstoffe ohne Haken bleiben unberührt (K03-66).

**Haken „Zwischeninventur“** (neu, K03-66): am Rohstoff auf der Rohstoffseite (Reiter Bestand, PIN), Filter „Zwischeninventur“ in der Rohstoffliste; auch für Hilfs- und Betriebsstoffe. Typisch für die monatliche Zählung teurer oder schnell drehender Rohstoffe. Neu angelegte Rohstoffe während der offenen Inventur kommen nicht automatisch dazu, lassen sich aber beim Zählen über die Suche erfassen (Eintrag „nicht in der Liste“).

## 4. Zählliste

Druckbar als **.xlsx** (K03-65); **zusätzlich als PDF**, sobald mit Modul 11 `fpdf2` im Add-on ist (Michael: „hätte zukünftig sowieso gern beides“): je Lagerort ein Abschnitt mit Überschrift, Zeilen Nr., Name, Gebinde (bzw. Liefergebinde), Lagerort-Beschriftung („Anbruch“), leere Spalten „volle Gebinde“ und „Rest kg“. Ohne Preis und Buchbestand. Seitenumbruch je Ort, Kopfzeile mit Bezeichnung und Stichtag.

## 5. Zählen (ohne PIN)

**Wo:** eigene Seite **`/inventur`** (Handy und Tablet) und der Modus **„Inventur zählen“** auf `/scannen`; beide schreiben dieselben Einträge. Auf der Startseite erscheint die Kachel **„Inventur“** nur, solange eine Inventur offen ist (K03-71).

**Seite `/inventur`:**
- Kopf groß **„Zählen: Mehllager“** mit Taste „Ort wechseln“; Ort-Code scannen geht jederzeit (O-3).
- Liste der Positionen am Ort (Name, Gebinde, Stand „noch offen“ / „gezählt: 3 Sack + 12,5 kg = 87,5 kg“). Antippen → großer Ziffernblock **„volle Gebinde“ + „Rest kg“** (O-5), Taste „Speichern“. Bei Hilfs- und Betriebsstoffen nur „Einheiten“ (K03-72).
- **Erneut zählen** an derselben Position: Rückfrage **„Dazuzählen“ oder „Ersetzen“** (z. B. zweites Regal mit demselben Mehl = dazuzählen; Verzählt = ersetzen). Ersetzen löscht die bisherigen Einträge dieser Position **von allen Geräten** (K03-67).
- Taste **„Mit Kamera zählen“** → Scanner im Modus Inventur am gewählten Ort; jeder Scan +1 Liefergebinde (sonst Gebinde), 0,8-s-Regel, Rückgängig.
- **Unbekannter Code:** wie S1 (zuordnen, Gebinde abfragen), danach zählt der Scan.
- **Bekannter Code, Rohstoff nicht an diesem Ort:** Rückfrage „Weizenmehl gehört nach Kühlhaus. Hier mitzählen?“ → Ja = Eintrag an diesem Ort (Hinweis in der Vorschau, Lagerort am Rohstoff bleibt).
- **„Ort fertig“** (O-4): Liste der hier noch ungezählten Positionen, vorgewählt „0“, abwählbar → Einträge „0“.
- **Fußleiste:** Ort · „noch zu zählen hier: n · gesamt: m“; Tipp öffnet den Filter „noch nicht gezählt“.
- Zähleinträge speichern **Gerät** (wie Rückgängig bei S1, kein Name, M11-2) und den **Zählzeitpunkt** (Abschnitt 7).

## 6. Vorschau und Abschluss (PIN)

**Vorschau** (jederzeit aufrufbar, rechnet live), Tabelle je Rohstoff:

| Spalte | Inhalt |
|---|---|
| Rohstoff, Art | Nr., Name; Hilfs- und Betriebsstoff gekennzeichnet |
| gezählt | Summe aller Orte, mit Aufklappen je Ort/Gerät/Zeit |
| Buchbestand jetzt | `stock_g` |
| neuer Bestand | gezählt + Bewegungen seit der Zählung |
| Differenz | neuer Bestand − Buchbestand, **hervorgehoben** ab ± 10 % oder ± 1 Gebinde (K03-69) |
| Bestand am Stichtag | Rückrechnung nach Abschnitt 7 |
| Preis, Wert | Preis der aktiven Bezugsquelle, Wert = Stichtagsbestand × Preis |
| Hinweise | „an fremdem Ort gezählt“, „zwei Geräte am selben Ort“, „ohne Preis“, „ohne Bestandsführung“ |

Darunter drei Kästen:
1. **Nicht gezählt** – vorgewählt „unverändert“, einzeln „auf 0“ (K03-57).
2. **Ohne Bestandsführung, aber gezählt** (Umfang „alle aktiven“): Haken „Bestand ab jetzt führen“, **vorgehakt** (K03-68).
3. **Archiviert mit Bestand ≠ 0**: vorgewählt „auf 0“ (K03-70).

**Abschließen** → Rückfrage mit Summen („124 Positionen, Differenz gesamt −312,4 kg, Wert 18 432,17 €“) → **eine Transaktion**: je Rohstoff eine Buchung Art `inventory` mit Vermerk „Inventur <Bezeichnung>“, `stocktake_id`; Zeilen `stocktake_line` mit Preis und Wert festgeschrieben; Status `closed`. Vorher wird wie vor Migrationen eine **Sicherungskopie** angelegt (`pre_stocktake_<zeitpunkt>.db`).

**Verwerfen** (PIN, Rückfrage): Status `cancelled`, Einträge bleiben im Archiv lesbar, nichts gebucht.

## 7. Zählzeitpunkt und Stichtag (K03-64)

Zwei Rechnungen, beide aus `stock_movement`:

- **Neuer Bestand (wird gebucht)** = gezählt + Summe aller Bewegungen dieses Rohstoffs **nach dem Zähleintrag bis zum Abschluss** (bereits entschieden, S7).
- **Bestand am Stichtag (für den Wert)** = gezählt + Summe der Bewegungen **zwischen Zähleintrag und Stichtag 24:00** – mit Vorzeichen: wird **vor** dem Stichtag gezählt, kommen die Bewegungen bis 24:00 dazu (Fortschreibung); wird **nach** dem Stichtag gezählt (z. B. am 2. Januar), werden die Bewegungen seit 24:00 herausgerechnet (Rückrechnung).

Beispiel: Stichtag 31.12., gezählt am 02.01. um 06:00: 100 kg; am 02.01. um 05:00 kamen 50 kg, am 01.01. wurde nichts bewegt → Stichtagsbestand 50 kg, neuer Bestand nach Abschluss 100 kg + was nach 06:00 noch verwogen wurde.

**Technik (Hinweis Claude):** Jeder Zähleintrag speichert die **höchste `stock_movement.id` im Moment der Zählung** statt nur des Buchbestands; so werden auch Bewegungen in derselben Sekunde eindeutig vorher/nachher zugeordnet. Mehrere Einträge eines Rohstoffs werden je Eintrag einzeln fortgeschrieben.

*Hinweis:* Ob und wie weit die Zählung vom Stichtag abweichen darf (zeitnahe Inventur), klärt Michael mit dem Steuerberater; das System rechnet in beide Richtungen. Ich bin kein Steuerberater.

## 8. Export (.xlsx) und Archiv

| Blatt | Inhalt |
|---|---|
| Inventur | Kopf (Bezeichnung, Stichtag, Abschluss, Umfang); je Rohstoff Nr., Name, Lagerort(e), Menge am Stichtag kg bzw. VE, Gebinde, Preis je kg/VE, Wert €; **Zwischensummen** Rohstoffe und Hilfs- und Betriebsstoffe, **Gesamtsumme** |
| Differenzen | Buchbestand, gezählt, neuer Bestand, Differenz kg und € |
| Zählungen | jeder Zähleintrag mit Ort, Menge, Gerät, Zeit, Art (Scan/Hand/„Ort fertig“) |
| ohne Preis | Rohstoffe ohne Preis (Wert fehlt), Hinweis in der Summe |

Zahlen als Zahlen, Texte als Text (keine Formeln). Archivliste im Unterreiter Inventur: Bezeichnung, Stichtag, Status, Wert, Export. Abgeschlossene Inventuren sind **unveränderlich**; ein Fehler danach wird über „Bestand setzen“ (PIN) mit Vermerk korrigiert und erscheint **nicht** mehr im Inventurwert (K03-70).

## 9. Hilfs- und Betriebsstoffe (K03-72)

Mit I1 wird die Anzeige überall auf **Verpackungseinheiten** umgestellt (Rohstoffseite, Schnellerfassung, Bestand, Inventur, Export): Zahl ohne „kg“, mit der Einheit vom Eintrag („12 Karton“). Intern bleibt 1 VE = 1000 in `stock_g` (S1-Abweichung, docs/strichcode.md 16).

## 10. Daten – Migration (nächste freie Nummer)

Geplant als „nächste freie“; tatsächlich **0014** (0.10.35, Grundriss) und **0017** (0.10.52, Rest, Abschnitt 16).

- **`raw_material.interim_stocktake`** INTEGER 0/1, Vorgabe 0 (Haken „Zwischeninventur“, K03-66; `ALTER TABLE … ADD COLUMN`, kein Neuaufbau).
- **`stocktake`**: id, name, cutoff_date (Stichtag), scope (`stocked`/`active`/`interim`), include_aids, status (`open`/`closed`/`cancelled`), note, created_at, closed_at, total_value_cents, total_raw_cents, total_aid_cents, missing_price_count. Eindeutiger Teilindex „höchstens eine offene“.
- **`stocktake_position`**: stocktake_id, raw_material_id, location_id (leer erlaubt), zu zählen (beim Anlegen festgehalten).
- **`stocktake_count`**: id, stocktake_id, raw_material_id, location_id, qty (g bzw. 1000 je VE), last_movement_id (7), source (`scan`/`hand`/`location_done`/`extra`), device_id, created_at, deleted_at (Löschen/Ersetzen bleibt nachvollziehbar).
- **`stocktake_line`** (beim Abschluss): stocktake_id, raw_material_id, counted, action (`set`/`unchanged`/`zero`/`start`), book_before, stock_after, stock_at_cutoff, price_cents, value_cents, stock_movement_id.
- `stock_movement.stocktake_id` gibt es seit 0011 – keine Änderung an `stock_movement`.
- Trigger: `stocktake_line` und `stocktake_count` einer geschlossenen/verworfenen Inventur unveränderlich.

## 11. Schnittstellen (REST `/api/v1`)

| Methode | Pfad | PIN | Zweck |
|---|---|---|---|
| GET | `/admin/stocktakes` | ja | Archiv |
| POST | `/admin/stocktakes` | ja | anlegen |
| GET | `/admin/stocktakes/{id}/preview` | ja | Vorschau (6) |
| POST | `/admin/stocktakes/{id}/close {choices, confirm}` | ja | abschließen |
| POST | `/admin/stocktakes/{id}/cancel {confirm}` | ja | verwerfen |
| GET | `/admin/stocktakes/{id}.xlsx`, `…/countlist.xlsx` | ja | Export, Zählliste |
| GET | `/stocktakes/open` | nein | offene Inventur, Orte, Fortschritt |
| GET | `/stocktakes/open/locations/{id}` | nein | Positionen am Ort mit Zählstand |
| POST | `/stocktakes/open/counts {raw_material_id, location_id, packs, rest_g, mode: add\|replace, device}` | nein | zählen |
| POST | `/stocktakes/open/locations/{id}/done {zero_ids, device}` | nein | „Ort fertig“ |
| DELETE | `/stocktakes/open/counts/{id}` | nein | Eintrag löschen |

Scanner (`/scannen`, Modus Inventur) nutzt dieselben Zähl-Endpunkte. Für Modul 12: Zählen bewusst ohne PIN (K03-59). Tatsächliche Pfade siehe Abschnitt 16.

## 12. Tests und Praxisprüfung

**Automatisch:** nur eine offene; Positionen je Umfang (bestandsgeführt, aktiv, Zwischeninventur mit Haken an allen Orten, ohne Lagerort, Hilfsstoffe an/aus); Zählen addieren/ersetzen über zwei Geräte; „Ort fertig“; fremder Ort; Fortschreibung und Rückrechnung zum Stichtag mit Bewegungen vor/nach der Zählung und in derselben Sekunde; neuer Bestand mit Verwiegen zwischendurch; ungezählt unverändert/0; Bestandsführung starten; archiviert auf 0; Wert mit festem Preis, ohne Preis, Zwischensummen; Abschluss in einer Transaktion mit Sicherung, Rückrollen bei Fehler; Unveränderlichkeit; Verwerfen; Export- und Zähllisten-Blätter; PIN-Schutz.

**Praxisprüfung (Michael):** Zwischeninventur mit ca. 10 Rohstoffen mit Haken (davon einer an zwei Orten); Zählliste drucken; zählen mit Handy (Ziffernblock, „3 Sack + 12,5 kg“) und Tablet (Kamera), ein Mehl an zwei Orten, „Ort fertig“; zwischendurch an der Waage verwiegen; Vorschau prüfen (Differenz, Stichtag); abschließen; Export öffnen; zweite Inventur anlegen und verwerfen.

## 13. Konzeptfragen (entschieden 23.11.2026, 05:09, Michael im Sprachchat)

Alle wie vorgeschlagen („ja“, „okay“, „perfekt“, „das finde ich gut“), **K03-65 ergänzt** und **K03-66 geändert**. Zu K03-64 geklärt am Beispiel (gezählt 02.01. 100 kg, am 01.01. 50 kg geliefert → Stichtag 50 kg, Bestand danach 100 kg). Zu K03-66 geklärt: Die Inventur setzt den tatsächlichen Bestand.

| Nr. | Frage | Entscheidung |
|---|---|---|
| K03-63 | **Reihenfolge** (K03-61 geändert 08:49: W1 → C2-I + Nährwerte → I1). Die Jahresinventur am 31.12. wird damit knapp. | **I1 vor C2-I** (Michael: „Auf jeden Fall vor dem Passimport“): W1 (fertig) → **I1** → C2-I + Nährwerte → W2. **Ändert K03-61** (Fassung 22.11., 08:49). |
| K03-64 | Stichtag ↔ Zählzeitpunkt | Wert immer **zum Stichtag 24:00** (Fortschreibung/Rückrechnung, Abschnitt 7); gebucht wird der Bestand jetzt. Spalte „Bestand am Stichtag“ im Export. |
| K03-65 | Zählliste als PDF oder .xlsx? | **.xlsx** jetzt; **PDF zusätzlich**, sobald mit Modul 11 `fpdf2` ins Add-on kommt (ergänzt, Michael). |
| K03-66 | Teilinventur | **GEÄNDERT (Michael):** keine Auswahl nach Lagerort, sondern **Haken „Zwischeninventur“ am Rohstoff**; die Zwischeninventur zählt nur diese Rohstoffe, an allen ihren Orten, Liste nach Lagerort sortiert. Die Auswahl „nur Lagerorte“ entfällt. |
| K03-67 | Mehrere Geräte, nochmal zählen | Einträge addieren sich; bei erneutem Zählen derselben Position Rückfrage **„Dazuzählen / Ersetzen“**; Hinweis in der Vorschau, wenn zwei Geräte am selben Ort dieselbe Position gezählt haben. |
| K03-68 | Rohstoffe ohne Lagerort / ohne Bestandsführung | Ort „ohne Lagerort“; gezählte ohne Bestandsführung bekommen beim Abschluss „Bestand ab jetzt führen“, **vorgehakt**; ungezählte bleiben ohne. |
| K03-69 | Große Differenz | Hervorhebung ab ± 10 % **oder** ± 1 Gebinde; nur Anzeige, keine Sperre. |
| K03-70 | Archivierte mit Bestand, Korrektur nach Abschluss | Archivierte mit Bestand ≠ 0 vorgewählt „auf 0“; nach dem Abschluss keine Änderung, Korrektur nur über „Bestand setzen“ mit Vermerk (nicht mehr im Inventurwert). |
| K03-71 | Wo wird gezählt? | Eigene Seite **`/inventur`** ohne PIN (Liste je Ort mit Ziffernblock) **und** Modus am Scanner; Kachel „Inventur“ auf der Startseite nur bei offener Inventur. |
| K03-72 | Anzeige Hilfs- und Betriebsstoffe | Mit I1 überall in Verpackungseinheiten statt „kg“ (Abschnitt 9). |

## 14. Auswirkungen

| Modul | Auswirkung |
|---|---|
| 02 | Migration (nächste freie), Tabellen Abschnitt 10 |
| 03 | Unterreiter Inventur, Seite `/inventur`, Modus Inventur am Scanner, Anzeige Hilfsstoffe, Haken „Zwischeninventur“ am Rohstoff mit Filter |
| 09 | keine; Verwiegen läuft während der Inventur weiter |
| 10 | Kachel „Inventur“ auf der Startseite (nur bei offener Inventur); Touch-Grundsätze aus docs/wareneingang.md 8 |
| 11 | keine; Inventurbuchungen erscheinen in der Bilanz nur im Vergleich (`stock_movement`) |
| 12 | Zählen ohne PIN, Anlegen/Abschließen/Verwerfen/Export mit PIN |
| 13 | Sicherungskopie vor dem Abschluss (wie vor Migrationen) |

## 15. Änderungen

| Datum | Änderung |
|---|---|
| 23.11.2026, 05:00 | Detailkonzept I1 erstellt (Claude) auf Grundlage von docs/strichcode.md (freigegeben 22.11., 08:09). K03-63 bis K03-72 offen. |
| 23.11.2026, 05:09 | K03-63 bis K03-72 entschieden (Michael, Sprachchat): I1 vor C2-I (ändert K03-61), Zählliste .xlsx + später PDF, **Zwischeninventur über Haken am Rohstoff statt Lagerort-Auswahl**; Abschnitte 3, 4, 10, 12, 13, 14 angepasst. **Freigegeben (Michael).** |
| 27.11.2026 | Grundriss umgesetzt als 0.10.35 (Migration 0014), Einzelheiten `docs/strichcode.md` 17. |
| 29.11.2026, 21:35 | Auftrag Michael: „Alle fehlenden Teile nacheinander in der Reihenfolge, die am besten zueinander passt“; „Nach dem Testlauf in Main und in HA“. Umsetzung 0.10.52, Abschnitt 16. |

## 16. Umsetzung des Rests (0.10.52, 29.11.2026, Migration 0017)

Reihenfolge: Datenmodell (Migration, Haken) → Stichtagswert und Export → Sicherung, Zählliste, Archivierte → Zählseite.

**Umgesetzt:**
- **K03-64 Stichtag:** Vorschau, Ergebnis und Export führen „am Stichtag“; der Wert rechnet damit (Abschnitt 7). Zähleinträge speichern `last_movement_id`. Ungezählte „unverändert“ werden mit dem Buchbestand am Stichtag bewertet (heute − Bewegungen seit 24:00). Gespeichert in `stocktake_line.stock_at_cutoff`; ältere Inventuren übernehmen ihre bisherige Wertmenge.
- **K03-65 Zählliste .xlsx:** `GET /api/v1/admin/stocktakes/{id}/countlist.xlsx`, je Ort ein Abschnitt mit Seitenumbruch, Kopf-/Fußzeile; Taste „Zählliste Excel“. PDF folgt mit `fpdf2` (Modul 11); bis dahin weiter „Zählliste drucken“ aus der Seite.
- **K03-66 Zwischeninventur:** Haken am Rohstoff (Formular, Filter „Zwischeninventur“, Sammelaktion „Zwischeninventur an/aus“, Feld `interim_stocktake` in der Schnittstelle), Umfang `interim`; Anlegen ohne einen einzigen Haken wird abgelehnt.
- **K03-67 Dazuzählen/Ersetzen:** Zählen von Hand an einer schon gezählten Position → 409 `already_counted` mit bisheriger Menge, Oberfläche fragt; `mode: add|replace`. Scans zählen ohne Rückfrage dazu. Vorschau-Hinweis „zwei Geräte am selben Ort“.
- **K03-68:** Gezählte ohne Bestandsführung: Aktion `start` (Haken „Bestand ab jetzt führen“, vorgehakt) oder `counted_only` (abgewählt, `no_start_ids`: kein Bestand, Wert trotzdem aus der Zählung).
- **K03-69:** `big_diff` ab ±10 % des Buchbestands oder ±1 Gebinde (bei Hilfsstoffen/Handelsware 1 Einheit), orange in Vorschau und Blatt „Differenzen“.
- **K03-70:** Archivierte mit Bestand ≠ 0 erscheinen in der Vorschau (nicht in der Zählliste), vorgewählt „auf 0“, „unverändert“ über `keep_ids`. Sperr-Trigger für Zähleinträge und Ergebniszeilen nach Abschluss/Verwerfen.
- **K03-71:** Seite `/inventur` (Abschnitt 5) mit Ziffernblock „volle Gebinde + Rest kg“, Suche, Ort-Code per Handscanner (Enter), „Mit Kamera zählen“ öffnet `/scannen?modus=inventur&ort=<id>`; der zuletzt gewählte Ort bleibt je Gerät gemerkt. Kachel „Inventur“ auf der Startseite nur bei offener Inventur.
- **Sicherung:** vor jedem Abschluss `backups/pre_stocktake_<zeit>.db` (die letzten 5 bleiben); Antwort nennt `backup_file`.
- **Export:** Blätter „Inventur“ (mit Lagerort(en), Umfang, „Menge am Stichtag“), „Differenzen“, „Zählungen“, „ohne Preis“.

**Hinweise Claude – im Rahmen des Konzepts, bei Einwand ändern:**
- **Keine eingefrorene Positionsliste** (`stocktake_position` entfällt): Der Umfang wird wie seit 0.10.35 beim Zählen/Abschluss gelesen; ein während der Inventur gesetzter Haken nimmt den Artikel also noch mit. Auf Wunsch nachrüstbar.
- **Bezug für Stichtag und „seit Zählung“** bleibt der **letzte** Zähleintrag des Rohstoffs (wie 0.10.35), nicht jeder Eintrag einzeln – Bewegungen lassen sich keinem Lagerort zuordnen. Wer einen Rohstoff an zwei Orten zählt, sollte das zügig hintereinander tun.
- **Zähleinträge aus 0.10.35–0.10.51** (ohne `last_movement_id`) rechnen über die Zeit; Bewegungen in derselben Sekunde gelten dort als „vorher“.
- **Ersetzen löscht** die alten Einträge (kein `deleted_at`); das Blatt „Zählungen“ zeigt nur, was beim Abschluss gilt.
- **Hilfs- und Betriebsstoffe** bleiben immer im Umfang (kein Haken „Hilfs- und Betriebsstoffe“ beim Anlegen) und **Buchungsvermerk** bleibt „Inventur TT.MM.JJJJ“ – beides wie 0.10.35.
- **Schnittstellenpfade** wie 0.10.35 (`GET /admin/stocktakes/{id}` statt `/preview`, `POST /stocktakes/open/location-done` statt `…/locations/{id}/done`); die Zählseite nutzt `GET /stocktakes/open` statt eines eigenen Ort-Endpunkts.
- **Testdaten-Stichtag:** Tests mit Fortschreibung nutzen den Stichtag 31.12.2099, damit sie nicht mit dem Kalender umfallen. Ein Handelsware-Test (`test_goods.py`) zählte nach einem vergangenen Stichtag und rechnet jetzt ebenfalls mit 2099.

**Praxisprüfung (Michael), zusätzlich zu Abschnitt 12:**
(a) Rohstoffliste: Haken „Zwischeninventur“ an 3 Artikeln per Sammelaktion setzen, Filter prüfen.
(b) Inventur „Zwischeninventur“ anlegen → Kachel „Inventur“ auf der Startseite erscheint.
(c) Seite `/inventur` am Handy: Ort wählen, „3 Sack + 12,5 kg“ eintragen, dieselbe Position noch einmal → „Dazuzählen“, dann „Ersetzen“.
(d) Artikel von einem anderen Ort über die Suche „hier mitzählen“ → Hinweis „an fremdem Ort gezählt“ in der Vorschau.
(e) „Mit Kamera zählen“ springt am gleichen Ort in den Scanner.
(f) Vorschau: Spalte „am Stichtag“, orange Differenz, Wahl je Zeile (ungezählt / archiviert / Bestand ab jetzt führen).
(g) „Zählliste Excel“ öffnen und drucken.
(h) Abschließen → Excel mit 4 Blättern, im Add-on-Ordner `backups/pre_stocktake_…db`.
