"""B-0.10.41-1 (Michael 29.11.2026, 09:39; Umsetzung 13:37): Herausnehmen kleiner Mengen ist keine Taste.

Nachgestellt aus den Rohdaten der Waage 1 (HA ``sensor.waage_test_rohdaten``, Teig 20261129-002, Hefe 9 g und
Salz 6 g). Der Runner liest die Waage alle 0,2 s; die Wiedergabe tastet die Rohdaten genauso ab.
"""

from app.production.weigh import Sample, StationWeigh

SPAN = 5

# (Sekunde, Status, Gramm, ruhig) – Netto-Anzeige („N“), Zeit relativ zu 09:37:00 bzw. 09:38:00
HEFE = [
    (2.8, "ok", 0, True), (3.8, "ok", 1, False), (4.0, "ok", 2, True), (4.1, "ok", 0, True),
    (6.6, "ok", 18, False), (6.7, "ok", 19, False), (6.77, "ok", 20, False), (6.85, "ok", 21, False),
    (6.92, "ok", 22, False), (6.99, "ok", 30, False), (7.06, "ok", 31, False), (7.26, "ok", 32, False),
    (7.41, "ok", 33, False), (7.75, "ok", 34, True), (8.54, "ok", -2, False), (8.6, "ok", -1, False),
    (8.73, "ok", 0, False), (8.8, "ok", 1, False), (8.95, "ok", 2, False), (9.16, "ok", 3, False),
    (9.22, "ok", 3, True), (10.1, "ok", 12, False), (10.3, "ok", 12, True), (10.45, "ok", 27, False),
    (10.53, "ok", 45, False), (10.59, "ok", 44, False), (10.66, "ok", 35, False), (10.8, "ok", 34, False),
    (10.87, "ok", 33, False), (11.0, "ok", 33, True), (11.6, "ok", 7, False), (11.68, "ok", 8, False),
    (11.75, "ok", 9, False), (11.89, "ok", 9, True), (12.3, "ok", 10, True), (12.38, "ok", 9, True),
    (19.04, "invalid", None, False), (19.34, "ok", 146, False), (19.4, "ok", 409, False),
    (19.48, "ok", 405, False), (19.55, "ok", 182, False), (19.62, "ok", 32, False), (19.69, "ok", 9, False),
    (19.9, "ok", 9, True), (23.26, "invalid", None, False), (23.33, "ok", -1, False), (23.4, "ok", 9, False),
    (23.6, "ok", 9, True), (27.45, "ok", 344, False), (27.53, "ok", 180, False), (27.6, "ok", 17, False),
    (27.65, "invalid", None, False), (28.86, "ok", -20, False), (28.93, "ok", 9, False), (29.15, "ok", 9, True),
    (30.87, "ok", -8, False), (31.0, "ok", -9, True), (31.07, "ok", -8, True), (33.26, "ok", 11, False),
    (33.4, "ok", 11, True), (34.66, "ok", 10, True), (34.8, "ok", 5, False), (35.14, "ok", 4, False),
    (35.2, "ok", 4, True), (35.28, "ok", 5, True), (35.63, "ok", 4, True), (37.9, "ok", 4, True),
]

SALZ = [
    (2.9, "ok", 0, True), (5.16, "ok", 2, False), (5.55, "ok", 3, False), (5.82, "ok", 4, False),
    (6.04, "ok", 5, False), (6.23, "ok", 6, False), (6.3, "ok", 7, False), (6.44, "ok", 8, False),
    (6.59, "ok", 9, False), (6.79, "ok", 9, True), (9.46, "ok", 8, False), (9.59, "ok", 7, False),
    (9.84, "ok", 6, False), (10.04, "ok", 5, False), (10.18, "ok", 4, False), (10.32, "ok", 3, False),
    (10.6, "ok", 2, True), (11.87, "ok", 25, False), (11.94, "ok", 24, False), (12.01, "ok", 23, False),
    (12.15, "ok", 23, True), (13.1, "ok", 0, False), (13.15, "ok", 1, False), (13.29, "ok", 2, False),
    (13.43, "ok", 18, False), (13.5, "ok", 26, False), (13.57, "ok", 23, False), (13.64, "ok", 22, False),
    (13.78, "ok", 21, False), (13.92, "ok", 20, False), (14.19, "ok", 19, True), (14.97, "ok", 19, False),
    (15.19, "ok", 18, True), (15.26, "ok", 19, True), (15.76, "ok", 19, False), (15.9, "ok", 19, True),
    (16.04, "ok", 20, True), (16.34, "ok", 8, False), (16.41, "ok", 4, False), (16.49, "ok", 3, False),
    (16.55, "ok", 2, False), (16.83, "ok", 1, True), (16.9, "ok", 0, True), (17.85, "ok", -1, True),
    (18.19, "ok", -1, False), (18.39, "ok", -1, True), (18.46, "ok", 0, True), (20.9, "ok", 0, True),
]


def replay(raw, tick=0.2):
    """Wie der Runner: alle 0,2 s den zuletzt gemeldeten Wert beobachten. Gibt die Ereignisse zurück."""
    sw = StationWeigh(reference_g=0, scale_tare_g=3200)
    events, t, i, cur = [], raw[0][0], 0, None
    while t <= raw[-1][0] + 0.01:
        while i < len(raw) and raw[i][0] <= t + 1e-9:
            _, status, grams, stable = raw[i]
            cur = Sample(status, grams, stable, net=True if status == "ok" else None)
            i += 1
        events += [e for e in sw.observe(t, cur, 3, SPAN, watch_manual=True) if e.startswith("manual")]
        t = round(t + tick, 3)
    return events, sw


def test_hefe_herausnehmen_ist_keine_taste():
    events, sw = replay(HEFE)
    assert events == []
    assert sw.reference_g == 0                    # Ist folgt der Anzeige, nichts wird „festgehalten“


def test_salz_herausnehmen_ist_keine_taste():
    # 0.10.41 erkannte hier drei Tasten (2 + 22 + 16 g): das Tablet zeigte 40 g zu viel
    events, sw = replay(SALZ)
    assert events == []
    assert sw.reference_g == 0


def test_taste_ohne_striche_bleibt_erkannt():
    # Tara-Taste: ruhiger Wert → sofort ruhig 0
    events, _ = replay([(0, "ok", 0, True), (1, "ok", 300, True), (2, "ok", 0, True), (3, "ok", 0, True)])
    assert events == ["manual_tare"]


def test_taste_mit_strichen_bleibt_erkannt_auch_unruhig():
    # KERN zeigt beim Tastendruck kurz Striche (Befund 24.11.2026), danach auch unruhig bei 0
    events, _ = replay([(0, "ok", 0, True), (1, "ok", 300, True), (2, "invalid", None, False),
                        (2.4, "ok", 2, False), (3, "ok", 0, True)])
    assert events == ["manual_tare"]
