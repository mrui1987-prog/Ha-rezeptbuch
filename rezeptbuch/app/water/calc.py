"""Mischungsrechnung für Wassertemperatur und Scherbeneis (docs/konzept-wasser-anbindung.md 3.1).

Richmannsche Mischungsregel (Energieerhaltung), Bezug 0 °C, Massen in kg, Wärmekapazität in kJ/(kg·K):

* T_Wasser = ((T_Soll − ΔT_K) · Σ(m·c) − Σ_übrige(m·c·T) − E_Eis) ÷ (m_Wasser · 4,19)
* Scherbeneis zählt in Σ(m·c) als Wasser (4,19), weil es im Teig schmilzt; Beitrag E_Eis = m · (2,1 · T_Eis − 334).
* T_Wasser < T_min: Flüssigkeit L bleibt, Wasser läuft mit T_min (Kalt),
  m_Eis = (Σ_übrige(m·c·T) + L·4,19·T_min + E_Eis,fest − (T_Soll − ΔT_K)·Σ(m·c)) ÷ (4,19·T_min − 2,1·T_Eis + 334).
* T_Wasser > T_max: Warnung, T_max wird gefahren, erwartete Teigtemperatur dazu.

Nur Rechnung, keine Datenbank – damit die Beispiele aus dem Konzept als Tests laufen.
"""

from __future__ import annotations

from dataclasses import dataclass, field

C_WATER = 4.19          # kJ/(kg·K)
C_ICE = 2.1             # kJ/(kg·K)
MELT_KJ = 334.0         # Schmelzwärme kJ/kg


@dataclass(frozen=True)
class Part:
    """Eine übrige Zutat (nicht Dosierwasser, nicht Scherbeneis): Masse kg, c, Temperatur °C."""
    mass_kg: float
    c: float
    temp_c: float


@dataclass
class Plan:
    water_kg: float                   # Wasser, das das Add-on liefert
    water_temp_c: float               # Temperatur für den Auftrag
    ice_kg: float = 0.0               # zusätzliches Scherbeneis (automatische Eiszeile)
    raw_temp_c: float | None = None   # T_Wasser ohne Eis und ohne Begrenzung
    case: str = "ok"                  # ok · ice · too_warm · no_ice (zu kalt nötig, kein Eis eingestellt)
    expected_c: float | None = None   # erwartete Teigtemperatur (mit ΔT_K)
    notes: list[str] = field(default_factory=list)


def ice_energy(mass_kg: float, ice_temp_c: float) -> float:
    """Beitrag des Eises bezogen auf 0 °C (negativ: entzieht Energie)."""
    return mass_kg * (C_ICE * ice_temp_c - MELT_KJ)


def _sums(parts: list[Part]) -> tuple[float, float]:
    mc = sum(p.mass_kg * p.c for p in parts)
    mct = sum(p.mass_kg * p.c * p.temp_c for p in parts)
    return mc, mct


def mix_temperature(parts: list[Part], water_kg: float, water_temp_c: float, ice_kg: float,
                    ice_temp_c: float) -> float | None:
    """Mischtemperatur vor dem Kneten (ohne ΔT_K) aus den tatsächlichen Werten (zum Lernen von ΔT_K)."""
    mc, mct = _sums(parts)
    total = mc + (water_kg + ice_kg) * C_WATER
    if total <= 0:
        return None
    return (mct + water_kg * C_WATER * water_temp_c + ice_energy(ice_kg, ice_temp_c)) / total


def plan(parts: list[Part], liquid_kg: float, target_c: float, knead_k: float, t_min: float, t_max: float,
         *, fixed_ice_kg: float = 0.0, ice_temp_c: float = -5.0, ice_available: bool = True) -> Plan:
    """Wassertemperatur und bei Bedarf Scherbeneis für einen Teig.

    ``liquid_kg`` = Dosierwasser laut Rezept (L), ``fixed_ice_kg`` = Eis aus einer Eiszeile im Rezept.
    """
    mc, mct = _sums(parts)
    sum_mc = mc + (liquid_kg + fixed_ice_kg) * C_WATER
    mix = target_c - knead_k
    e_fix = ice_energy(fixed_ice_kg, ice_temp_c)
    if liquid_kg <= 0:
        raise ValueError("Ohne Wasser gibt es nichts zu rechnen.")
    t_w = (mix * sum_mc - mct - e_fix) / (liquid_kg * C_WATER)

    def expected(water_kg: float, water_temp: float, ice_kg: float) -> float:
        temp = mix_temperature(parts, water_kg, water_temp, ice_kg + fixed_ice_kg, ice_temp_c)
        return round(temp + knead_k, 1)

    if t_min <= t_w <= t_max:
        return Plan(liquid_kg, round(t_w, 1), 0.0, t_w, "ok", round(target_c, 1))
    if t_w > t_max:
        return Plan(liquid_kg, round(t_max, 1), 0.0, t_w, "too_warm", expected(liquid_kg, t_max, 0.0),
                    [f"Wasser müsste {t_w:.1f} °C haben, das Wasser-Add-on schafft höchstens {t_max:.1f} °C."])
    if not ice_available:
        return Plan(liquid_kg, round(t_min, 1), 0.0, t_w, "no_ice", expected(liquid_kg, t_min, 0.0),
                    [f"Wasser zu warm: nötig wären {t_w:.1f} °C, kälter als {t_min:.1f} °C geht nicht "
                     "(kein Scherbeneis eingestellt)."])
    ice = (mct + liquid_kg * C_WATER * t_min + e_fix - mix * sum_mc) / (C_WATER * t_min - C_ICE * ice_temp_c + MELT_KJ)
    notes = []
    if ice >= liquid_kg:
        ice = liquid_kg
        notes.append("Selbst nur Scherbeneis reicht nicht für die Soll-Teigtemperatur.")
    ice = max(0.0, ice)
    water = liquid_kg - ice
    return Plan(water, round(t_min, 1), ice, t_w, "ice", expected(water, t_min, ice), notes)
