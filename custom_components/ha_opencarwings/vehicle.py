"""Car generation and what it can report, decided like the OpenCARWINGS Android app does (MainViewModel).

Kept free of client imports so it is easy to test.
"""
from __future__ import annotations

# Cabin temperature that mean "no reading" (the server drops them for ABRP too).
CABIN_TEMP_INVALID = (-40, 87.5)
_CABIN_TEMP_TCU = "TCU033"


def car_generation(vin: str | None, tcu_ver: str | None, vehicle_code1: int | None) -> str:
    """Model label. Order as in the app: VIN prefix VZK = e-NV200, else vehicle_code1, then the TCU version."""
    if (vin or "").startswith("VZK"):
        return "e-NV200 40 kWh (2018+)" if tcu_ver == "TCU033" else "e-NV200"
    generation = "LEAF ZE0"
    if vehicle_code1 in (92, 146):
        generation = "LEAF AZE0"
    if tcu_ver == "06.42":  # older integration versions; the app does not know this value
        generation = "LEAF AZE0"
    if tcu_ver == "TCU032":
        generation = "LEAF AZE0 (2016-17)"
    if tcu_ver == "TCU033":
        generation = "LEAF ZE1"
    return generation


def cabin_temp_supported(tcu_ver: str | None) -> bool | None:
    """Only the TCU033 reports the cabin temperature. ``None`` while the TCU version is not known yet."""
    if not tcu_ver:
        return None
    return tcu_ver == _CABIN_TEMP_TCU


def cabin_temp_valid(value) -> bool:
    return value is not None and value not in CABIN_TEMP_INVALID
