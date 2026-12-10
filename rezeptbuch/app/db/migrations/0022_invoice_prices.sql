-- Migration 0022 – Preisübernahme aus der Rechnung (W2b, docs/wareneingang.md 5, Michael 10.12.2026)
--
-- Merkt je Rechnung, wann ihre Preise an die Bezugsquellen übernommen wurden. Damit zeigt das Archiv
-- „Preise offen/übernommen“, und eine ältere Rechnung schlägt ihren Preis nicht mehr vor, wenn eine
-- neuere Rechnung desselben Händlers für den Rohstoff schon übernommen ist.

ALTER TABLE receiving_document ADD COLUMN prices_applied_at TEXT;
