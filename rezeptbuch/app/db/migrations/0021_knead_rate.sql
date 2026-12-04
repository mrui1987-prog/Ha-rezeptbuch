-- Migration 0021 – Knet-Erwärmung nach Knetzeit (docs/konzept-knetwaerme.md, Michael 04.12.2026)
--
-- ΔT_K = Rate (K je gewichteter Knetminute) × gewichtete Knetzeit (langsam + Gewicht × schnell).
-- Die ersten 3 gemessenen Teige eines Rezepts rechnen mit dem Startwert aus den Einstellungen,
-- danach mit dem eigenen Wert (Mittel der letzten 5 gelernten Raten des Rezepts).
-- Je Teig gespeichert: gewichtete Knetzeit, benutzte Rate und die gelernte Rate.
-- Rezepte ohne Knetzeit rechnen weiter mit festem ΔT_K (Spalten bleiben leer).

ALTER TABLE dough_temperature ADD COLUMN knead_min REAL;      -- gewichtete Knetminuten dieses Teigs
ALTER TABLE dough_temperature ADD COLUMN knead_rate REAL;     -- benutzte Rate in K je gewichteter Minute
ALTER TABLE dough_temperature ADD COLUMN learned_rate REAL;   -- gelernt: (Ende − Mischung) ÷ knead_min
