-- Migration 0019 – Anbindung Wasser-Add-on, W-B Teil 2 (docs/konzept-wasser-anbindung.md 3.1, 3.2, 5)
--
-- * raw_material.heat_capacity: Wärmekapazität in kJ/(kg·K); leer = Vorgabe nach Art (Mehl 1,7, Wasser 4,19 …).
-- * storage_location.temperature_c: feste Temperatur je Lagerort (Michael 01.12.2026, 22:12: vorerst ohne Fühler).
-- * recipe_version.dough_temp_c / knead_rise_k: Soll-Teigtemperatur und Startwert der Knet-Erwärmung ΔT_K.
-- * batch_item.sort_key: Reihenfolge der automatisch eingefügten Eiszeile (direkt hinter dem Wasser).
-- * water_order: Wasserauftrag je Teig (id = Chargennummer) mit dem zuletzt gemeldeten Zustand.
-- * dough_temperature: Rechnung beim Teigstart und Teigendtemperatur je Teig (Tabelle der Teigendtemperaturen).
-- Nur ergänzende Spalten und neue Tabellen; bestehende Daten bleiben unverändert.

ALTER TABLE raw_material ADD COLUMN heat_capacity REAL
    CHECK (heat_capacity IS NULL OR (heat_capacity >= 0.1 AND heat_capacity <= 10));

ALTER TABLE storage_location ADD COLUMN temperature_c REAL
    CHECK (temperature_c IS NULL OR (temperature_c >= -40 AND temperature_c <= 60));

ALTER TABLE recipe_version ADD COLUMN dough_temp_c REAL
    CHECK (dough_temp_c IS NULL OR (dough_temp_c >= 5 AND dough_temp_c <= 45));
ALTER TABLE recipe_version ADD COLUMN knead_rise_k REAL
    CHECK (knead_rise_k IS NULL OR (knead_rise_k >= -10 AND knead_rise_k <= 30));

ALTER TABLE batch_item ADD COLUMN sort_key REAL;

CREATE TABLE water_order (
    batch_id     INTEGER PRIMARY KEY REFERENCES batch (id) ON DELETE RESTRICT,
    order_key    TEXT    NOT NULL UNIQUE,
    -- Chargenzeilen des Dosierwassers, z. B. „3“ oder „3,7“ (je Teig ein Auftrag)
    positions    TEXT    NOT NULL CHECK (length(positions) > 0),
    -- open = beim Wasser-Add-on, done = Ist übernommen, hand = wird gewogen, discarded = verworfen
    state        TEXT    NOT NULL CHECK (state IN ('open', 'done', 'hand', 'discarded')),
    remote_state TEXT,
    volume_l     REAL    NOT NULL CHECK (volume_l > 0),
    temp_c       REAL,
    actual_l     REAL,
    message      TEXT,
    created_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE INDEX idx_water_order_state ON water_order (state);

CREATE TABLE dough_temperature (
    batch_id       INTEGER PRIMARY KEY REFERENCES batch (id) ON DELETE RESTRICT,
    recipe_id      INTEGER NOT NULL REFERENCES recipe (id) ON DELETE RESTRICT,
    target_c       REAL    NOT NULL,
    knead_k        REAL    NOT NULL,
    water_temp_c   REAL,
    water_l        REAL,
    ice_g          INTEGER,
    t_min          REAL,
    t_max          REAL,
    range_source   TEXT    CHECK (range_source IS NULL OR range_source IN ('addon', 'fallback')),
    expected_c     REAL,
    warning        TEXT,
    calc_json      TEXT    NOT NULL,
    end_temp_c     REAL    CHECK (end_temp_c IS NULL OR (end_temp_c >= -10 AND end_temp_c <= 60)),
    mix_temp_c     REAL,
    learned_k      REAL,
    skipped        INTEGER NOT NULL DEFAULT 0 CHECK (skipped IN (0, 1)),
    measured_at    TEXT,
    created_at     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE INDEX idx_dough_temperature_recipe ON dough_temperature (recipe_id, measured_at);
