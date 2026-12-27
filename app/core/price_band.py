"""Convert VFAT quoted APR bands from tick offsets into price percents."""

from __future__ import annotations

import math
from typing import Any

# Uniswap V3 tick base. VFAT reports endpoint offsets as ticks/100 even when
# the payload asks for a price convention.
_TICK_BASE = 1.0001


def _num(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        n = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(n):
        return None
    return n


def tick_offset_to_price_pct(offset: float) -> float:
    """Convert a VFAT offset (ticks/100) into a percent price move from spot."""
    return 100.0 * math.expm1(math.log1p(_TICK_BASE - 1.0) * offset * 100.0)


def convert_vfat_band(band: dict[str, Any] | None) -> dict[str, Any]:
    """Return converted price-percent bounds, or {} if the band is unusable.

    VFAT ``minPricePercent`` / ``maxPricePercent`` are tick offsets divided by
    100. Treating them as already-converted price percents is accurate only for
    very tight ranges and badly wrong for wide ranges.
    """
    if not isinstance(band, dict):
        return {}
    lo_raw = _num(band.get("minPricePercent"))
    hi_raw = _num(band.get("maxPricePercent"))
    width_raw = _num(band.get("widthPercent"))
    if lo_raw is None or hi_raw is None:
        return {}
    if lo_raw == 0 and hi_raw == 0 and (width_raw is None or width_raw <= 0):
        return {}
    down = tick_offset_to_price_pct(lo_raw)
    up = tick_offset_to_price_pct(hi_raw)
    if not math.isfinite(down) or not math.isfinite(up):
        return {}
    width = up - down
    recon = tick_offset_to_price_pct(hi_raw - lo_raw)
    convention = str(band.get("rangePercentageConvention") or "")
    reconciled = True
    if width_raw is not None and width_raw > 0 and convention == "price":
        reconciled = abs(recon - width_raw) <= max(0.05, abs(width_raw) * 0.002)
    label = f"{down:+.1f}%…{up:+.1f}%"
    return {
        "apr_band_tick_min": round(lo_raw, 4),
        "apr_band_tick_max": round(hi_raw, 4),
        "apr_band_min_pct": round(down, 4),
        "apr_band_max_pct": round(up, 4),
        "apr_band_width_pct": round(width, 4),
        "apr_band_label": label,
        "apr_band_convention": convention or "tick/100",
        "apr_band_reconciled": reconciled,
        "apr_already_concentrated": True,
    }
