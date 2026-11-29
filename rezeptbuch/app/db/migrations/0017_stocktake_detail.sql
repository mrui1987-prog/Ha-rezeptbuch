-- migration: foreign_keys=off
-- Migration 0017 – Inventur, Ergänzung nach dem Detailkonzept docs/inventur.md (K03-63 bis K03-72,
-- freigegeben 23.11.2026, 05:09; Auftrag Michael 29.11.2026, 21:35 „Alle fehlenden Teile“)
--
-- * raw_material.interim_stocktake: Haken „Zwischeninventur“ am Rohstoff (K03-66)
-- * stocktake neu aufbauen (CHECK-Regel): Umfang zusätzlich 'interim' = nur Rohstoffe mit Haken (K03-66)
-- * stocktake_count.last_movement_id: höchste stock_movement.id im Moment der Zählung – damit lassen sich
--   Bewegungen auch in derselben Sekunde eindeutig vor/nach der Zählung einordnen (Stichtag, K03-64)
-- * stocktake_line.stock_at_cutoff: Bestand am Stichtag 24:00 (Fortschreibung/Rückrechnung, K03-64);
--   der Inventurwert rechnet mit dieser Menge
-- * stocktake_line.action zusätzlich 'start' (gezählt, Bestandsführung beginnt, K03-68) und
--   'counted_only' (gezählt, Bestandsführung bewusst nicht begonnen – Haken abgewählt) → Neuaufbau
-- * Trigger: Zähleinträge und Ergebniszeilen einer abgeschlossenen oder verworfenen Inventur sind
--   unveränderlich (docs/inventur.md 10, K03-70)

ALTER TABLE raw_material ADD COLUMN interim_stocktake INTEGER NOT NULL DEFAULT 0
    CHECK (interim_stocktake IN (0, 1));

CREATE TABLE stocktake_new (
    id                   INTEGER PRIMARY KEY,
    name                 TEXT    NOT NULL CHECK (length(trim(name)) > 0),
    stichtag             TEXT    NOT NULL CHECK (stichtag GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    scope                TEXT    NOT NULL DEFAULT 'stocked' CHECK (scope IN ('stocked', 'active', 'interim')),
    status               TEXT    NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed', 'cancelled')),
    created_at           TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    closed_at            TEXT,
    total_value_cents    INTEGER,
    missing_price_count  INTEGER,
    note                 TEXT,
    CHECK ((status = 'open') = (closed_at IS NULL))
);
INSERT INTO stocktake_new (id, name, stichtag, scope, status, created_at, closed_at, total_value_cents,
                           missing_price_count, note)
    SELECT id, name, stichtag, scope, status, created_at, closed_at, total_value_cents, missing_price_count, note
    FROM stocktake;
DROP TABLE stocktake;
ALTER TABLE stocktake_new RENAME TO stocktake;
CREATE UNIQUE INDEX idx_stocktake_one_open ON stocktake (status) WHERE status = 'open';

ALTER TABLE stocktake_count ADD COLUMN last_movement_id INTEGER;

CREATE TABLE stocktake_line_new (
    stocktake_id       INTEGER NOT NULL REFERENCES stocktake (id) ON DELETE CASCADE,
    raw_material_id    INTEGER NOT NULL REFERENCES raw_material (id) ON DELETE RESTRICT,
    counted            INTEGER,
    action             TEXT    NOT NULL CHECK (action IN ('set', 'unchanged', 'zero', 'start', 'counted_only')),
    book_before        INTEGER,
    stock_after        INTEGER,
    since_count        INTEGER NOT NULL DEFAULT 0,
    value_qty          INTEGER,
    price_cents        INTEGER,
    value_cents        INTEGER,
    stock_movement_id  INTEGER REFERENCES stock_movement (id) ON DELETE RESTRICT,
    number             INTEGER NOT NULL,
    name               TEXT    NOT NULL,
    type               TEXT    NOT NULL,
    pack_g             INTEGER,
    pack_label         TEXT,
    locations          TEXT,
    is_deposit         INTEGER NOT NULL DEFAULT 0,
    stock_at_cutoff    INTEGER,
    PRIMARY KEY (stocktake_id, raw_material_id),
    CHECK ((action IN ('set', 'start', 'counted_only')) = (counted IS NOT NULL))
);
INSERT INTO stocktake_line_new (stocktake_id, raw_material_id, counted, action, book_before, stock_after,
                                since_count, value_qty, price_cents, value_cents, stock_movement_id, number, name,
                                type, pack_g, pack_label, locations, is_deposit, stock_at_cutoff)
    SELECT stocktake_id, raw_material_id, counted, action, book_before, stock_after, since_count, value_qty,
           price_cents, value_cents, stock_movement_id, number, name, type, pack_g, pack_label, locations,
           is_deposit, value_qty
    FROM stocktake_line;
DROP TABLE stocktake_line;
ALTER TABLE stocktake_line_new RENAME TO stocktake_line;

-- Unveränderlich nach Abschluss/Verwerfen (Ergebniszeilen entstehen beim Abschluss, solange noch 'open')
CREATE TRIGGER trg_stocktake_count_locked_ins BEFORE INSERT ON stocktake_count
WHEN (SELECT status FROM stocktake WHERE id = NEW.stocktake_id) <> 'open'
BEGIN SELECT RAISE(ABORT, 'stocktake_locked'); END;
CREATE TRIGGER trg_stocktake_count_locked_upd BEFORE UPDATE ON stocktake_count
WHEN (SELECT status FROM stocktake WHERE id = OLD.stocktake_id) <> 'open'
BEGIN SELECT RAISE(ABORT, 'stocktake_locked'); END;
CREATE TRIGGER trg_stocktake_count_locked_del BEFORE DELETE ON stocktake_count
WHEN (SELECT status FROM stocktake WHERE id = OLD.stocktake_id) <> 'open'
BEGIN SELECT RAISE(ABORT, 'stocktake_locked'); END;
CREATE TRIGGER trg_stocktake_line_locked_upd BEFORE UPDATE ON stocktake_line
WHEN (SELECT status FROM stocktake WHERE id = OLD.stocktake_id) <> 'open'
BEGIN SELECT RAISE(ABORT, 'stocktake_locked'); END;
CREATE TRIGGER trg_stocktake_line_locked_del BEFORE DELETE ON stocktake_line
WHEN (SELECT status FROM stocktake WHERE id = OLD.stocktake_id) <> 'open'
BEGIN SELECT RAISE(ABORT, 'stocktake_locked'); END;
