"""By-layer prints joined into one job (pokefit/splice.py)."""
from __future__ import annotations

import hashlib
import re
import zipfile
from pathlib import Path

import pytest

from pokefit import splice as sp

_HEAD = """; HEADER_BLOCK_START
; total layer number: 2
; model printing time: 0h 1m 0s; total estimated time: 0h 1m 0s
; HEADER_BLOCK_END
; CONFIG_BLOCK_START
; CONFIG_BLOCK_END
; EXECUTABLE_BLOCK_START
M73 P0 R1
"""
_START_B = """;===== first homing start =====
G28
;===== prepare print temperature and material ==========
M620.10 A0 F500 H0.4 T240 P220 S1
M620 S4A H1 B
T4 H1
;===== prepare print temperature and material ==========
;===== bed leveling ==================================
G29 A1
;============switch again==================
  G91
  G1 Z6 F1200
  G90
  M620 S4A H1 B
  T4 H1
  M621 S4A B
;============switch again==================
;===== nozzle load line ===============================
  G0 X100 Y0 F24000
  G130 O0 X100 Y-0.2 Z0.6 F4 L40 E12 D4
  G1 Z1
;===== noozle load line end ===========================
M620.6 I4 H1 W1 ;enable ams air printing detect
"""


def _piece(x: float, start: str = "") -> str:
    return (_HEAD + start + """; MACHINE_START_GCODE_END
M639 AQAAAAAAAAA=
G1 Z.6 F60000
; CHANGE_LAYER
; Z_HEIGHT: 0.2
M73 L1
G1 Z1 F60000
; OBJECT_ID: 100
; start printing object, unique label id: 100
M624 AQAAAAAAAAA=
""" + f"G1 X{x} Y10 F60000\nG1 Z.2\nG1 X{x + 2} Y10 E1\n" + """; stop printing object, unique label id: 100
; CHANGE_LAYER
; Z_HEIGHT: 0.4
M73 L2
M73 P50 R0
""" + f"G1 X{x} Y12 E1\n" + """; MACHINE_END_GCODE_START
G1 Z50 ; end of piece
; EXECUTABLE_BLOCK_END
""")


def test_splice_joins_a_then_b_without_b_homing_or_a_end() -> None:
    a, b = _piece(10.0), _piece(150.0, _START_B)
    j = sp.splice(a, b, 600.0, 300.0)
    g = j.gcode
    assert j.layers == 4 and j.safe_z == pytest.approx(0.4 + sp.SAFE_LIFT)
    assert "; total layer number: 4" in g
    assert g.count("G1 Z50 ; end of piece") == 1                  # only B's end G-code
    assert "G28" not in g and "G29 A1" not in g                    # B's homing and levelling are not run
    assert "T4 H1" in g and "G130 O0" in g                         # B's material load and load line are
    # B's objects follow A's: label 101, mask bit 1, layers 3 and 4.
    assert "unique label id: 101" in g and "M624 AgAAAAAAAAA=" in g and "M639 AgAAAAAAAAA=" in g
    assert "M73 L3" in g and "M73 L4" in g
    # B starts over the finished piece and goes to its first point at the safe height.
    lines = g.splitlines()
    i = next(k for k, ln in enumerate(lines) if "pokefit splice: to piece 2" in ln)
    assert lines[i].startswith("G1 X150.0 Y10") and lines[i - 1].startswith("G1 Z5.4")
    # Progress over the whole job: A's 50 % is a third of it, B's is two thirds plus half of B.
    assert "M73 P33 R5" in g and "M73 P83 R0" in g
    assert sp.check(g, sp.extent(a), 0.4, 60.0) == []


