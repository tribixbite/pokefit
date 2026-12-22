"""Which Bambu project settings hold one block of values per filament.

A project's per-filament arrays are filament-major blocks (n filaments x k values; k = 1, or one per nozzle variant on
an X2D/H2D, 6 there). Telling them apart by length alone ("divisible by n") misreads printer and process arrays
whenever n divides their length: on a 2-, 3- or 6-filament X2D project `outer_wall_speed` (6 values, one per nozzle
variant), `nozzle_diameter` (2) or `printable_area` (4) were re-ordered as if they were filaments, so one nozzle
printed with the other's retraction and speeds, or the slice failed. The keys come from Bambu's own filament presets
and the bundled 17-filament reference (`scripts/filament_keys.py` regenerates the list)."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

KEYS_FILE = Path(__file__).resolve().parent / "profiles" / "filament_keys.json"


@lru_cache(maxsize=1)
def filament_keys() -> frozenset[str]:
    """The per-filament setting names."""
    return frozenset(json.loads(KEYS_FILE.read_text(encoding="utf-8"))["keys"])


def per_filament(settings: dict[str, Any], key: str, n: int) -> bool:
    """`settings[key]` holds one block per filament of `n`. Raises ValueError for a per-filament key whose length is
    not a multiple of n (a damaged project: reshaping it would put values on the wrong filaments)."""
    val = settings.get(key)
    if key not in filament_keys() or not isinstance(val, list) or n < 1:
        return False
    if len(val) == 1 and n > 1:
        # One value for every filament: Bambu Studio 2.9.2 print files write some (filament_retract_length_toolchange
        # ["nil"], ironing_fan_speed ["-1"], ...) so; kept as it is, it still holds for any number of filaments.
        return False
    if len(val) == 0 or len(val) % n:
        raise ValueError(f"project setting {key!r} has {len(val)} values, not a block per filament for {n} "
                         f"filaments")
    return True
