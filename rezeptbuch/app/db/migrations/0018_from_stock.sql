-- Migration 0018 – Unterrezepte „aus Vorrat“ (docs/aus-vorrat.md, Entscheidungen Michael 30.11.2026)
--
-- * recipe.from_stock: Haken „aus Vorrat“ (AV-1). Steht das Rezept als Unterrezept in einem anderen Rezept,
--   entsteht beim Start kein Unterrezept-Auftrag; die Zeile wird im Hauptteig gewogen und bucht nichts.
-- * recipe.stock_tolerance_g: Toleranz beim Entnehmen in Gramm, Vorgabe 20 g (AV-3, L7: keine Zeilentoleranz).
-- * batch_item.stock_recipe_id: Chargenzeile „aus Vorrat“ (item_type bleibt 'sub_recipe', kein Unterauftrag).
-- * production_order.stock_for_date: Ansatz-Auftrag für diesen Produktionstag (Tagesansatz, Teil 3).
-- * stock_plan: je Rezept „aus Vorrat“ und Produktionstag gewählter Ansatztag und eingeplanter Rest (L2, L4, L5).
-- Alles nur ergänzende Spalten bzw. eine neue Tabelle; bestehende Daten bleiben unverändert.

ALTER TABLE recipe ADD COLUMN from_stock INTEGER NOT NULL DEFAULT 0 CHECK (from_stock IN (0, 1));
ALTER TABLE recipe ADD COLUMN stock_tolerance_g INTEGER NOT NULL DEFAULT 20
    CHECK (stock_tolerance_g >= 0 AND stock_tolerance_g <= 100000);

ALTER TABLE batch_item ADD COLUMN stock_recipe_id INTEGER REFERENCES recipe (id) ON DELETE RESTRICT;

ALTER TABLE production_order ADD COLUMN stock_for_date TEXT
    CHECK (stock_for_date IS NULL OR stock_for_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]');

CREATE TABLE stock_plan (
    recipe_id      INTEGER NOT NULL REFERENCES recipe (id) ON DELETE CASCADE,
    consumer_date  TEXT    NOT NULL,
    ansatz_date    TEXT,
    rest_g         INTEGER NOT NULL DEFAULT 0 CHECK (rest_g >= 0),
    updated_at     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    PRIMARY KEY (recipe_id, consumer_date)
);