def test_check_finds_a_low_travel_past_the_finished_piece() -> None:
    a, b = _piece(10.0), _piece(150.0, _START_B)
    g = sp.splice(a, b, 600.0, 300.0).gcode
    # Undo the safe travel: B's first layer then drops to Z 1 at the load line and crosses the bed low.
    low = "\n".join(ln for ln in g.splitlines() if "pokefit splice: to piece 2" not in ln)
    assert sp.check(low, (10.0, 10.0, 60.0, 12.0), 5.0, 60.0)         # a finished piece 5 mm tall
    # A piece B too close to A.
    near = sp.splice(a, _piece(40.0, _START_B), 600.0, 300.0).gcode
    assert sp.check(near, sp.extent(a), 0.4, 60.0)


def test_extent_reads_tower_moves_without_both_axes() -> None:
    g = "G1 X10 Y10 F60000\nG1  X20 Y10  E1.2 F3000\nG1  Y30  E1.1\nG1 X50 Y50 F600\nG1 E-.8 F1800\n"
    assert sp.extent(g) == (20.0, 10.0, 20.0, 30.0)


def test_slice_info_and_print_file_are_summed(tmp_path: Path) -> None:
    info = ('<config><plate><metadata key="prediction" value="{p}"/><metadata key="weight" value="{w}"/>'
            '<object identify_id="100" name="{n}" skipped="false" />'
            '<filament id="1" type="PLA" used_m="{m}" used_g="{g}" group_id="0"/></plate></config>')
    a_info = info.format(p=600, w="2.00", n="A", m="1.00", g="3.00")
    b_info = info.format(p=300, w="1.50", n="B", m="0.50", g="1.50")
    merged = sp.merge_slice_info(a_info, b_info, 1)
    assert 'key="prediction" value="900"' in merged and 'key="weight" value="3.50"' in merged
    assert 'used_m="1.50" used_g="4.50"' in merged
    assert '<object identify_id="101" name="B"' in merged
    files = []
    for name, inf in (("a", a_info), ("b", b_info)):
        f = tmp_path / f"{name}.gcode.3mf"
        with zipfile.ZipFile(f, "w") as z:
            z.writestr("Metadata/plate_1.gcode", "old\n")
            z.writestr("Metadata/plate_1.gcode.md5", "X")
            z.writestr("Metadata/slice_info.config", inf)
        files.append(f)
    dst = tmp_path / "joined.gcode.3mf"
    sp.rewrite_file(files[0], files[1], dst, "joined\n", 1)
    with zipfile.ZipFile(dst) as z:
        assert z.read("Metadata/plate_1.gcode") == b"joined\n"
        assert z.read("Metadata/plate_1.gcode.md5").decode() == hashlib.md5(b"joined\n").hexdigest().upper()
        assert b'value="900"' in z.read("Metadata/slice_info.config")


def test_a_gcode_without_markers_is_refused() -> None:
    with pytest.raises(ValueError, match="markers"):
        sp.cut("G1 X0 Y0\n")
    with pytest.raises(ValueError, match="load line"):
        sp.load_sequence([";===== prepare print temperature and material", "M620.10 A0"])


def test_filaments_only_b_prints_are_listed_in_the_joined_slice_info() -> None:
    a = ('<config>\n  <plate>\n    <metadata key="prediction" value="600"/>\n'
         '    <filament id="2" type="PLA" color="#057748" used_m="1.00" used_g="3.00"/>\n'
         '    <filament id="4" type="PLA" color="#E9D0BF" used_m="2.00" used_g="6.00"/>\n'
         '    <object identify_id="100" name="body" skipped="false" />\n  </plate>\n</config>\n')
    b = ('<config>\n  <plate>\n    <metadata key="prediction" value="300"/>\n'
         '    <filament id="1" type="PLA" color="#F72323" used_m="0.50" used_g="1.50"/>\n'
         '    <filament id="4" type="PLA" color="#E9D0BF" used_m="0.10" used_g="0.30"/>\n'
         '    <filament id="5" type="PLA" color="#F4EE2A" used_m="0.40" used_g="1.20"/>\n'
         '    <object identify_id="100" name="flame" skipped="false" />\n  </plate>\n</config>\n')
    merged = sp.merge_slice_info(a, b, 4)
    ids = [int(m) for m in re.findall(r'<filament id="(\d+)"', merged)]
    assert ids == [1, 2, 4, 5]                               # every filament the job prints, in order, once
    assert 'id="4" type="PLA" color="#E9D0BF" used_m="2.10" used_g="6.30"' in merged
    assert '<filament id="1" type="PLA" color="#F72323" used_m="0.50"' in merged
    assert '<object identify_id="104" name="flame"' in merged


