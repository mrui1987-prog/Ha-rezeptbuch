-- Migration 0020 – Wasser-Fenster beim Teigstart (docs/konzept-wasser-anbindung.md 8)
--
-- * recipe.water_hand: „Wasser bewusst von Hand“. Gehört zum Rezept, nicht zur Version (wie „darf vorproduziert
--   werden“): es entsteht keine neue Version. Automatik = Soll-Teigtemperatur an der Rezeptversion gesetzt;
--   Hand = water_hand = 1; beides leer = noch nicht entschieden, die Station fragt beim Teigstart.
-- Nur eine ergänzende Spalte; bestehende Rezepte bleiben „nicht entschieden“ (kein Rezept wird umgestellt).

ALTER TABLE recipe ADD COLUMN water_hand INTEGER NOT NULL DEFAULT 0 CHECK (water_hand IN (0, 1));
