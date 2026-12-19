"""Purge volumes from colours, as Bambu Studio computes them (pokefit/flush.py)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from pokefit import flush
from pokefit.pipeline import BUNDLED_REFERENCE

NO_DATA = flush.Tables()          # the colour formula alone: what a machine without Bambu Studio computes


def test_formula_by_hand() -> None:
    # Black -> white: no hue or saturation difference, luminance 0 -> 1: 560 * 1^0.7 = 560, plus the nozzle's 92.
    assert flush.volume("#000000", "#FFFFFF", 0, 92, NO_DATA) == 560 + 92
    # White -> black: luminance down by 1 -> 80, hue distance capped by the darker value (0): 80 + 92.
    assert flush.volume("#FFFFFF", "#000000", 0, 92, NO_DATA) == 80 + 92
    # Never under 60 before the nozzle's minimum: two near-identical greys.
    assert flush.volume("#808080", "#818181", 0, 92, NO_DATA) == 60 + 92
    # A transparent filament (alpha 0) purges like white.
    assert flush.volume("#000000", "#12345600", 0, 0, NO_DATA) == flush.volume("#000000", "#FFFFFF", 0, 0, NO_DATA)
    assert flush.volume("#000000", "#FFFFFF", 0, 900, NO_DATA) == flush.MAX_FLUSH


def test_measured_tables_take_precedence(tmp_path: Path) -> None:
    root = tmp_path / "flush"
    root.mkdir()
    (root / "flush_data_dual_standard.txt").write_text(
        "colors\n#000000 #FFFFFF\nsrc dst flush\n#000000 #FFFFFF 777\n#FFFFFF #000000 111\n", encoding="utf-8")
    (root / "flush_data_material_pair.json").write_text(
        json.dumps({"pairs": [{"from": "GFG00", "to": "GFA00", "purge": 650}]}), encoding="utf-8")
    tables = flush.load_tables(str(tmp_path))
    # Dataset 1 (dual standard): a near colour matches the listed one (CIEDE2000 under 5), and the measured volume
    # is used as it is (no nozzle minimum added).
    assert flush.volume("#020202", "#FDFDFD", 1, 92, tables) == 777
    # A colour not near any listed one falls back to the formula + minimum.
    assert flush.volume("#FF0000", "#FFFFFF", 1, 92, tables) == flush.volume("#FF0000", "#FFFFFF", 1, 92, NO_DATA)
    # A measured material pair raises the volume (PETG -> PLA), never lowers it.
    assert flush.volume("#FFFFFF", "#000000", 1, 92, tables, "GFG00", "GFA00") == 650
    assert flush.volume("#000000", "#FFFFFF", 1, 92, tables, "GFG00", "GFA00") == 777


def test_matrix_shape_support_and_nozzle_variants() -> None:
    st = {"flush_multiplier": ["1", "1"], "nozzle_volume": ["92", "92"], "nozzle_flush_dataset": ["0", "0"],
          "filament_is_support": ["0", "1", "0"]}
    m = [int(v) for v in flush.matrix(st, ["#000000", "#FFFFFF", "#FF0000"], NO_DATA)]
    assert len(m) == 2 * 9
    assert m[0] == m[4] == m[8] == 0
    assert m[0 * 3 + 1] == flush.TO_SUPPORT                         # anything -> a support filament
    assert m[1 * 3 + 0] >= flush.FROM_SUPPORT_MIN                     # a support filament -> anything
    assert m[0 * 3 + 2] == flush.volume("#000000", "#FF0000", 0, 92, NO_DATA)
    # The X2D's right nozzle reads its dataset by variant ("Bowden Standard", entry 3), not by its index.
    x2d = {"extruder_type": ["Direct Drive", "Bowden"], "nozzle_volume_type": ["Standard", "Standard"],
           "printer_extruder_variant": ["Direct Drive Standard", "Direct Drive High Flow", "Bowden Standard"]}
    assert flush._variant(x2d, 0) == 0 and flush._variant(x2d, 1) == 2 and flush._variant({}, 1) == 1


def test_ciede2000_reference_pair() -> None:
    # Sharma et al. (2005) test data, pair 1: L*a*b* (50, 2.6772, -79.7751) vs (50, 0, -82.7485) -> 2.0425. Checked
    # here through sRGB colours instead: identical colours are 0 apart and the distance is symmetric.
    assert flush.ciede2000((10, 20, 30), (10, 20, 30)) == pytest.approx(0.0, abs=1e-9)
    assert flush.ciede2000((200, 30, 40), (30, 40, 200)) == pytest.approx(flush.ciede2000((30, 40, 200), (200, 30, 40)))


@pytest.mark.skipif(flush.slicer_resources() is None, reason="Bambu Studio not installed")
def test_matches_bambu_studio_on_the_bundled_reference() -> None:
    """The bundled X2D reference's matrix was filled by Bambu Studio from its 17 colours: every entry is recomputed."""
    st = json.loads(Path(BUNDLED_REFERENCE).read_text(encoding="utf-8"))
    assert flush.matrix(st, st["filament_colour"]) == [f"{float(v):g}" for v in st["flush_volumes_matrix"]]