def test_three_pieces_follow_each_other_and_keep_off_every_finished_one() -> None:
    a, b, c = _piece(10.0), _piece(80.0, _START_B), _piece(150.0, _START_B)
    j = sp.splice_all([a, b, c], [600.0, 300.0, 300.0], [2, 2, 2])
    g = j.gcode
    assert j.layers == 6 and j.tops == [0.4, 0.4, 0.4]
    assert g.count("G1 Z50 ; end of piece") == 1 and g.count("G130 O0") == 2     # two loads, one end
    # Labels and masks after 2 and then 4 objects; layers numbered on.
    assert "unique label id: 102" in g and "unique label id: 104" in g
    assert "M624 BAAAAAAAAAA=" in g and "M624 EAAAAAAAAAA=" in g
    assert "M73 L5" in g and "M73 L6" in g
    assert "pokefit splice: to piece 2" in g and "pokefit splice: to piece 3" in g
    # Progress: piece 3's half way is (600 + 300 + 150) / 1200.
    assert "M73 P88 R0" in g
    boxes = [(sp.extent(a), 0.4), (sp.extent(b), 0.4)]
    assert sp.check_all(g, boxes, 70.0) != []                 # piece 3 comes down 68 mm from piece 2
    assert sp.check_all(g, boxes, 30.0) == []
    with pytest.raises(ValueError, match="two or more"):
        sp.splice_all([a], [600.0])


def test_rewrite_files_sums_every_piece(tmp_path: Path) -> None:
    info = ('<config><plate><metadata key="prediction" value="{p}"/><metadata key="weight" value="1.00"/>'
            '<object identify_id="100" name="{n}" skipped="false" />'
            '<filament id="1" type="PLA" used_m="1.00" used_g="1.00" group_id="0"/></plate></config>')
    files = []
    for name, p in (("a", 600), ("b", 300), ("c", 100)):
        f = tmp_path / f"{name}.gcode.3mf"
        with zipfile.ZipFile(f, "w") as z:
            z.writestr("Metadata/plate_1.gcode", "old\n")
            z.writestr("Metadata/plate_1.gcode.md5", "X")
            z.writestr("Metadata/slice_info.config", info.format(p=p, n=name))
        files.append(f)
    dst = tmp_path / "joined.gcode.3mf"
    sp.rewrite_files(files, dst, "joined\n", [1, 1, 1])
    with zipfile.ZipFile(dst) as z:
        merged = z.read("Metadata/slice_info.config").decode()
    assert 'value="1000"' in merged and 'key="weight" value="3.00"' in merged and 'used_g="3.00"' in merged
    assert '<object identify_id="101" name="b"' in merged and '<object identify_id="102" name="c"' in merged


def test_shortfall_counts_travels_below_a_finished_top_and_ignores_high_ones() -> None:
    box = (0.0, 0.0, 20.0, 20.0)
    body = ["G90", "G1 Z0.2", "G1 X100 Y10 E1", "G1 X70 Y10", "G1 Z30", "G1 X25 Y10", "; a comment"]
    # The travel to x 70 at z 0.2 comes 50 mm from the box; the one to x 25 is above the box's top (10).
    assert sp.shortfall(body, [(box, 10.0)], 60.0) == pytest.approx(10.0)
    assert sp.shortfall(body, [(box, 10.0)], 40.0) == 0.0
    assert sp.shortfall(body, [], 60.0) == 0.0
