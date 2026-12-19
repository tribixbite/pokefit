"""Purge volumes between filaments from their colours, as Bambu Studio computes them.

Bambu Studio fills `flush_volumes_matrix` (mm³ per filament pair, one n×n block per nozzle) from the filament
colours whenever a colour changes, and the X2D purges that much in the chute before each change (`M620.10 ... L`).
The Bambu CLI does not recompute it: a project sliced with other colours than it prints keeps the purges of the
colours it lists. pokefit sliced the Cyndaquil with its paint colours (body #887929) while the spools were
red and white: red to white was flushed 215 mm³ where Bambu gives white after red 700+, and the white came out
pink (2026-12-19). So every slice now carries the matrix of the colours that actually print (`matrix`).

A port of BambuStudio master (2026-12): `FlushVolCalc.cpp` (`calc_flush_vol`, `calc_flush_vol_rgb`),
`FlushVolPredictor.cpp` (measured colour pairs, CIEDE2000 match within 5) and the GUI's matrix fill
(`Plater.cpp` `get_min_flush_volumes`, `WipeTowerDialog.cpp` `CalcFlushingVolumes`). The measured tables live in
Bambu Studio's `resources/flush/` (read from the installed slicer; without one, the colour formula alone).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np

MAX_FLUSH = 900                 # g_max_flush_volume
FROM_SUPPORT_MIN = 700          # g_min_flush_volume_from_support
TO_SUPPORT = 230                # g_flush_volume_to_support
SIMILAR_DE = 5.0                # FlushPredict::is_similar_color's CIEDE2000 threshold
DATASET_FILES = {0: "flush_data_standard.txt", 1: "flush_data_dual_standard.txt", 2: "flush_data_dual_highflow.txt"}
PAIRS_FILE = "flush_data_material_pair.json"

RGB = tuple[int, int, int]


def parse_colour(c: str) -> tuple[RGB, int]:
    """'#RRGGBB' or '#RRGGBBAA' -> ((r, g, b), alpha). A transparent filament purges like white (Bambu)."""
    s = str(c).strip().lstrip("#")
    try:
        r, g, b = (int(s[i:i + 2], 16) for i in (0, 2, 4))
        a = int(s[6:8], 16) if len(s) >= 8 else 255
    except ValueError:
        return (255, 255, 255), 255
    return (r, g, b), a


# ------------------------------------------------------------------------------------------------ colour maths

# Bambu computes in C++ `float`: kept as 32-bit here, or a volume on a whole number truncates one lower (white's
# luminance is 0.9999999999999999 in double, 1.0 as a float: black -> white 651 instead of Bambu's 652).
F = np.float32


def _rgb_to_hsv(r: np.float32, g: np.float32, b: np.float32) -> tuple[np.float32, np.float32, np.float32]:
    """ColorSpaceConvert.cpp RGB2HSV: h in degrees (fmod keeps the sign: reds with g < b give negative h)."""
    cmax, cmin = max(r, g, b), min(r, g, b)
    d = F(cmax - cmin)
    if abs(d) < 0.001:
        h = F(0.0)
    elif cmax == r:
        h = F(60.0) * F(math.fmod(F((g - b) / d), 6.0))
    elif cmax == g:
        h = F(60.0) * F((b - r) / d + F(2))
    else:
        h = F(60.0) * F((r - g) / d + F(4))
    s = F(0.0) if abs(cmax) < 0.001 else F(d / cmax)
    return F(h), s, F(cmax)


def _radians(deg: np.float32) -> np.float32:
    return F(deg / F(180.0) * math.pi)


def _delta_hs(h1: np.float32, s1: np.float32, v1: np.float32,
              h2: np.float32, s2: np.float32, v2: np.float32) -> np.float32:
    a1, a2 = _radians(h1), _radians(h2)
    dx = F(F(np.cos(a1)) * s1 * v1 - F(np.cos(a2)) * s2 * v2)
    dy = F(F(np.sin(a1)) * s1 * v1 - F(np.sin(a2)) * s2 * v2)
    return min(F(1.2), F(np.sqrt(F(dx * dx + dy * dy))))


def _luminance(r: float | np.floating, g: float | np.floating, b: float | np.floating) -> np.float32:
    """Computed in double, returned as a float (as Bambu's)."""
    return F(float(r) * 0.3 + float(g) * 0.59 + float(b) * 0.11)


def _lab(c: RGB) -> tuple[float, float, float]:
    """FlushPredict::RGB2LAB (sRGB, D65 white 95.0489 / 100 / 108.884)."""
    def gamma(x: float) -> float:
        return ((x + 0.055) / 1.055) ** 2.4 if x > 0.04045 else x / 12.92
    r, g, b = (gamma(v / 255.0) * 100 for v in c)
    x = 0.412453 * r + 0.357580 * g + 0.180423 * b
    y = 0.212671 * r + 0.715160 * g + 0.072169 * b
    z = 0.019334 * r + 0.119193 * g + 0.950227 * b

    def f(t: float) -> float:
        return t ** (1.0 / 3.0) if t > 0.008856 else 7.787 * t + 0.137931
    xn, yn, zn = f(x / 95.0489), f(y / 100.0), f(z / 108.8840)
    return 116.0 * yn - 16.0, 500.0 * (xn - yn), 200.0 * (yn - zn)


def ciede2000(c1: RGB, c2: RGB) -> float:
    """FlushPredict::calc_color_distance (CIEDE2000, kL = kC = kH = 1)."""
    l1, a1, b1 = _lab(c1)
    l2, a2, b2 = _lab(c2)
    p25 = 25.0 ** 7
    cm = (math.hypot(a1, b1) + math.hypot(a2, b2)) / 2.0
    g = 0.5 * (1 - math.sqrt(cm ** 7 / (cm ** 7 + p25)))
    pa1, pa2 = (1 + g) * a1, (1 + g) * a2
    pc1, pc2 = math.hypot(pa1, b1), math.hypot(pa2, b2)

    def hue(pa: float, pb: float) -> float:
        if pa == 0 and pb == 0:
            return 0.0
        h = math.atan2(pb, pa)
        return h + 2 * math.pi if h < 0 else h
    ph1, ph2 = hue(pa1, b1), hue(pa2, b2)
    dl, dc = l2 - l1, pc2 - pc1
    if pc1 * pc2 == 0:
        dh = 0.0
    else:
        d = ph2 - ph1
        if d < -math.pi:
            d += 2 * math.pi
        elif d > math.pi:
            d -= 2 * math.pi
        dh = 2 * math.sqrt(pc1 * pc2) * math.sin(d / 2.0)
    lm, cmp = (l1 + l2) / 2.0, (pc1 + pc2) / 2.0
    hs = ph1 + ph2
    if pc1 * pc2 == 0:
        hm = hs
    elif abs(ph1 - ph2) <= math.pi:
        hm = hs / 2
    else:
        hm = (hs + 2 * math.pi) / 2.0 if hs < 2 * math.pi else (hs - 2 * math.pi) / 2.0
    t = (1 - 0.17 * math.cos(hm - math.radians(30)) + 0.24 * math.cos(2 * hm)
         + 0.32 * math.cos(3 * hm + math.radians(6)) - 0.2 * math.cos(4 * hm - math.radians(63)))
    dtheta = math.radians(30) * math.exp(-(((hm - math.radians(275)) / math.radians(25)) ** 2))
    rc = 2 * math.sqrt(cmp ** 7 / (cmp ** 7 + p25))
    sl = 1 + (0.015 * (lm - 50) ** 2) / math.sqrt(20 + (lm - 50) ** 2)
    sc = 1 + 0.045 * cmp
    sh = 1 + 0.015 * cmp * t
    rt = -math.sin(2 * dtheta) * rc
    return math.sqrt((dl / sl) ** 2 + (dc / sc) ** 2 + (dh / sh) ** 2 + rt * (dc / sc) * (dh / sh))


# ------------------------------------------------------------------------------------------------ measured data

@dataclass
class Dataset:
    """One of Bambu's measured purge tables: its colour list and volume per (from, to) colour pair."""
    colours: list[RGB] = field(default_factory=list)
    volumes: dict[tuple[RGB, RGB], float] = field(default_factory=dict)
    _near: dict[RGB, RGB | None] = field(default_factory=dict, repr=False)

    def similar(self, c: RGB) -> RGB | None:
        """The first listed colour within `SIMILAR_DE` of `c` (cached: a 17-filament matrix asks ~1000 times)."""
        if c not in self._near:
            self._near[c] = next((x for x in self.colours if ciede2000(x, c) <= SIMILAR_DE), None)
        return self._near[c]

    def predict(self, src: RGB, dst: RGB) -> float | None:
        """FlushVolPredictor::predict: the listed colours similar to each, then that pair's measured volume."""
        a, b = self.similar(src), self.similar(dst)
        if a is None or b is None:
            return None
        return self.volumes.get((a, b))


def read_dataset(path: Path) -> Dataset | None:
    """A `flush_data_*.txt`: a description line, the colour list, a header, then `#from #to volume` rows."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    if len(lines) < 3:
        return None
    ds = Dataset([parse_colour(c)[0] for c in lines[1].split()])
    for ln in lines[3:]:
        parts = ln.split()
        if len(parts) >= 3:
            ds.volumes[(parse_colour(parts[0])[0], parse_colour(parts[1])[0])] = float(parts[2])
    return ds


@dataclass
class Tables:
    """Bambu Studio's flush resources: measured colour datasets by number and measured material pairs."""
    datasets: dict[int, Dataset] = field(default_factory=dict)
    pairs: dict[tuple[str, str], float] = field(default_factory=dict)


@lru_cache(maxsize=4)
def load_tables(resources: str | None) -> Tables:
    """The tables under `<resources>/flush` (Bambu Studio's resources folder); empty without one."""
    out = Tables()
    if not resources:
        return out
    root = Path(resources) / "flush"
    for k, name in DATASET_FILES.items():
        ds = read_dataset(root / name)
        if ds is not None:
            out.datasets[k] = ds
    try:
        data = json.loads((root / PAIRS_FILE).read_text(encoding="utf-8"))
        for item in data.get("pairs", []):
            if item.get("from") and item.get("to") and "purge" in item:
                out.pairs[(str(item["from"]), str(item["to"]))] = float(item["purge"])
    except (OSError, ValueError):
        pass
    return out


def slicer_resources() -> str | None:
    """The installed Bambu Studio's resources folder (beside its executable), if there is one."""
    from .slicer import find_exe
    exe = find_exe()
    if exe is None:
        return None
    res = Path(exe).parent / "resources"
    return str(res) if (res / "flush").is_dir() else None


# ------------------------------------------------------------------------------------------------ volumes

def _rgb_volume(src: RGB, dst: RGB, dataset: int, tables: Tables) -> int:
    """FlushVolCalculator::calc_flush_vol_rgb: dataset 0 looks the pair up first; else Bambu's colour formula."""
    if dataset == 0 and 0 in tables.datasets:
        v = tables.datasets[0].predict(src, dst)
        if v is not None:
            return int(v)
    sr, sg, sb = (F(x) / F(255.0) for x in src)
    dr, dg, db = (F(x) / F(255.0) for x in dst)
    h1, s1, v1 = _rgb_to_hsv(sr, sg, sb)
    h2, s2, v2 = _rgb_to_hsv(dr, dg, db)
    hs_dist = _delta_hs(h1, s1, v1, h2, s2, v2)
    # A colour change shows more on a light destination and after a dark source.
    lum_from, lum_to = _luminance(sr, sg, sb), _luminance(dr, dg, db)
    if lum_to >= lum_from:
        lumi = F(F(np.power(F(lum_to - lum_from), F(0.7))) * F(560.0))
    else:
        lumi = F(F(lum_from - lum_to) * F(80.0))
        hs_dist = min(F(0.67 * float(v2) + 0.33 * float(v1)), hs_dist)
    hs = F(F(230.0) * hs_dist)
    c120 = F(np.cos(_radians(F(120.0))))
    vol = F(np.sqrt(F(hs * hs + lumi * lumi - F(2) * hs * lumi * c120)))
    return int(max(vol, F(60.0)))


def volume(src: str, dst: str, dataset: int, min_flush: int, tables: Tables,
           src_id: str = "", dst_id: str = "") -> int:
    """FlushVolCalculator::calc_flush_vol: mm³ to purge going from colour `src` to `dst` on a nozzle whose measured
    dataset is `dataset`, plus the nozzle's own minimum; at least a measured material pair's purge (filament ids)."""
    (sr, sa), (dr, da) = parse_colour(src), parse_colour(dst)
    s = (255, 255, 255) if sa == 0 else sr
    d = (255, 255, 255) if da == 0 else dr
    measured_colour = tables.datasets[dataset].predict(s, d) if dataset != 0 and dataset in tables.datasets else None
    if measured_colour is not None:
        vol = F(measured_colour)
    else:
        vol = F(_rgb_volume(s, d, dataset, tables))
        # Bambu compares 0-255 luminance with thresholds on 0-1 (180/255, 75/255): "dark" is almost any colour and
        # "light" only black. Kept as Bambu has it.
        if dataset != 0 and _luminance(*s) > 180 / 255 and _luminance(*d) < 75 / 255:
            vol = F(float(vol) * 1.3)
        vol = F(vol + F(min_flush))
    predicted = min(int(vol), MAX_FLUSH)
    measured = tables.pairs.get((src_id, dst_id))
    if measured is not None:
        return min(max(predicted, int(measured)), MAX_FLUSH)
    return predicted


def _at(values: list, i: int, default: float) -> float:
    try:
        v = values[i]
        return default if v in (None, "nil", "") else float(v)
    except (IndexError, TypeError, ValueError):
        return default


def min_flushes(settings: dict, nozzle: int, n: int) -> list[int]:
    """Plater.cpp get_min_flush_volumes: per filament, the nozzle's volume less what a long retraction when cutting
    leaves out of it (only when the machine and the filament enable it)."""
    nozzle_volume = int(_at(list(settings.get("nozzle_volume") or []), nozzle, 0))
    level = int(_at([settings.get("enable_long_retraction_when_cut")], 0, 0))
    active = _at(list(settings.get("long_retractions_when_cut") or []), nozzle, 0) == 1
    printer_len = _at(list(settings.get("retraction_distances_when_cut") or []), nozzle, 18.0)
    fil_on = list(settings.get("filament_long_retractions_when_cut") or [])
    fil_len = list(settings.get("filament_retraction_distances_when_cut") or [])
    diam = list(settings.get("filament_diameter") or [])
    out = []
    for i in range(n):
        retract = printer_len if (level and active) else 0.0
        flag = _at(fil_on, i, 0)
        if flag == 0:
            retract = 0.0
        elif flag == 1 and level == 2:            # LongRectrationLevel::EnableFilament
            retract = _at(fil_len, i, printer_len)
        d = _at(diam, i, 1.75)
        out.append(int(nozzle_volume - math.pi * d * d / 4 * int(retract)))
    return out


def _variant(settings: dict, nozzle: int) -> int:
    """Where nozzle `nozzle`'s values sit in per-variant arrays (`nozzle_flush_dataset`): its variant ("Bowden Standard"
    = `extruder_type` + `nozzle_volume_type`) in `printer_extruder_variant`; the nozzle's index without them. Matched on
    Bambu Studio's own matrices: the X2D's right nozzle uses "Bowden Standard"'s dataset 1, not entry 1 (dataset 2)."""
    kinds = list(settings.get("extruder_type") or [])
    volumes = list(settings.get("nozzle_volume_type") or [])
    variants = [str(v) for v in (settings.get("printer_extruder_variant") or [])]
    if nozzle < len(kinds) and nozzle < len(volumes):
        name = f"{kinds[nozzle]} {volumes[nozzle]}"
        if name in variants:
            return variants.index(name)
    return nozzle


def matrix(settings: dict, colours: list[str], tables: Tables | None = None) -> list[str]:
    """`flush_volumes_matrix` for filaments printing these colours (filament i = colours[i]), one n×n block per
    nozzle (`flush_multiplier` has one entry per nozzle), as Bambu Studio's purge dialog fills it."""
    if tables is None:
        tables = load_tables(slicer_resources())
    n = len(colours)
    nozzles = max(1, len(settings.get("flush_multiplier") or [1]))
    datasets = [int(_at(list(settings.get("nozzle_flush_dataset") or []), _variant(settings, k), 0))
                for k in range(nozzles)]
    ids = [str(x) for x in (settings.get("filament_ids") or [])]
    support = [str(x) in ("1", "true") for x in (settings.get("filament_is_support") or [])]
    out: list[str] = []
    for k in range(nozzles):
        mins = min_flushes(settings, k, n)
        for a in range(n):
            for b in range(n):
                if a == b:
                    v = 0
                elif b < len(support) and support[b]:
                    v = TO_SUPPORT
                else:
                    v = volume(colours[a], colours[b], datasets[k], mins[a], tables,
                               ids[a] if a < len(ids) else "", ids[b] if b < len(ids) else "")
                    if a < len(support) and support[a]:
                        v = max(FROM_SUPPORT_MIN, v)
                out.append(str(v))
    return out
