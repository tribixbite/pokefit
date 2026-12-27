"""One analysis pipeline shared by the CLI and the web server.

Frames:
  * figure frame — final print mm, XY centred on the figure's footprint
    bounding box, z = 0 on the bed. Pockets, check highlights and exported
    meshes use it.
  * ball frame — z = 0 at the ball centre, ball axis at XY 0. The figure frame
    sits in it at (offset_x, offset_y, cavity.floor_z).
"""
from __future__ import annotations

import hashlib
import functools
import itertools
import json
import logging
import math
import re
import sys
import time
import uuid
import zipfile
from collections import Counter
from collections.abc import Collection, Iterator, Sequence
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any

import numpy as np
import trimesh
from shapely.geometry import Polygon
from shapely.ops import unary_union

from .ball import SEAT_MARGIN, Ball, Cavity, load_ball
from .checks import (bed_contact_check, merged, islands_check, mesh_checks, overhang_check, printable_solid,
                     self_intersections, supports_verdict, thickness_check)
from .conform import (DEFAULT_FILL, DEFAULT_MAX_DEPTH, FILL_CELL, FILL_NAME, FILL_OVERLAP, ConformInfo, ConformSpec,
                      Shaped, base_fill, conform_fill, conform_shape, disc_region, without)
from .strengthen import Local, StrengthenInfo, Thickening, thicken, with_shells
from .flexi import CLEARANCE as FLEXI_CLEARANCE, WALL as FLEXI_WALL, WALL_MAX as FLEXI_WALL_MAX, JointResult, clear_joints, keep_out, rigid
from .colorize import (BOUNDED, MAX_PATH, MIRROR_MAX_ERROR, WAND_ANGLES, PaintOp, PaintState, TopologyCache,
                       PaintReplay, apply_paint, centroid_trees, colour_pieces, op_faces, pick_face, region_colours)
from .fit import FLOOR_MAX, HullPoints, annulus_margin, best_floor, best_offset, check_fit, max_scale, prepare_points
from .magnets import (HeightField, Pocket, PocketMap, PocketSpec, choose_pockets, cut_pockets, find_feet,
                      height_field, pocket_map, pockets_cut_cached, required_steel, seat_pockets, validate_pockets)
from .joinpieces import Feature, Joint, find_joint
from .model3mf import (PRINT_TURN, FigureObject, Part, PlateObject, Project, digest, front_wipe_tower, parts_digest,
                       plate_centre, plate_size, read_project, remesh_part, world_parts, write_objects, write_project)
from .gltf import MAX_DETAILS, MAX_PICK
from .paint import attr_paint, distinct_attrs, encode_tree, leaves, parse_tree, remap_states
from .presets import PresetLibrary, PresetNote, ams_filaments
from .printer import AmsSlot
from .remap import NEW_SLOT_DELTA_E, SlotMatch, delta_e, match_slots, remap_parts, used_filaments
from .report import Check, Status, worst
from . import toolchange as tc
from .printpose import (Candidate, PoseModel, PrintPose, SearchProgress, StepBudget, angle_between_turns, choose as choose_pose,
                        normal_turn, pose_name, rotation as turn_matrix, search as pose_search_gen, turn_for_up,
                        turned)
from .shell import flat_spot, from_manifold, to_manifold
from .repair import repaired
from .stlcolour import write_coloured_stl
from .slicer import (UNPRIMED_WARNING, SliceResult, adapt_settings, default_slot, find_exe as find_slicer,
                     grid_positions, reference_settings, resize_filaments, slice_3mf)
from . import seqprint
from .reshape import apply_limbs, find_limb, find_limb_at, limb_ops
from .steel import CATALOGUE, DEFAULT_STEEL, Steel, get_steel

ROOT = Path(__file__).resolve().parent.parent
# The ball's derived measurements (radii, ring profile) ship with the package; the
# model itself (MakerWorld #2045372) is third-party and only needed locally for
# the steel seat shell export.
BUNDLED_BALL = Path(__file__).resolve().parent / "profiles" / "ball_functional_pokeball.json"
BALL_MODEL = ROOT / "pokeball.3mf"
DEFAULT_BALL = BUNDLED_BALL
# The user's own printer/process/filament settings: their printed-shells project
# if present, else the copy of its settings bundled with the package.
BUNDLED_REFERENCE = Path(__file__).resolve().parent / "profiles" / "x2d_petg_printed_ball_shells.json"
DEFAULT_REFERENCE = ROOT / "pokeball60goodPrinted.3mf" if (ROOT / "pokeball60goodPrinted.3mf").exists() else BUNDLED_REFERENCE
# The process figures print with by default (`figure_process`): Bambu's own "0.20mm Standard @BBL X2D" (written by
# scripts/figure_process.py). The reference project is a ball-shell project; its process (bundled copy: 0.16 mm
# layers, a 0.2 mm outer wall printed first) starved a 22 mm figure's walls after each nozzle switch.
FIGURE_PROCESS = Path(__file__).resolve().parent / "profiles" / "x2d_figure_process.json"
PROJECT_PROCESS = "project"       # `Params.process`: the reference project's own process, not the figure process
CACHE_DIR = ROOT / ".pokefit_cache"
SHELL_DISK = 8.0      # outer flat disk of the steel seat shell, final mm
_HEX = re.compile(r"#[0-9A-Fa-f]{6}")
SHAPE_CACHE = 4             # fit / underside / printability results kept per session (recent shapes)
# Params that change only colours, never the figure's shape, fit or pockets: editing them reuses those results.
JOIN_AUTO_MAX = 4      # files with at most this many objects join fitting pieces unless told not to (Params.join)
# mm a side a peg printed apart is narrowed by (print size), for a socket printed with its axis upright, plus
# JOIN_PEG_TILT x sin(the socket's tilt on the bed): a tilted socket's walls step at every layer and its upper wall
# overhangs and sags. Until 2026-12-20 the narrowing pivoted about the peg as found on the file, not as moved by the
# pipeline (`_refit_peg`), so the Cyndaquil's pegs were narrowed far less than set: 0.12 a side gave about
# 8.42 x 8.50 mm of 8.54 x 8.50 (fitted the body printed upright on its own, 2026-12-18; needed cutting for the body
# tipped 50°), 0.28 gave 8.25 x 8.49 (too tight in the body printed upright with a pillar, 2026-12-20). These values
# give that 59°-tilted socket 0.20 (8.1 mm, the user's "very slightly smaller"). Estimates, to correct from the
# next fit.
JOIN_PEG_CLEARANCE = 0.10
JOIN_PEG_TILT = 0.12
POSE_MODELS_KEPT = 4        # pose models a session keeps (a plate of pieces + each piece alone: `_one_plate_note`)
ALL_PIECES = -1             # `Params.print_piece`: every piece of a figure printed apart on one plate, one print
BY_OBJECT = "by object"     # Params.one_plate: each piece in turn, primed on its own pillar (seqprint.py)
BY_LAYER = "by layer"       # Params.one_plate: all pieces layer by layer round one prime tower
SPLICED = "spliced"         # Params.one_plate: each piece in turn round its own prime tower, the slices joined
TOWER_GAP = 8.0             # mm between a piece and its own prime tower behind it (spliced plates)
# Slices of one spliced piece moved further along the row before giving up (`_slice_spliced`).
SHIFT_TRIES = 3
# mm added to the extruder clearance between spliced pieces: their supports, brims and the towers' brims reach past
# the models (the tipped Cyndaquil body's supports 3 mm: 59 mm between printed extents at a 62 mm model gap).
SPLICE_MARGIN = 10.0
PIECE_GAP = 8.0             # mm between pieces printed apart on one plate
PLATE_EDGE = 8.0      # mm kept clear at each end of a row of pieces (`_row_positions`), whatever their gap
JOIN_PEG_TAPER = (0.45, 0.05)   # mm below the peg's shoulder where the narrowing starts to ease off / is gone
JOIN_PEG_EDGE = 0.05        # mm outside the peg's rectangle still counted as its wall
PEG_REFIT_REACH = 1.5       # mm past the expected peg's corner still re-measured as the peg (`_refit_peg`)
PEG_REFIT_TOL = 1.5         # mm a re-measured centre / half side may differ from the expected one
COLOUR_ONLY = frozenset({"slot", "settings_source", "process", "filament_map", "colours", "paint", "colour_map",
                         "join_apart", "print_piece", "print_turn",
                         "paint_depth", "core_filament", "simplify_auto",
                         "texture_colours", "texture_details", "despeckle",
                         "supports", "layer_height", "wall_loops", "infill", "brim", "bed_type", "nozzles"})
SUPPORT_MODES = ("auto", "plate", "off")
from .projectsync import BED_TYPES, compare as project_vs_printer  # noqa: E402


def _whole(v: Any, name: str, lo: int, hi: int) -> int:
    """`v` as a whole number in lo..hi; refuses 2.7, true and "3" alike (a client bug, not a setting)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != int(v) or not lo <= v <= hi:
        raise ValueError(f"{name} must be a whole number {lo}..{hi}")
    return int(v)
BRIM_TYPES = ("auto_brim", "outer_only", "no_brim")
FIGURE_WALLS = 3        # default `Params.wall_loops` for a figure (the user prints figures with 2; one more as a shell)
FIGURE_INFILL = 15      # default `Params.infill` (%): the user's figure infill
LAYER_HEIGHTS = (0.08, 0.28)   # mm: Bambu's range for a 0.4 mm nozzle
LINE_MARGIN = 0.02             # mm a line widened for a tall layer stays wider than the layer
MIN_SCALE_FOR_MAGNETS = 0.6   # never shrink a figure below this fraction of its fit size for the magnets
DENSE_FACES = 300_000         # more triangles than this: suggest Simplify (`_dense_hint`) ...
AUTO_SIMPLIFY = 200_000       # ... or, with `Params.simplify_auto`, load it simplified to this many (`auto_simplify`)
SIMPLIFY_LOW = 0.07           # the UI's "Low" Simplify level (web/src/simplify.ts LEVELS), a share of the file
AUTO_FILLS = (4.0, 6.0)        # mm: deeper flat-base fills tried, in order, when no magnet pocket fits at the default
FILL_AREAS = ("steel", "all", "circle", "shape")
MAX_SHAPE_POINTS = 400        # points of a drawn fill outline
SHAPE_COLOUR = "#d9dde4"       # "Shape map" view: the figure's colour under its crease and relief shading
UNIT_STAMP = [0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0]   # a stamp shape for checking the other fields
PAD_MARGIN = 0.4              # mm a pocket's pad reaches past its walled disc


@dataclass
class Params:
    ball_scale: float = 0.6                      # print scale of the ball model (0.6 = the 60 % ball)
    ball_diameter: float | None = None           # inner diameter in mm; overrides ball_scale when set
    steel: str = DEFAULT_STEEL
    # Diameter of the flat floor filled into the bottom shell (the steel is glued on it), mm: None = the one that lets
    # this figure fit largest (`Session.floor`), 0 = just the steel's own seat. The exported shell is cut to match.
    floor_diameter: float | None = None
    clearance: float = 1.0
    figure_scale: float | None = None            # None = largest that fits
    # A height in mm to print at (when figure_scale is None): kept across files by the UI, so it is a height, not
    # a scale. Capped at the largest that fits (with the magnets on the steel), with a note.
    figure_height: float | None = None
    rotate_x: float = 0.0                        # degrees, any angle; applied X, then Y, then Z
    rotate_y: float = 0.0
    rotate_z: float = 0.0
    magnets: int = 2                             # number of magnet pockets, 0–3
    pockets: list[dict[str, float]] | None = None  # None = automatic; figure frame, final mm (x, y)
    pocket_diameter: float = 4.18
    pocket_depth: float = 2.20
    pocket_wall: float = 0.8
    pocket_ceiling: float = 0.6
    pocket_grip: float = 1.2                     # min. pocket height surrounded by wall (sloped undersides)
    pocket_max_seat: float = 2.0                 # raised, auto placement: highest pocket opening above the steel
    pocket_seat: str = "steel"                  # "steel": openings on the steel disc; "raised": into floating parts
    object_id: str | None = None
    # Pieces of the file plugged into the figure (joinpieces.py: a peg seated in its socket), printed as ONE piece.
    # None = every piece found to fit (files of up to JOIN_AUTO_MAX objects); [] = none; else these object ids.
    join: list[str] | None = None
    # A joined figure printed as its pieces (`print_piece`): fitted, cut and painted as joined, a moved piece stood on
    # its peg (narrowed `peg_clearance` a side). Plug it in after printing.
    join_apart: bool = False
    # A peg printed apart: `peg_extra` mm a side narrowed on top of `peg_clearance`, and its corners (along the peg's
    # axis) rounded to `peg_round` mm radius: a printed socket's inside corners come out rounded, and a square peg
    # that clears the walls still jammed on them (the Cyndaquil's flame, 2026-12-20). 0 = as before.
    peg_extra: float = 0.0
    peg_round: float = 0.0
    # Printed apart: ALL_PIECES (-1, the default) = every piece on one plate in ONE print (the base takes the print
    # pose, each other piece stands on its peg); else which piece this print is alone (0 = the base, the piece with
    # the socket; then each piece plugged into it, `Report.object.pieces`).
    print_piece: int = ALL_PIECES
    # One plate of pieces: BY_OBJECT (default) = each piece finished before the next, spaced for the extruder and
    # primed on a pillar of its own (seqprint.py: Bambu prints no prime tower by object), so the plate takes about
    # as long as the pieces printed one at a time; BY_LAYER = all pieces layer by layer round one prime tower (their
    # colours share layers: the Cyndaquil 297 min against 145 + pillars); SPLICED = each piece in turn by layer
    # round its own prime tower, the pieces' slices joined into one job (splice.py; printed 2026-12-20).
    one_plate: str = BY_OBJECT
    # Copies of the figure on the plate (the print file only; analysis, pose and estimates are for one). A plate of
    # pieces (`ALL_PIECES`) stands each piece's copies in a grid where that piece alone would stand: SPLICED = all
    # copies of the first piece round its tower, then all of the next (4 Cyndaquil bodies, then 4 flames); BY_LAYER
    # = every copy round one tower. BY_OBJECT cannot (every copy would need the extruder's clearance): ValueError.
    copies: int = 1
    # How the print lies on the bed (printpose.py), not how the figure stands in the ball: None = turned so fewer
    # layers mix colours when that pays (`printpose.choose`), else [rx, ry, rz] degrees ([0, 0, 0] = upright).
    print_turn: list[float] | None = None
    slot: int | None = None                      # reference filament slot for slicing/export
    settings_source: str = "reference"           # "reference" (user's printer) or "original"
    # The process: None = the figure process (`figure_process`) when it fits the project's printer, else the
    # project's own; PROJECT_PROCESS = the project's own; else an imported process preset's name.
    process: str | None = None
    # Import file: figure filament -> slot of the user's project (1-based; JSON keys are strings).
    filament_map: dict[str, int] | None = None
    # Colorize: the filament colours (index 0 = filament 1; None = the file's) and paint operations
    # (colorize.PaintOp dicts, applied in order).
    colours: list[str] | None = None
    paint: list[dict[str, Any]] | None = None
    # Colours removed from the palette: the file's own filament n (its paint, part and object filaments; for a glTF,
    # at the chosen count) prints as filament colour_map[n - 1]. Applied before `paint`, whose steps use the new
    # numbers. None = as in the file.
    colour_map: list[int] | None = None
    # glTF colour (texture, vertex colours, materials): how many filaments to reduce it to
    # (None = automatic, see gltf.py). Ignored for other files.
    texture_colours: int | None = None
    # ... plus up to this many "detail" filaments: small features that contrast most with the colour they would
    # merge into (black pupils on a cream head) keep their own (gltf.TextureColours._details). 0..MAX_DETAILS.
    texture_details: int = 0
    # Conform to the ball's floor (conform.py): bend legs/tails that reach past the steel up along the
    # sphere (None = automatic, 0 = off, else strength 0..1) and make the base flat over a disc of
    # `flat_base` mm (None = the steel's diameter, 0 = off): press it by at most `flat_depth` mm,
    # then fill gaps up to `flat_fill` mm under the figure with a solid "flat base" part.
    # All OFF by default (2026-12-20, the user: "anything that modifies the model should not do so silently"; a
    # Cyndaquil body sliced with them on came out 0.9 mm lower with its flame socket pinched): the report offers them
    # (`_more_room`, "Shape the base" in the UI) at DEFAULT_MAX_DEPTH / DEFAULT_FILL.
    bend: float | None = 0.0
    flat_base: float | None = None
    flat_depth: float = 0.0
    flat_fill: float = 0.0
    # The flat base's fill over a circle the user places instead of round the steel: {x, y, d} in the figure
    # frame at scale 1 (file mm, like the figure itself, so it stays put under the figure at any size). Inside
    # it every gap under the figure up to `flat_fill` is filled, connected or not (None = automatic).
    fill_circle: dict[str, float] | None = None
    # Where gaps are filled: "steel" (round the steel disc, joined to where the figure stands), "all" (every part
    # hovering up to `flat_fill` above the bed, anywhere under the figure), "circle" (`fill_circle`) or "shape"
    # (`fill_shape`: an outline the user drew, [[x, y], ...] in the same frame as `fill_circle`).
    fill_area: str = "steel"
    fill_shape: list[list[float]] | None = None
    # Strengthen thin parts (strengthen.py): thin features get this minimum thickness in mm where they join the
    # figure, tapering toward their tips (0 = off). Measured at `figure_height` if set, else the largest size.
    strengthen: float = 0.0
    # Single features thickened to their own minimum (with `strengthen` for the rest, or alone): [{"part": i,
    # "face": f, "mm": t, "root": r}] = the thin feature holding triangle f of `base_parts`' part i gets t mm where it
    # joins, on the far side of triangle r (where it would break; -1 = anywhere) (strengthen.Local). The UI's
    # weak-points list (`weak_points`, joints.py) fills it. None / [] = none.
    strengthen_at: list[dict[str, Any]] | None = None
    # How far painted colours reach into the figure, in mm (Bambu `mmu_segmented_region_max_width`; deeper is
    # the object's own filament). None = the project's value (0 there = unlimited: paint fills inward until it
    # meets other paint). The inside (`core_filament`) is on every layer: an inside colour missing from a layer's
    # surface costs a change there (Charmander, 1.6 mm: 118 changes with its red inside, 58 with orange = as deep).
    paint_depth: float | None = None
    # Print settings for the slice (`print_overrides`; None = the reference project's own). `supports`: "auto"
    # (Bambu adds supports only where the figure needs them), "plate" (the same, but only standing on the build
    # plate) or "off". `infill` is the sparse infill density in %, `brim` Bambu's `brim_type`: none by default, not
    # the project's (the user's X2D project and MakerWorld files carry Bambu's "auto", which put a brim round the
    # Mew's small flat base that had to be trimmed off; the figure stands on its magnet base). None = the project's.
    # Walls and infill: a light figure by default (FIGURE_WALLS / FIGURE_INFILL), not the project's. The user's X2D
    # project prints "0.20mm Standard @BBL X2D" at 100 % infill: a 31 mm Jigglypuff took 26.6 g of pink where 15 %
    # infill and an extra wall over the user's usual 2 hold the shape; `reinforce` prints the thin parts solid.
    supports: str = "auto"
    layer_height: float | None = None
    wall_loops: int | None = FIGURE_WALLS
    infill: int | None = FIGURE_INFILL
    brim: str | None = "no_brim"
    # The build plate the print is sliced for (Bambu `curr_bed_type`, projectsync.BED_TYPES; None = the project's).
    bed_type: str | None = None
    # The nozzle each filament prints with on a two-nozzle printer (index 0 = filament 1; 1 = left, 2 = right):
    # Bambu's "Manual" filament grouping. None = Bambu chooses ("Auto For Flush": fewest swaps and purge). With the
    # printer's track switch any AMS spool reaches either nozzle; without it beambam refuses a spool that cannot.
    nozzles: list[int] | None = None
    # The filament the inside prints in, past `paint_depth` (a palette number, as paint steps use; None = the
    # object's own). The surface keeps its colours (`cored`): a figure whose thin parts change colour can keep one
    # filament running through them (Charmander's red flame on an orange tail: the neck switched from orange to red
    # on one layer and snapped there). Only seen with a paint depth: unlimited paint fills the inside itself.
    core_filament: int | None = None
    # Simplify dense meshes when the file loads (simplify.py; None = as in the file): to about this many triangles
    # (>= 1,000), or to this share of the file's triangles (0 < x < 1: the UI's low / medium / high levels).
    # The shape moves by at most 0.1 % of the figure's size; fewer triangles make every later step faster.
    simplify: float | None = None
    # Opening a file: a figure of more than DENSE_FACES triangles, with `simplify` unset, loads simplified to
    # AUTO_SIMPLIFY (`auto_simplify`; the UI then shows that setting, and Off keeps every triangle).
    simplify_auto: bool = True
    # Limbs resized or bent (reshape.py `LimbOp` dicts: part, face, angle, scale, bend, swing), applied in order to
    # the figure as rotated, before the floor is chosen and the conform step runs. None / [] = as in the file.
    limbs: list[dict[str, Any]] | None = None
    # Painted patches smaller than this (mm² at the print size) take the colour around them: a stray dab costs a
    # filament change on every layer it spans (colorize.Topology.specks). 0 = keep every patch.
    despeckle: float = 0.5
    # Print weak features solid (joints.reinforcements): the export gets Bambu modifier volumes over every thin feature
    # graded C or worse (more walls, 100 % infill inside). The shape is unchanged. On by default: the default infill is
    # light (`infill`), so thin features would otherwise print with a sparse core.
    reinforce: bool = True
    # Flexi figures (flexi.py): every print-in-place joint between a flexible link and its neighbours is opened to at
    # least this many mm at the print size (scaling down shrinks the designer's clearance and the links fuse).
    # 0 = leave the joints as scaled.
    flexi_gap: float = FLEXI_CLEARANCE
    # Links thinner than this (mm at the print size) are thickened towards it before the joints are opened: shrinking
    # a figure thins its links. 0 = do not thicken.
    flexi_wall: float = FLEXI_WALL

    @property
    def strengthens(self) -> bool:
        """Whether thin parts are thickened at all (everywhere, or single features)."""
        return self.strengthen > 0 or bool(self.strengthen_at)

    def local_strengthen(self) -> list[Local]:
        return [Local(q["part"], q["face"], q["mm"], q.get("root", -1), q.get("probe", 0.0))
                for q in self.strengthen_at or []]

    def __post_init__(self) -> None:
        # Older clients send magnets as a switch: on = the default two pockets.
        if isinstance(self.magnets, bool):
            self.magnets = 2 if self.magnets else 0
        self.magnets = max(0, min(3, int(self.magnets)))
        # Before steel discs (2026-11-04) the steel was always a washer: the old names still mean the same.
        if self.pocket_seat == "washer":
            self.pocket_seat = "steel"
        if self.fill_area == "washer":
            self.fill_area = "steel"
        if self.pocket_seat not in ("steel", "raised"):
            raise ValueError(f"pocket_seat must be 'steel' or 'raised', not {self.pocket_seat!r}")
        if self.colours is not None:
            if not self.colours or not all(isinstance(c, str) and _HEX.fullmatch(c) for c in self.colours):
                raise ValueError("colours must be a non-empty list of #RRGGBB strings")
            if len(self.colours) > 32:
                raise ValueError("at most 32 colours")
        for d in self.paint or []:
            PaintOp.from_dict(d)          # raises ValueError on a malformed operation
        if self.colour_map is not None:
            if not isinstance(self.colour_map, list) or len(self.colour_map) > 64:
                raise ValueError("colour_map must be a list of at most 64 filament numbers")
            self.colour_map = [int(n) for n in self.colour_map]
            if not all(1 <= n <= 64 for n in self.colour_map):
                raise ValueError("colour_map entries must be filament numbers 1-64")
        if self.texture_colours is not None:
            self.texture_colours = int(self.texture_colours)
            if not 1 <= self.texture_colours <= MAX_PICK:
                raise ValueError(f"texture_colours must be 1..{MAX_PICK}")
        self.texture_details = int(self.texture_details)
        if not 0 <= self.texture_details <= MAX_DETAILS:
            raise ValueError(f"texture_details must be 0..{MAX_DETAILS}")
        if self.bend is not None and not 0 <= float(self.bend) <= 1:
            raise ValueError("bend must be 0..1 (or null for automatic)")
        if self.limbs:
            self.limbs = [op.to_dict() for op in limb_ops(self.limbs)]
        if self.floor_diameter is not None and not 0 <= float(self.floor_diameter) <= 60:
            raise ValueError("floor_diameter must be 0..60 mm (or null for the best for the figure)")
        if self.flat_base is not None and not 0 <= float(self.flat_base) <= 60:
            raise ValueError("flat_base must be 0..60 mm (or null for the steel's diameter)")
        if not 0 <= float(self.flat_depth) <= 5:
            raise ValueError("flat_depth must be 0..5 mm")
        if not 0 <= float(self.flat_fill) <= 10:
            raise ValueError("flat_fill must be 0..10 mm")
        self.strengthen = float(self.strengthen)
        if not 0 <= self.strengthen <= 5:
            raise ValueError("strengthen must be 0..5 mm (0 = off)")
        if self.strengthen_at:
            at = [{"part": int(q["part"]), "face": int(q["face"]), "mm": round(float(q["mm"]), 3),
                   "root": int(q.get("root", -1)), **({"probe": float(q["probe"])} if q.get("probe") else {})}
                  for q in self.strengthen_at]
            if any(not 0 < q["mm"] <= 5 or q["part"] < 0 or q["face"] < 0 for q in at):
                raise ValueError("strengthen_at: each needs part >= 0, face >= 0 and 0 < mm <= 5")
            if any(not 1 <= q.get("probe", 3.0) <= 10 for q in at):
                raise ValueError("strengthen_at: probe must be 1..10 mm (the weak point's probe_mm)")
            self.strengthen_at = at
        if self.figure_height is not None:
            self.figure_height = float(self.figure_height)
            if not 1 <= self.figure_height <= 1000:
                raise ValueError("figure_height must be 1..1000 mm (or null for the largest that fits)")
        if self.fill_area not in FILL_AREAS:
            raise ValueError(f"fill_area must be one of {', '.join(FILL_AREAS)}, not {self.fill_area!r}")
        if self.fill_circle is not None and self.fill_area == "steel":
            self.fill_area = "circle"           # older clients: a circle alone meant "fill inside it"
        if self.fill_shape is not None:
            try:
                pts = [(float(x), float(y)) for x, y in self.fill_shape]
            except (TypeError, ValueError) as exc:
                raise ValueError("fill_shape must be a list of [x, y] points in mm") from exc
            if not 3 <= len(pts) <= MAX_SHAPE_POINTS or not np.isfinite(pts).all():
                raise ValueError(f"fill_shape needs 3..{MAX_SHAPE_POINTS} finite points")
            self.fill_shape = [[x, y] for x, y in pts]
        if self.fill_area == "shape" and self.fill_shape is None:
            raise ValueError("fill_area 'shape' needs fill_shape")
        if self.fill_circle is not None:
            try:
                self.fill_circle = {k: float(self.fill_circle[k]) for k in ("x", "y", "d")}
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError("fill_circle must be {x, y, d} in mm") from exc
            if not self.fill_circle["d"] > 0 or not all(np.isfinite(v) for v in self.fill_circle.values()):
                raise ValueError("fill_circle needs a diameter > 0")
        if self.print_turn is not None:
            # [rx, ry] (older pages, prefs and exports) or [rx, ry, rz] degrees, wrapped into (-180, 180].
            try:
                self.print_turn = list(normal_turn(list(self.print_turn)))
            except (TypeError, ValueError) as exc:
                raise ValueError("print_turn must be [rx, ry] or [rx, ry, rz] in degrees (finite numbers), or null "
                                 "for automatic") from exc
        if self.paint_depth is not None:
            self.paint_depth = float(self.paint_depth)
            if not 0 <= self.paint_depth <= 10:
                raise ValueError("paint_depth must be 0..10 mm (0 = unlimited, or null for the project's)")
        self._check_print_settings()
        if self.core_filament is not None:
            self.core_filament = int(self.core_filament)
            if not 1 <= self.core_filament <= 64:
                raise ValueError("core_filament must be a filament number 1-64 (or null for the object's)")
        self.flexi_gap = float(self.flexi_gap)
        if not 0 <= self.flexi_gap <= 2:
            raise ValueError("flexi_gap must be 0..2 mm (0 = leave the joints as scaled)")
        self.flexi_wall = float(self.flexi_wall)
        if not 0 <= self.flexi_wall <= FLEXI_WALL_MAX:
            raise ValueError(f"flexi_wall must be 0..{FLEXI_WALL_MAX:g} mm (0 = do not thicken the links; thicker "
                             "walls are not measured)")
        self.despeckle = float(self.despeckle)
        if not 0 <= self.despeckle <= 20:
            raise ValueError("despeckle must be 0..20 mm² (0 = off)")
        if self.simplify is not None:
            b = float(self.simplify)
            if 0 < b < 1:
                self.simplify = round(b, 4)               # a share of the file's triangles
            elif b in (0, 1):
                self.simplify = None                      # 0 % / 100 %: as in the file
            elif 1_000 <= b <= 10_000_000 and b == int(b):
                self.simplify = int(b)
            else:
                raise ValueError("simplify must be a share of the file's triangles (0..1), 1,000..10,000,000 "
                                 "triangles, or null for the file's own")

    def _check_print_settings(self) -> None:
        if self.supports is None:
            self.supports = "auto"                       # a client sending null means "as Bambu finds"
        if self.supports not in SUPPORT_MODES:
            raise ValueError(f"supports must be one of {', '.join(SUPPORT_MODES)}")
        if self.layer_height is not None:
            self.layer_height = round(float(self.layer_height), 3)
            if not LAYER_HEIGHTS[0] <= self.layer_height <= LAYER_HEIGHTS[1]:
                raise ValueError(f"layer_height must be {LAYER_HEIGHTS[0]}..{LAYER_HEIGHTS[1]} mm (0.4 mm nozzle)")
        if self.wall_loops is not None:
            self.wall_loops = _whole(self.wall_loops, "wall_loops", 1, 10)
        if self.infill is not None:
            self.infill = _whole(self.infill, "infill", 0, 100)
        if self.brim is not None and self.brim not in BRIM_TYPES:
            raise ValueError(f"brim must be one of {', '.join(BRIM_TYPES)} (or null for the project's)")
        if self.bed_type is not None and self.bed_type not in BED_TYPES:
            raise ValueError(f"bed_type must be one of {', '.join(BED_TYPES)} (or null for the project's)")
        if self.nozzles is not None:
            bad = ValueError("nozzles must be a list of 1 (left) / 2 (right), one per filament")
            if not isinstance(self.nozzles, (list, tuple)) or not 0 < len(self.nozzles) <= 64:
                raise bad
            if any(isinstance(n, bool) or n not in (1, 2) for n in self.nozzles):
                raise bad
            self.nozzles = [int(n) for n in self.nozzles]

    @property
    def paint_ops(self) -> list[PaintOp]:
        return [PaintOp.from_dict(d) for d in self.paint or []]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Params":
        if "washer" in d and "steel" not in d:
            d = {**d, "steel": d["washer"]}       # older clients and remembered settings
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**known)

    @property
    def spec(self) -> PocketSpec:
        # On the steel, the gap fill also pads each pocket: small gaps under its walled disc are filled, so the
        # magnet resting on the steel is walled from the steel up (`pocket_pads`).
        flush = self.pocket_seat == "steel"
        return PocketSpec(self.pocket_diameter, self.pocket_depth, self.pocket_wall, self.pocket_ceiling,
                          self.pocket_grip, self.pocket_max_seat, flush, float(self.flat_fill) if flush else 0.0)


@dataclass
class SpoolPlan:
    """What each figure filament prints from (`Session.spool_plan`)."""
    spools: list[AmsSlot]          # filament i+1 -> its AMS tray (0..15)
    guessed: list[int]             # filaments (1-based) no loaded spool was close to: a guess
    notes: list[str]               # material swaps and mixes the user should know of before printing


@dataclass
class Session:
    id: str
    project: Project
    work_dir: Path
    ball: Ball
    reference: dict | None
    presets: PresetLibrary | None = None        # Bambu presets the user imported (presets.py)
    simplify: float | None = None               # triangle budget `project` was loaded with (Params.simplify)
    # Filaments loaded in the user's printer (printer.py, via beambam): when set, the figure's colours are
    # matched to these slots instead of the reference project's.
    ams: list[AmsSlot] | None = None
    # ... and whether that printer has a Filament Track Switch (any spool to either nozzle).
    track_switch: bool = False
    input_checks: dict[str, list[Check]] = field(default_factory=dict)   # object id -> checks
    _frames: dict[tuple, list[Part]] = field(default_factory=dict)           # orientation + conform -> parts
    _oriented: dict[tuple, list[Part]] = field(default_factory=dict)         # orientation only
    _conform: dict[tuple, ConformInfo] = field(default_factory=dict)
    _strength: dict[tuple, StrengthenInfo] = field(default_factory=dict)       # same key -> strengthen.py result
    # Same key -> the conform step's parts before strengthen (the triangles paint steps name) and what strengthen adds
    # to them (`unit_parts` = the two united; paint is applied to the first, then united: `figure_parts`).
    _base: dict[tuple, list[Part]] = field(default_factory=dict)
    _thick: dict[tuple, Thickening] = field(default_factory=dict)
    _fills: dict[tuple, float] = field(default_factory=dict)                 # `_auto_fill` decisions
    _points: dict[tuple[str, float, float, float], HullPoints] = field(default_factory=dict)
    _fields: dict[tuple[str, float, float, float], HeightField] = field(default_factory=dict)  # unit-scale undersides
    # Auto-placement results per configuration (the figure-scale-independent search).
    _auto: dict[tuple, Any] = field(default_factory=dict)
    _topo: dict[str, TopologyCache] = field(default_factory=dict)       # object id -> colorize topology
    _painted: dict[tuple, list[Part]] = field(default_factory=dict)     # (orientation, paint) -> parts
    _replay: PaintReplay = field(default_factory=PaintReplay)          # paint after recent paint lists
    _mapped: dict[tuple, list[Part]] = field(default_factory=dict)      # (orientation, colour_map) -> parts
    _used: dict[str, list[int]] = field(default_factory=dict)   # object id -> filament numbers it uses
    _textured: dict[tuple, list[Part]] = field(default_factory=dict)    # (orientation, count) -> parts
    _settings: dict[tuple, dict] = field(default_factory=dict)          # (presets version, process) -> settings
    _tc_table: dict[tuple, list[dict[str, Any]]] = field(default_factory=dict)   # palette-size cost tables
    _poses: dict[tuple, tuple[PoseModel, PrintPose]] = field(default_factory=dict)   # print poses (`print_pose`)
    _pose_models: dict[tuple, PoseModel] = field(default_factory=dict)     # pose estimators (`pose_model`)
    _pose_final: tuple[str, list[Part]] | None = None   # parts the pose calls turn, per params (`_pose_final`)
    _searches: dict[str, tuple[Iterator[SearchProgress], PoseModel, StepBudget]] = field(default_factory=dict)
    _shortlist: tuple[PoseModel, list[Candidate]] | None = None   # the last finished search's poses
    _pose_digest: tuple[list[Part], bytes] | None = None   # `_paint_digest` of the parts `_pose_final` gave
    _pose_error: str | None = None                         # why the last `safe_pose` fell back to upright
    _pose_plate: tuple[str, list[dict[str, Any]]] | None = None   # `plate_layout` for the pose readout, per params
    _pose_current: PoseModel | None = None                 # the model of the newest pose call (stale searches)
    _auto_count: dict[tuple, int | None] = field(default_factory=dict)     # glTF auto palette size per setup
    _printing: dict[tuple, list[Check]] = field(default_factory=dict)      # geometry -> printability checks
    _solved: dict[str, tuple] = field(default_factory=dict)                # shape_key -> `_solve` result
    _undersides: dict[str, dict[str, Any]] = field(default_factory=dict)   # shape_key -> pocket editor data
    _preview: dict[str, Any] = field(default_factory=dict)                 # last `_preview_meshes` result
    _pads: dict[str, Part | None] = field(default_factory=dict)            # shape_key -> `pocket_pads` (unit scale)
    _pick_trees: dict[tuple, list[Any]] = field(default_factory=dict)      # figure frame -> `centroid_trees`
    _paint_scale: dict[tuple, float] = field(default_factory=dict)         # `paint_scale` per setup
    _floors: dict[tuple, float] = field(default_factory=dict)              # `floor` (auto) per setup
    _shaped: dict[tuple, list[Part]] = field(default_factory=dict)          # orientation + limbs -> parts
    _selfint: dict[str, list[Check]] = field(default_factory=dict)          # object id -> self-intersection checks
    _shapes: dict[tuple, Shaped] = field(default_factory=dict)              # conform step before its fill
    _keepout: dict[tuple, Any] = field(default_factory=dict)                # figure frame -> `flexi.keep_out`
    _joints: dict[tuple[str, str], Joint | None] = field(default_factory=dict)  # (object, piece) -> how it plugs in
    _joined: dict[tuple, "JoinedFigure"] = field(default_factory=dict)      # object + pieces -> the joined figure
    _orient_m: dict[tuple, np.ndarray] = field(default_factory=dict)        # orientation -> object world -> figure
    _import: dict[tuple, dict] = field(default_factory=dict)               # loaded spools -> `import_settings`

    def chosen(self, params: Params) -> FigureObject:
        """The object picked (`object_id`, else the file's largest), before any piece is joined to it."""
        return self.project.object(params.object_id) if params.object_id else self.project.default_object()

    def joints(self, params: Params) -> list[Joint]:
        """How the file's other pieces plug into the chosen object (`joinpieces.find_joint`), for the pieces
        `Params.join` asks for: all of them by default when the file has at most JOIN_AUTO_MAX objects (finding
        the joints reads every object's mesh)."""
        main = self.chosen(params)
        others = [o for o in self.project.objects if o.id != main.id]
        if params.join is not None:
            others = [o for o in others if o.id in params.join]
        elif len(self.project.objects) > JOIN_AUTO_MAX:
            others = []
        out: list[Joint] = []
        for o in others:
            key = (main.id, o.id)
            if key not in self._joints:
                self._joints[key] = find_joint(main.id, world_parts(main), o.id, world_parts(o))
            j = self._joints[key]
            if j is not None:
                out.append(j)
        return out

    def obj(self, params: Params) -> FigureObject:
        """The figure: the chosen object, with the pieces that plug into it joined (`joints`). The piece holding the
        socket stays where it is (a body, with a flame or a head plugged in): when the chosen object holds the peg,
        the socket's piece is the base and the chosen one moves."""
        joined = self.joined(params)
        return joined.obj if joined else self.chosen(params)

    def joined(self, params: Params) -> "JoinedFigure | None":
        """The chosen object with its pieces joined (`_joined_object`), None when nothing plugs into it."""
        main = self.chosen(params)
        joints = self.joints(params)
        if not joints:
            return None
        key = (main.id,) + tuple(j.piece for j in joints)
        if key not in self._joined:
            self._joined[key] = _joined_object(self.project, main, joints)
        return self._joined[key]

    def orientation(self, params: Params) -> np.ndarray:
        """4x4 from the object's world frame (`world_parts`) to the figure frame at scale 1: the rotation, centring
        and lift of `_oriented_parts` (not the reshape or conform steps, which move vertices)."""
        self._oriented_parts(params)
        return self._orient_m[self._orientation(params)]

    def flexible(self, params: Params) -> frozenset[int]:
        """Indices of the object's flexible parts (flexi.py). The same in every parts list made from the object's: the
        conform step and strengthen keep each part in its place and only append (the flat base, the pads)."""
        obj = self.obj(params)
        obj.parts                    # found as the parts are first read
        return frozenset(obj.flexi.parts) if obj.flexi is not None else frozenset()

    def keep_out(self, params: Params) -> Any:
        """Where pockets and the flat base must not reach (`flexi.keep_out`, unit-scale figure frame), or None."""
        flex = self.flexible(params)
        if not flex:
            return None
        key = self._figure_key(params)
        if key not in self._keepout:
            # The links as the conform step leaves them: in place (it only moves the rest), seen from above.
            self._keepout[key] = keep_out(self._shaped_parts(params), flex)
        return self._keepout[key]

    def use_simplify(self, target: float | None) -> None:
        """Load the file again simplified to `target` triangles (None = as in the file) if it was loaded with
        another budget. Every cached result belongs to the old triangles, so all are dropped (paint steps name
        triangles too: the UI clears them when this setting changes)."""
        if (target or None) == self.simplify:
            return
        self.project = read_project(self.project.path, target or None)
        self.simplify = target or None
        self.input_checks.clear()
        for f in fields(self):
            if f.name.startswith("_"):
                v = getattr(self, f.name)
                if hasattr(v, "clear"):
                    v.clear()
                else:                            # a single cached result (`_pose_final`, `_shortlist`)
                    setattr(self, f.name, None)

    def _orientation(self, params: Params) -> tuple[str, float, float, float]:
        """Object id and the three angles (degrees, mod 360)."""
        return (self.obj(params).id, round(params.rotate_x % 360, 6), round(params.rotate_y % 360, 6),
                round(params.rotate_z % 360, 6))

    def _key(self, params: Params) -> tuple:
        """Cache key of the figure-frame geometry: the orientation, plus what the conform step
        depends on when it is on (its settings, the ball size and the clearance; the steel only
        through the flat disc's diameter, see `unit_parts`)."""
        return self._spec_key(params, self.conform_spec(params))

    def _figure_key(self, params: Params) -> tuple:
        """The figure before the conform step: its orientation and the limbs reshaped."""
        okey = self._orientation(params)
        return okey + (json.dumps(params.limbs, sort_keys=True),) if params.limbs else okey

    def _spec_key(self, params: Params, spec: ConformSpec | None) -> tuple:
        on = params.strengthens
        strong = (round(params.strengthen, 3), params.figure_height if on else None,
                  round(self.ball_scale(params), 6) if on else None, params.clearance if on else None,
                  json.dumps(params.strengthen_at) if params.strengthen_at else None)
        if spec is None:
            return self._figure_key(params) + strong + (self._floor_key(params) if on else ())
        return self._figure_key(params) + (spec.bend, spec.flat_diameter, spec.max_depth, spec.fill,
                                             spec.fill_circle, spec.fill_shape, spec.fill_all,
                                             round(self.ball_scale(params), 6), params.clearance) + strong + \
            self._floor_key(params)

    def _floor_key(self, params: Params) -> tuple:
        """What of the floor the conform and strengthen steps see: its height and width."""
        c = self.cavity(params)
        return (round(c.seat_diameter, 3), round(c.steel.thickness, 4))

    def floor(self, params: Params, steel: Steel | None = None) -> float:
        """Diameter of the flat floor in the bottom shell: the one asked for (at least the steel's seat), else the
        one that lets the figure as loaded (rotated, before the conform step) fit largest (`fit.best_floor`).
        Decided on the unshaped figure, so the conform step can be designed against it."""
        st = steel or get_steel(params.steel)
        seat = st.od + SEAT_MARGIN
        if params.floor_diameter is not None:
            return max(seat, float(params.floor_diameter))
        key = (self._figure_key(params), round(self.ball_scale(params), 6), st.od, st.thickness, params.clearance)
        if key not in self._floors:
            raw = rigid(self._shaped_parts(params), self.flexible(params))
            hp = prepare_points(np.vstack([q.vertices for q in raw]))
            ball_s = self.ball_scale(params)
            d_max = max(seat, FLOOR_MAX * 2 * self.ball.r_inner * ball_s)
            d, _ = best_floor(hp, lambda d: Cavity(self.ball, ball_s, st, params.clearance, d), seat, d_max)
            self._floors[key] = d
        return self._floors[key]

    def cavity(self, params: Params, steel: Steel | None = None) -> Cavity:
        """The ball's cavity for these settings: its scale, the steel (`steel` overrides the setting's) on its floor
        (`floor`), the clearance."""
        st = steel or get_steel(params.steel)
        return Cavity(self.ball, self.ball_scale(params), st, params.clearance, self.floor(params, st))

    def conform_spec(self, params: Params) -> ConformSpec | None:
        """The conform step's settings, or None when bend and flat base are both off. The default flat-base
        fill is raised (`AUTO_FILLS`) when no magnet pocket fits under the figure with it (`_auto_fill`)."""
        flat = get_steel(params.steel).od if params.flat_base is None else float(params.flat_base)
        bend = None if params.bend is None else float(params.bend)
        area = params.fill_area
        circle = params.fill_circle if area == "circle" else None
        shape = tuple((float(x), float(y)) for x, y in params.fill_shape) if area == "shape" and params.fill_shape else None
        pressed = flat > 0 and params.flat_depth > 0
        filled = params.flat_fill > 0 and (flat > 0 or area != "steel")
        if bend == 0 and not pressed and not filled:
            return None
        spec = ConformSpec(bend, flat, float(params.flat_depth), float(params.flat_fill),
                           fill_circle=(circle["x"], circle["y"], circle["d"]) if circle else None,
                           fill_shape=shape, fill_all=area == "all")
        if spec.fill == DEFAULT_FILL and flat > 0 and params.magnets and params.pockets is None and area == "steel":
            spec = replace(spec, fill=self._auto_fill(params, spec))
        return spec

    def _auto_fill(self, params: Params, spec: ConformSpec) -> float:
        """The flat-base fill to use at the default setting: DEFAULT_FILL, or the first of AUTO_FILLS under
        which all `params.magnets` pockets fit at the largest size (a figure on four thin legs, like an Eevee,
        has room for none until the base fills the gap under its belly). When no fill holds them all, the
        first that holds the most (none: DEFAULT_FILL)."""
        key = self._spec_key(params, spec) + (params.spec, params.magnets)
        if key not in self._fills:
            self._fills[key] = spec.fill
            most = 0
            for fill in (spec.fill, *AUTO_FILLS):
                parts = self._conformed(params, replace(spec, fill=fill))
                cavity = self.cavity(params)
                free = max_scale(self._points[self._spec_key(params, replace(spec, fill=fill))], cavity)
                if free is None:
                    break
                fkey = self._spec_key(params, replace(spec, fill=fill))
                if fkey not in self._fields:     # the same underside `underside` needs later
                    self._fields[fkey] = self._underside_field(params, parts)
                field = self._fields[fkey]
                pspec = replace(params.spec, pad=fill) if params.spec.pad > 0 else params.spec   # pads fill as deep
                pockets, _ = choose_pockets(pocket_map(field.scaled(free.max_scale), pspec), pspec, params.magnets)
                if len(pockets) > most:          # a deeper fill only where it places more pockets
                    self._fills[key], most = fill, len(pockets)
                if most >= params.magnets:
                    break
        return self._fills[key]

    def pocket_spec(self, params: Params) -> PocketSpec:
        """`params.spec` with the pads filling as deep as the flat base does: the fill raised by `_auto_fill`
        (typed 2.5 mm, filled 6) pads the pockets 6 mm deep too, as a typed 6 does."""
        spec = params.spec
        cspec = self.conform_spec(params) if spec.pad > 0 else None
        return replace(spec, pad=cspec.fill) if cspec is not None and cspec.fill != spec.pad else spec

    def conform_info(self, params: Params) -> ConformInfo | None:
        self.unit_parts(params)
        return self._conform.get(self._key(params))

    def ball_scale(self, params: Params) -> float:
        """Print scale of the ball: from the inner diameter when one is given."""
        if params.ball_diameter:
            return float(params.ball_diameter) / (2 * self.ball.r_inner)
        return params.ball_scale

    def unit_parts(self, params: Params) -> list[Part]:
        """Figure-frame parts at scale 1 (rotated, XY-centred, on z = 0), thin parts strengthened: the shape that is
        fitted, cut and printed. Strengthen re-meshes what it thickens, so paint steps name `base_parts`' triangles."""
        return self._conformed(params, self.conform_spec(params))

    def base_parts(self, params: Params) -> list[Part]:
        """`unit_parts` before strengthen (the same parts when it is off): the triangles paint steps, taps, the
        topology and a glTF's colour name."""
        self.unit_parts(params)
        return self._base[self._key(params)]

    def _conformed(self, params: Params, spec: ConformSpec | None) -> list[Part]:
        """`unit_parts` with the conform step's settings given (cached under the same key)."""
        key = self._spec_key(params, spec)
        if key not in self._frames:
            parts = self._shaped_parts(params)
            flex = self.flexible(params)
            if spec is not None:
                # Designed against this setup's floor (its height and width: `_floor_key` is in the key).
                cavity = self.cavity(params)
                # Vertices move, faces keep their order: paint and texture colour carry over. The bend and press
                # do not depend on the fill settings: a fill edit (or `_auto_fill` trying deeper fills) re-fills.
                # A flexi's links are left as they are (bending or pressing one closes its joint): the step sees
                # the rest, and its flat base keeps off them.
                still = rigid(parts, flex)
                skey = self._spec_key(params, replace(spec, fill=0.0, fill_circle=None, fill_shape=None,
                                                      fill_all=False))
                if skey not in self._shapes:
                    if len(self._shapes) > 4:
                        self._shapes.clear()
                    self._shapes[skey] = conform_shape(still, cavity, spec)
                done, self._conform[key] = conform_fill(self._shapes[skey], spec, self.keep_out(params))
                parts = _with_links(parts, flex, done, still)
            self._base[key] = parts
            if params.strengthens:
                parts = self._strengthened(params, parts, key)
            self._frames[key] = parts
            # The fit sees the rigid parts only: a flexi's links curl or lie loose in the ball.
            self._points[key] = prepare_points(np.vstack([p.vertices for p in rigid(parts, flex)]))
        return self._frames[key]

    def _oriented_parts(self, params: Params) -> list[Part]:
        """The object's parts rotated, XY-centred and on z = 0, before the conform step (cached)."""
        okey = self._orientation(params)
        if okey not in self._oriented:
            parts = world_parts(self.obj(params))
            rot = (trimesh.transformations.rotation_matrix(np.radians(okey[3]), [0, 0, 1]) @
                   trimesh.transformations.rotation_matrix(np.radians(okey[2]), [0, 1, 0]) @
                   trimesh.transformations.rotation_matrix(np.radians(okey[1]), [1, 0, 0]))
            parts = [p.transformed(rot) for p in parts]
            v = np.vstack([p.vertices for p in parts])
            mn, mx = v.min(axis=0), v.max(axis=0)
            shift = trimesh.transformations.translation_matrix([-(mn[0] + mx[0]) / 2, -(mn[1] + mx[1]) / 2, -mn[2]])
            self._oriented[okey] = [p.transformed(shift) for p in parts]
            self._orient_m[okey] = shift @ rot
        return self._oriented[okey]

    def _shaped_parts(self, params: Params) -> list[Part]:
        """`_oriented_parts` with the limbs resized and bent (`Params.limbs`, reshape.py), back on z = 0 (a limb bent
        down may now be the lowest point). Same triangles in the same order: paint still applies."""
        if not params.limbs:
            return self._oriented_parts(params)
        key = self._figure_key(params)
        if key not in self._shaped:
            if len(self._shaped) > 8:
                self._shaped.clear()
            parts = apply_limbs(self._oriented_parts(params), limb_ops(params.limbs), self.topology(params))
            low = float(np.vstack([q.vertices for q in parts])[:, 2].min())
            self._shaped[key] = [q.transformed(trimesh.transformations.translation_matrix([0, 0, -low]))
                                 for q in parts] if abs(low) > 1e-9 else parts
        return self._shaped[key]

    def _strengthened(self, params: Params, parts: list[Part], key: tuple) -> list[Part]:
        """`parts` with thin features thickened (strengthen.py), measured at the height asked for or else the
        largest that fits (no magnets); the conform step's flat base is solid already and is left alone. What is
        added is kept (`_thick`) for the painted parts (`figure_parts`)."""
        cavity = self.cavity(params)
        flex = self.flexible(params)
        v = np.vstack([p.vertices for p in rigid(parts, flex)])
        free = max_scale(prepare_points(v), cavity)
        s = free.max_scale if free is not None else 0.0
        height = float(np.ptp(v[:, 2]))
        if params.figure_height and height > 0:
            s = min(s, params.figure_height / height) if s > 0 else params.figure_height / height
        # The flat base and a flexi's links (thickening one closes its joint) gain nothing (no shell), so the shells
        # line up with `parts` (and the painted ones) by index.
        th = thicken([replace(p, faces=p.faces[:0]) if p.name == FILL_NAME or i in flex else p
                      for i, p in enumerate(parts)], s, params.strengthen,
                     [q for q in params.local_strengthen() if q.part not in flex])
        self._thick[key], self._strength[key] = th, th.info
        return with_shells(parts, th)

    def thickened(self, params: Params, parts: list[Part]) -> list[Part]:
        """`parts` (`base_parts` order and shapes, e.g. painted) with strengthen's additions (`unit_parts`' shape),
        paint carried to the new triangles; `parts` themselves when strengthen is off."""
        self.unit_parts(params)
        th = self._thick.get(self._key(params)) if params.strengthens else None
        return with_shells(parts, th) if th is not None else parts

    def strengthen_info(self, params: Params) -> StrengthenInfo | None:
        self.unit_parts(params)
        return self._strength.get(self._key(params))

    def colours(self, params: Params) -> list[str]:
        """Filament colours (index 0 = filament 1): the user's palette, else the file's (for a
        glTF, the palette of the chosen colour count)."""
        if params.colours:
            return list(params.colours)
        n = self.texture_count(params)
        if self.project.texture is not None and n is not None:
            return list(self.project.texture.paint(n, params.texture_details)[0])
        return list(self.project.colours)

    def texture_count(self, params: Params) -> int | None:
        """A glTF's filament count: the chosen one, else the automatic one (`auto_texture_count`); None for
        other files, or for the file's own automatic palette."""
        if self.project.texture is None:
            return None
        if params.texture_colours is not None:
            return params.texture_colours
        return self.auto_texture_count(params)

    def auto_texture_count(self, params: Params) -> int | None:
        """Automatic filament count of a glTF: the best value of the colour-change cost table at the largest
        size that fits (`toolchange.best_value_count`: the count before the biggest jump in filament changes, capped
        at AUTO_MAX_MIN minutes of colour changes),
        so "auto" trades detail for hours of print time only where a colour is expensive. None (the file's
        own palette, by colour distance) when no added colour is a jump, or no settings / fit are known.
        At the fit limit rather than the chosen size, so resizing the figure does not change its palette."""
        if params.texture_details:
            # "Keep details" adds filaments on top of the automatic count; it never changes it (counted with
            # the details, a Charmander's best value dropped from 3 colours to 2 and lost its yellow belly).
            return self.auto_texture_count(replace(params, texture_details=0))
        key = (self._key(params), round(self.ball_scale(params), 6), params.steel, params.floor_diameter,
               params.clearance, params.slot,
               params.process, self.presets.version if self.presets else 0)
        if key not in self._auto_count:
            if len(self._auto_count) > 16:
                self._auto_count.clear()
            best = None
            free = max_scale(self.points(params), self.cavity(params))
            if free is not None and free.max_scale > 0:
                best = tc.best_value_count(colour_rows(self, params, free.max_scale))
            self._auto_count[key] = best
        return self._auto_count[key]

    def textured_parts(self, params: Params) -> list[Part]:
        """`unit_parts` with a glTF's colour reduced to `texture_count` filaments (the file loads with
        its own automatic palette; geometry and face order are identical)."""
        parts = self.base_parts(params)
        n = self.texture_count(params)
        if self.project.texture is None or n is None:
            return parts
        key = (self._key(params), n, params.texture_details)
        if key not in self._textured:
            if len(self._textured) > 8:
                self._textured.clear()
            _, extra, base = self.project.texture.paint(n, params.texture_details)
            p0 = parts[0]
            # The conform step's flat base prints in the base filament, which depends on the count.
            rest = [Part(p.name, base, p.vertices, p.faces, p.tri_extra, p.subtype) if p.name == FILL_NAME else p
                    for p in parts[1:]]
            self._textured[key] = [Part(p0.name, base, p0.vertices, p0.faces, dict(extra), p0.subtype), *rest]
        return self._textured[key]

    def topology(self, params: Params) -> TopologyCache:
        obj = self.obj(params)
        if obj.id not in self._topo:
            # Plate frame (build transform applied, not rotated): brush radii are in the units the fit scales.
            self._topo[obj.id] = TopologyCache(world_parts(obj))
        # Up in the file's frame: the figure is turned by rx, ry, rz, so the file's up is that turn undone on z.
        _, rx, ry, rz = self._orientation(params)
        rot = (trimesh.transformations.rotation_matrix(np.radians(rz), [0, 0, 1]) @
               trimesh.transformations.rotation_matrix(np.radians(ry), [0, 1, 0]) @
               trimesh.transformations.rotation_matrix(np.radians(rx), [1, 0, 0]))[:3, :3]
        self._topo[obj.id].set_up(rot.T @ np.array([0.0, 0.0, 1.0]))
        return self._topo[obj.id]

    def old_pockets(self, params: Params) -> list[dict[str, float]]:
        """An earlier export's pockets (`FigureObject.old_pockets`) in the figure frame at scale 1: the plate frame
        turned like the figure and moved like `unit_parts`. None while the figure is turned about X or Y (its
        underside is somewhere else then)."""
        obj = self.obj(params)
        obj.parts                    # read on first use, which is when its pockets are found (before: none yet)
        if not obj.old_pockets or params.rotate_x % 360 or params.rotate_y % 360:
            return []
        okey = self._orientation(params)
        self.unit_parts(params)
        world = world_parts(obj)[0].vertices[0]
        a = np.radians(okey[3])
        rot = np.array([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]])
        shift = self._oriented[okey][0].vertices[0][:2] - rot @ world[:2]
        out = []
        for pk in obj.old_pockets:
            x, y = rot @ np.array([pk.x, pk.y]) + shift
            out.append({"x": round(float(x), 3), "y": round(float(y), 3), "diameter": round(2 * pk.radius, 3)})
        return out

    def extruder(self, params: Params) -> int:
        """The object's own filament, renumbered by `Params.colour_map` (removed colours)."""
        return map_filament(self.obj(params).extruder or 1, params.colour_map)

    def mapped_parts(self, params: Params) -> list[Part]:
        """`textured_parts` with the file's filaments renumbered by `Params.colour_map` (`remap_filaments`)."""
        parts = self.textured_parts(params)
        if not params.colour_map:
            return parts
        key = (self._key(params), self.texture_count(params), params.texture_details, tuple(params.colour_map))
        if key not in self._mapped:
            if len(self._mapped) > 8:
                self._mapped.clear()
            self._mapped[key] = remap_filaments(parts, params.colour_map, self.obj(params).extruder or 1)
        return self._mapped[key]

    def figure_parts(self, params: Params) -> list[Part]:
        """`unit_parts` with the file's colour (glTF: at the chosen count, renumbered by `colour_map`) and the
        colorize paint applied, specks under `despeckle` mm² at the print size cleared, and the pads."""
        return self._with_pads(params, self.thickened(params, self.painted_parts(params)))

    def painted_parts(self, params: Params) -> list[Part]:
        """`base_parts` (the triangles paint names) with the file's colour and the colorize paint applied."""
        parts = self.mapped_parts(params)
        if not params.paint:
            return parts
        s = self.paint_scale(params) if params.despeckle > 0 else 0.0
        key = (self._key(params), self.texture_count(params), params.texture_details, json.dumps(params.colour_map),
               json.dumps(params.paint, sort_keys=True), params.despeckle, round(s, 4))
        if key not in self._painted:
            if len(self._painted) > 8:          # one figure's recent edits; paint is cheap to redo
                self._painted.clear()
            min_area = params.despeckle / (s * s) if s > 0 else 0.0
            self._painted[key] = self._replay.apply(key[:4], parts, params.paint_ops, self.topology(params),
                                                    min_area)
        return self._painted[key]

    def _with_pads(self, params: Params, parts: list[Part]) -> list[Part]:
        """`parts` plus the pads under the magnet pockets (`pocket_pads`), in the flat base's filament."""
        pad = self.pads(params)
        if pad is None:
            return parts
        base = next((p.extruder for p in parts if p.name == FILL_NAME), parts[0].extruder if parts else 1)
        return [*parts, Part(pad.name, base, pad.vertices, pad.faces, {}, pad.subtype)]

    def pads(self, params: Params) -> Part | None:
        """Pads under the pockets on the steel (unit scale): every gap up to `flat_fill` under a pocket's walled
        disc filled to the bed, so a magnet resting on the steel is held all round (the pocket map counts
        on them: `PocketSpec.pad`). None without magnets, on the raised seat, with the fill off, or where the
        figure already sits flat over every pocket."""
        spec = self.pocket_spec(params)
        if not (params.magnets and spec.flush and spec.pad > 0):
            return None
        key = shape_key(params)
        if key not in self._pads:
            _evict(self._pads)
            self._pads[key] = None
            scale, _, pockets, _, off = solved(self, params)
            if scale > 0 and pockets:
                cavity = self.cavity(params)
                # Only where the cavity's floor is flat (it rises past it): a pad there could not collide.
                reach = cavity.floor_radius
                centre = (-off[0] / scale, -off[1] / scale)
                discs = disc_region([(p.x / scale, p.y / scale) for p in pockets],
                                    (spec.diameter / 2 + spec.wall + PAD_MARGIN) / scale)
                floor = disc_region([centre], reach / scale)
                avoid = self.keep_out(params)
                self._pads[key] = base_fill(rigid(self.unit_parts(params), self.flexible(params)),
                                            without(lambda gx, gy, step: discs(gx, gy, step) & floor(gx, gy, step),
                                                    avoid),
                                            spec.pad / scale, FILL_CELL / scale, FILL_OVERLAP / scale, 1,
                                            connected=False)
        return self._pads[key]

    def paint_scale(self, params: Params) -> float:
        """The print scale paint sizes are judged at: the scale chosen, else the height asked for (capped at the
        largest that fits), else the largest that fits (0 when nothing fits)."""
        key = (self._key(params), params.figure_scale, params.figure_height, round(self.ball_scale(params), 6),
               params.steel, params.floor_diameter, params.clearance)
        if key not in self._paint_scale:
            if params.figure_scale:
                s = float(params.figure_scale)
            else:
                hp = self.points(params)
                free = max_scale(hp, self.cavity(params))
                s = free.max_scale if free is not None else 0.0
                if params.figure_height and hp.height > 0:
                    s = min(s, params.figure_height / hp.height) if s > 0 else params.figure_height / hp.height
            self._paint_scale[key] = s
        return self._paint_scale[key]

    def points(self, params: Params) -> HullPoints:
        self.unit_parts(params)
        obj = self.obj(params)
        return self._points[self._key(params)]

    def underside(self, params: Params, s: float) -> HeightField:
        """Height field of the figure's underside at figure scale s (ray-cast once per orientation)."""
        key = self._key(params)
        if key not in self._fields:
            self._fields[key] = self._underside_field(params, self.unit_parts(params))
        return self._fields[key].scaled(s)

    def _underside_field(self, params: Params, parts: list[Part]) -> HeightField:
        """The underside of `parts` (unit scale) that pockets are placed on: a flexi's links left out, and the cells
        near them (`keep_out`) empty, so no pocket's walled disc reaches a link (its cut would go through it)."""
        flex = self.flexible(params)
        field = height_field([p.mesh() for p in rigid(parts, flex) if p.subtype == "normal_part"])
        avoid = self.keep_out(params)
        if avoid is None:
            return field
        ny, nx = field.z1.shape
        gx, gy = np.meshgrid(field.x0 + np.arange(nx) * field.step, field.y0 + np.arange(ny) * field.step)
        out = np.asarray(avoid(gx, gy, field.step), bool)
        starts = None if field.starts is None else np.where(out, np.inf, field.starts)
        ends = None if field.ends is None else np.where(out, -np.inf, field.ends)
        return HeightField(field.x0, field.y0, field.step, np.where(out, np.inf, field.z1),
                           np.where(out, -np.inf, field.z2), starts, ends)

    def ams_spools(self, params: Params) -> list[AmsSlot | None]:
        """The AMS spool each figure filament (1..n) prints from, once the printer was read: the user's
        choice (`filament_map`) or the closest colour; None where no loaded spool is close."""
        if not self.ams:
            return []
        colours = self.colours(params)
        manual = {int(k): int(v) for k, v in (params.filament_map or {}).items()}
        ms = match_slots(list(range(1, len(colours) + 1)), colours, [a.colour for a in self.ams], manual)
        return [self.ams[m.target - 1] if not m.new and 1 <= m.target <= len(self.ams) else None for m in ms]

    def spool_plan(self, params: Params, used: Collection[int] | None = None) -> SpoolPlan | None:
        """The AMS tray (0..15) every figure filament prints from, once the printer was read (None before, or with
        no AMS tray loaded). ONE decision for both the slice and the send: the profile a filament is sliced with is
        its tray's (`print_settings`), so a filament can never be sliced as one material and fed another.

        - The user's choice (`filament_map`) is kept as it is.
        - Otherwise the closest colour; but where that spool is another material than the figure's main one (the
          material most loaded trays hold), a spool of the main material that is still "the same colour"
          (NEW_SLOT_DELTA_E) is taken instead: PETG and PLA bond poorly, and mixing them puts both temperatures
          and both beds on one print. When none is close the other material stays, with a note.
        - No spool close at all: the nearest of the main material (or any) is guessed and listed in `guessed`.
        - Track-switch inlets are NOT considered here: spools sharing an inlet across the nozzles reload at every
          nozzle switch, and what to do about it (other spools, other nozzles, moving a spool) is asked in the
          send panel with a time for each way (`inlet_advice`).

        `used`: the filaments (1-based) the print file prints (`printed_filaments`; a piece printed apart uses only
        some). Notes and `guessed` then name only those: the flame of a Cyndaquil printed apart was warned about the
        body's PETG eyes and its unmatched blue. Every filament still gets a spool (the file lists them all).
        """
        if not self.ams:
            return None
        trays = [a for a in self.ams if 0 <= a.slot <= 15]          # beambam's --slot takes 0..15 (not Ext 254)
        if not trays:
            return None
        colours = self.colours(params)
        matched = self.ams_spools(params)
        manual = {int(k) for k in (params.filament_map or {})}
        # The main material: what most loaded trays hold (the user's everyday material: 12 of 16 PLA), ties broken
        # by the colour matches. Taken from the matches alone, one close red PETG spool made a PLA figure PETG.
        loaded = Counter(t.type for t in trays)
        kinds = Counter(a.type for a in matched if a is not None and 0 <= a.slot <= 15)
        main = max(loaded, key=lambda m: (loaded[m], kinds.get(m, 0)))
        prints = set(range(1, len(matched) + 1)) if used is None else set(used)
        spools: list[AmsSlot] = []
        guessed: list[int] = []
        notes: list[str] = []
        for i, a in enumerate(matched):
            k = i + 1
            col = colours[i] if i < len(colours) else "#808080"
            same = [t for t in trays if t.type == main]
            if a is None or not 0 <= a.slot <= 15:
                a = min(same or trays, key=lambda t: delta_e(col, t.colour))
                if k in prints:
                    guessed.append(k)
            elif a.type != main and k not in manual:
                close = [t for t in same if delta_e(col, t.colour) <= NEW_SLOT_DELTA_E]
                if close:
                    alt = min(close, key=lambda t: delta_e(col, t.colour))
                    if k in prints:
                        notes.append(f"Filament {k} prints from {alt.label} ({alt.type}) rather than {a.label} "
                                     f"({a.type}, a closer colour): one material for the whole figure.")
                    a = alt
            spools.append(a)
        mixed = sorted({a.type for k, a in enumerate(spools, 1) if k in prints})
        if len(mixed) > 1:
            which = ", ".join(f"{k} ({a.type} {a.label})" for k, a in enumerate(spools, 1)
                              if a.type != main and k in prints)
            notes.append(f"Mixed materials ({' + '.join(mixed)}): filament {which} differs from the rest ({main}). "
                         "They bond poorly, and the bed heats for the hottest one.")
        return SpoolPlan(spools, guessed, notes)

    def print_settings(self, params: Params, supports: bool) -> tuple[dict, list[str]] | None:
        """The reference settings cut to the figure's filaments (`adapt_settings`), and the preset each
        filament prints with. With the printer's AMS read, filament i takes the preset of its spool
        (`presets.ams_filaments`: PLA spools slice as PLA); else every filament the material of `slot`."""
        ref = self.settings(params)
        if not ref:
            return None
        colours = self.colours(params)
        plan = self.spool_plan(params)
        if plan is None:
            st = adapt_settings(ref, colours, self.slot(params), supports)
            return st, list(st.get("filament_settings_id", []))
        system = self.presets.system if self.presets else None
        # Every filament has a real tray here (a guessed one too): it is sliced with THAT tray's preset, and coloured
        # as that tray so the purges are Bambu's for the colours that print (`flush.matrix`): the figure's own colours
        # flushed red to white 215 mm³ on a test print with other spools, where Bambu gives 612 (pink body).
        ref2, src, names = ams_filaments(ref, system, [(a.filament_id, a.type) for a in plan.spools],
                                         self.slot(params))
        printing = [a.colour or c for a, c in zip(plan.spools, colours)] + colours[len(plan.spools):]
        return adapt_settings(ref2, printing, self.slot(params), supports, src), names

    def import_settings(self) -> dict | None:
        """The settings the import file is written with: the user's project, with filament i = the i-th loaded AMS
        tray once the printer was read (`projectsync.adopt`), the numbering `slot_matches` uses. None without a
        project. A tray whose material has no profile here leaves the project as it is (numbering by its slots)."""
        if not self.reference:
            return None
        if not self.ams:
            return self.reference
        from .projectsync import adopt
        key = (id(self.reference), id(self.presets), tuple((a.slot, a.filament_id, a.type, a.colour) for a in self.ams))
        if key not in self._import:
            _evict(self._import)
            try:
                self._import[key] = adopt(self.reference, self.ams, self.presets.system if self.presets else None)
            except ValueError:
                self._import[key] = self.reference
        return self._import[key]

    def slot_matches(self, params: Params) -> list[SlotMatch]:
        """How the figure's filaments map onto the user's project slots (for the import file): the
        printer's loaded AMS trays when they were read (in `projectsync.ams_trays` order, as `import_settings` lays
        them out), else the reference project's filaments. New slots come after all of the file's own."""
        from .projectsync import ams_trays
        st = self.import_settings()
        if self.ams and st is not self.reference:
            targets = [a.colour for a in ams_trays(self.ams)]
        else:
            targets = list((self.reference or {}).get("filament_colour", []))
        n_slots = len((st or {}).get("filament_settings_id") or []) or len(targets)
        if not targets:
            return []
        obj = self.obj(params)
        ukey = (f"{obj.id}:{self.texture_count(params)}:{params.texture_details}:{params.despeckle}:"
                f"{json.dumps(params.colour_map)}:{json.dumps(params.paint, sort_keys=True)}")
        if ukey not in self._used:
            parts = self.figure_parts(params)
            self._used[ukey] = used_filaments(parts, self.extruder(params))
        manual = {int(k): int(v) for k, v in (params.filament_map or {}).items()}
        used = self._used[ukey]
        colours = self.colours(params)
        # Every palette colour gets a row (a colour added but not painted yet can be given its slot first); the used
        # ones are matched first, so new slots the import file adds are numbered as before.
        spare = [k for k in range(1, len(colours) + 1) if k not in used]
        out = match_slots(used, colours, targets, manual, n_slots)
        extra = max([n_slots] + [m.target for m in out if m.new])
        for m in match_slots(spare, colours, targets, manual, n_slots):
            if m.new and not m.manual:
                extra += 1
                m = replace(m, target=extra)
            out.append(replace(m, used=False))
        return sorted(out, key=lambda m: m.source)

    def slot(self, params: Params) -> int:
        """The project filament slot (0-based) whose material a filament without its own spool prints in."""
        if params.slot is not None:
            n = len((self.settings(params) or {}).get("filament_settings_id") or []) or 1
            if not 0 <= params.slot < n:
                raise ValueError(f"filament slot {params.slot} is not one of the project's slots 0..{n - 1}")
            return params.slot
        return default_slot(self.reference) if self.reference else 0

    def settings(self, params: Params) -> dict | None:
        """The settings exports and slices use: the reference project plus the imported presets.

        Imported filaments are appended after the project's own slots (so `slot` can pick them);
        `slot_matches` keeps using the project's real slots, which are what is loaded in the AMS.
        """
        if not self.reference:
            return self.reference
        key = (id(self.reference), self.presets.version if self.presets else 0, params.process)
        if key not in self._settings:
            base = with_figure_process(self.reference, params.process)
            if self.presets is not None and self.presets.presets:
                named = None if params.process in (None, PROJECT_PROCESS) else params.process
                base = self.presets.merged(base, named)[0]
            self._settings[key] = base
        return self._settings[key]


def scaled(parts: list[Part], s: float) -> list[Part]:
    return [p.transformed(np.diag([s, s, s, 1.0])) for p in parts]


def _with_links(parts: list[Part], flex: frozenset[int], done: list[Part], still: list[Part]) -> list[Part]:
    """The conform step's result `done` (made from `still`, the parts of `parts` that are not in `flex`, plus any flat
    base after them) with the flexible parts put back in their places. When the step changed the shape it also set the
    rigid parts' lowest point to z = 0: the links move with them, so their joints stay as they were."""
    if not flex:
        return done
    n = len(still)
    dz = 0.0
    if n and done[0] is not still[0]:
        dz = -float(np.vstack([p.vertices for p in still])[:, 2].min())
    # Links hanging below the body (lower than every rigid part) end up under the bed when it moves down: the
    # Flexible parts check warns (`_links_below`). A flexi printed flat, as made, has its links on the bed with the body.
    shift = trimesh.transformations.translation_matrix([0.0, 0.0, dz])
    out: list[Part] = []
    k = 0
    for i, p in enumerate(parts):
        if i in flex:
            out.append(p.transformed(shift) if abs(dz) > 1e-12 else p)
        else:
            out.append(done[k])
            k += 1
    return out + done[n:]


def open_session(path: str | Path, ball_path: str | Path = DEFAULT_BALL,
                 reference_path: str | Path | None = DEFAULT_REFERENCE, work_dir: str | Path | None = None,
                 simplify: float | None = None) -> Session:
    path = Path(path)
    proj = read_project(path, simplify)
    sid = uuid.uuid4().hex[:12]
    wd = Path(work_dir) if work_dir else CACHE_DIR / "sessions" / sid
    wd.mkdir(parents=True, exist_ok=True)
    ref = reference_settings(reference_path) if reference_path and Path(reference_path).exists() else None
    return Session(sid, proj, wd, load_ball(ball_path, CACHE_DIR), ref, simplify=simplify)


def auto_simplify(session: Session, params: Params) -> Params:
    """`params` for a file just opened: with `simplify_auto` and no Simplify setting, a figure denser than
    DENSE_FACES triangles is simplified to AUTO_SIMPLIFY (MINI EEVEE, 1.45M: open and analyse 39.5 -> 11.5 s, the
    surface moving 0.02 mm at 25 mm tall). A 3MF reads its meshes on demand, so counting them first costs little.
    A pokefit export (`Project.pokefit` set) opens as it is: it was made at the density its maker chose, and
    simplifying would resample its paint (clean soft edges came out ragged at 200k of a 300k export)."""
    if not params.simplify_auto or params.simplify is not None or session.project.pokefit is not None:
        return params
    if session.obj(params).face_count <= DENSE_FACES:
        return params
    return replace(params, simplify=float(AUTO_SIMPLIFY))


OLD_POCKETS_MAX = 3            # magnets put back from an earlier export (the UI's limit)


def reopened(session: Session, params: Params) -> Params:
    """`params` for a pokefit export just opened, as the UI goes on to use them: the base settings it was made with
    (`made_with`: its mesh has that base already) and its old pockets as pockets placed by hand (`old_pockets`, at
    the size it fits at; the magnets' own diameter). Applied before the first analysis, so the UI's next one is that
    same analysis, cached: a Vaporeon export opened in 40 s in the browser engine, re-analysed with each in turn.
    The settings unchanged for any other file."""
    made = _made_with(session)
    if made:
        params = replace(params, **made)
    old = session.old_pockets(params)[:OLD_POCKETS_MAX]
    if not old or params.pockets is not None:
        return params
    scale = params.figure_scale
    if scale is None:
        free = max_scale(session.points(params), session.cavity(params))
        if free is None:
            return params
        scale = free.max_scale
    d = old[0]["diameter"]
    return replace(params, magnets=len(old),
                   pockets=[{"x": round(q["x"] * scale, 3), "y": round(q["y"] * scale, 3)} for q in old],
                   pocket_diameter=round(d, 2) if abs(d - params.pocket_diameter) > 0.05 else params.pocket_diameter)


def app_config(slicer: str | None, reference: dict | None = None, reference_name: str = "",
               presets: PresetLibrary | None = None, ams: list[AmsSlot] | None = None) -> dict[str, Any]:
    """What the UI needs before a file is loaded: the steel discs and washers, defaults, the reference printer's filament slots.

    `reference` is a project the user loaded (their own filament slots); default: DEFAULT_REFERENCE.
    `presets` are Bambu presets the user imported: their filaments are listed after the project's
    slots (flagged `imported`), their process presets in `processes`.
    """
    from .slicer import filament_slots
    ref = reference if reference is not None else (
        reference_settings(DEFAULT_REFERENCE) if DEFAULT_REFERENCE.exists() else None)
    notes: list[PresetNote] = []
    slots: list[dict[str, Any]] = list(filament_slots(ref)) if ref else []
    fig = figure_process(ref)
    project_process = str((ref or {}).get("print_settings_id", ""))
    processes = ([str(fig["name"])] if fig else []) + ([project_process] if ref else [])
    # The Print card's "project's (…)" values with each imported process preset applied (`Params.process`):
    # another layer height, walls, infill or line widths than the project's own.
    process_defaults: dict[str, dict[str, Any]] = {}
    if ref and presets is not None and presets.presets:
        merged, notes = presets.merged(ref)
        n_real = len(slots)
        from .presets import plate_problem
        slots = [{**s, "imported": i >= n_real, "warning": plate_problem(merged, i) if i >= n_real else ""}
                 for i, s in enumerate(filament_slots(merged))]
        own = presets.processes(ref)
        processes += own
        process_defaults = {name: print_defaults(presets.merged(ref, name)[0]) for name in own}
    if fig and ref:
        process_defaults[PROJECT_PROCESS] = print_defaults(ref)
    ball = load_ball(DEFAULT_BALL)
    return {
        "steels": [w.to_dict() for w in CATALOGUE.values()],
        "default_steel": DEFAULT_STEEL,
        "ball_scales": [0.6, 1.0],
        "ball_r_inner": ball.r_inner,             # native: inner diameter = 2 · this · scale
        "params": asdict(Params()),
        "slots": slots,
        "processes": processes,
        "presets": [n.to_dict() for n in notes],
        "default_slot": default_slot(ref) if ref else 0,
        "reference": reference_name if reference is not None else DEFAULT_REFERENCE.name,
        "ams": [a.to_dict() for a in ams or []],
        "printer": (ref or {}).get("printer_settings_id", ""),
        "process": (ref or {}).get("print_settings_id", ""),
        # True when the first of `processes` is the figure process (value None) and the second the project's own
        # (value PROJECT_PROCESS); else the first is the project's own.
        "figure_process": fig is not None,
        "print_defaults": print_defaults(with_figure_process(ref, None) if ref else ref),
        "process_defaults": process_defaults,
        # The project's filament list against the loaded spools (projectsync): the UI offers to take the printer's.
        "project_sync": project_vs_printer(ref, ams),
        "slicer": slicer,
    }


def _line_widths(st: dict) -> dict[str, float]:
    """The explicit line widths of a process (mm; 0 = automatic, left out)."""
    out = {}
    for key, v in st.items():
        if key.endswith("line_width") and isinstance(v, str) and not v.endswith("%"):
            try:
                w = float(v)
            except ValueError:
                continue
            if w > 0:
                out[key] = w
    return out


def thin_lines(st: dict, layer_height: float) -> dict[str, float]:
    """The line widths a `layer_height` layer is too tall for, each with the width it prints at instead."""
    return {k: round(layer_height + LINE_MARGIN, 3) for k, w in _line_widths(st).items() if w <= layer_height}


@functools.cache
def _figure_process() -> dict[str, Any]:
    return dict(json.loads(FIGURE_PROCESS.read_text(encoding="utf-8")))


def figure_process(ref: dict | None) -> dict[str, Any] | None:
    """The bundled figure process ({name, values, ...}) when it fits `ref`'s printer (its model and nozzle), else
    None (another printer: the project's own process is used)."""
    if not ref or not FIGURE_PROCESS.exists():
        return None
    fp = _figure_process()
    if ref.get("printer_model") != fp.get("printer_model"):
        return None
    if str(ref.get("printer_settings_id", "")) not in fp.get("compatible_printers", []):
        return None
    return fp


def with_figure_process(ref: dict, process: str | None) -> dict:
    """`ref` with the figure process's print settings when `process` is None and it fits (`figure_process`);
    `ref` itself otherwise (PROJECT_PROCESS, an imported preset, or another printer)."""
    fp = figure_process(ref) if process is None else None
    if fp is None:
        return ref
    from .presets import apply_keys
    return apply_keys(ref, fp["values"], "print_settings_id", str(fp["name"]))[0]


def print_defaults(ref: dict | None) -> dict[str, Any]:
    """The project's own values of the settings the Print card can change (shown as "project's (…)")."""
    ref = ref or {}

    def num(key: str) -> float | None:
        try:
            return float(str(ref.get(key, "")).rstrip("%"))
        except ValueError:
            return None
    walls, infill = num("wall_loops"), num("sparse_infill_density")
    widths = _line_widths(ref)
    return {"layer_height": num("layer_height"), "wall_loops": int(walls) if walls is not None else None,
            "infill": int(infill) if infill is not None else None, "brim": ref.get("brim_type") or None,
            "bed_type": ref.get("curr_bed_type") or None,
            # The narrowest line: a layer this tall or taller widens it (`thin_lines`).
            "min_line_width": min(widths.values()) if widths else None}


def input_checks(session: Session, params: Params, printing: bool = True) -> list[Check]:
    """Mesh soundness of the source parts (scale-independent, computed once per object). The self-intersection
    checks (the slow part: pymeshlab, local only) come with the printability checks: `printing=False` leaves them
    out unless they were made already."""
    obj = session.obj(params)
    if printing and obj.id not in session._selfint:
        session._selfint[obj.id] = [self_intersections(p) for p in obj.parts]
    if obj.id not in session.input_checks:
        checks: list[Check] = []
        for p in obj.parts:
            checks.extend(mesh_checks(p, intersections=False))
        if obj.old_pockets:
            n = len(obj.old_pockets)
            base = (f" Its flat base ({obj.old_bases} part{'s' if obj.old_bases > 1 else ''}) was taken off too: the "
                    "settings make it again." if obj.old_bases else "")
            checks.insert(0, Check("old_pockets", "Pockets from an earlier export", "info",
                                   f"This figure has {n} magnet pocket{'s' if n > 1 else ''} from an earlier export: "
                                   f"{'they were' if n > 1 else 'it was'} filled in and the magnets placed there again "
                                   "(Magnets card: drag to move, change the count, or Auto place)." + base, n))
        if obj.repaired:
            # What loading fixed (repair.py), as Bambu Studio reports its own repairs.
            sound = all(c.status == "pass" for c in checks if c.id.startswith("watertight:"))
            checks.insert(0, Check("repaired", "Mesh repaired", "info",
                                   f"Repaired as it loaded (like Bambu Studio's Fix model): {obj.repaired.text()}. "
                                   + ("Every edge now joins exactly two faces." if sound else
                                      "Some problems are left (below)."), obj.repaired.split))
        session.input_checks[obj.id] = checks
    return [*session.input_checks[obj.id], *session._selfint.get(obj.id, [])]


@dataclass
class Report:
    params: dict[str, Any]
    object: dict[str, Any]
    ball: dict[str, Any]
    fit: dict[str, Any]
    pockets: list[dict[str, float | None]]   # x, y, z (z None: no figure under it)
    checks: list[dict[str, Any]]
    status: str
    steels: list[dict[str, Any]]
    timings: dict[str, float]
    underside: dict[str, Any] = field(default_factory=dict)   # 2D outlines for the pocket editor
    import_map: list[dict[str, Any]] = field(default_factory=list)   # figure filament -> project slot
    toolchange: dict[str, Any] = field(default_factory=dict)         # estimated colour changes (toolchange.py)
    # The printability checks were left out (`analyse(printing=False)`): ask again with them.
    printing_pending: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _steel_band(steel: Steel, diameter: float, relaxed: bool) -> tuple[float, float]:
    """Radii allowed for pocket centres: magnet fully on steel, or (relaxed) centre on steel."""
    return (steel.id / 2, steel.od / 2) if relaxed else steel.annulus(diameter)


def _pocket_map(session: Session, params: Params, s: float) -> PocketMap:
    return pocket_map(session.underside(params, s), session.pocket_spec(params))


def _place(session: Session, params: Params, cavity: Cavity, steel: Steel, s: float, relaxed: bool = False
           ) -> tuple[list[Pocket], list[Check], tuple[float, float]]:
    """`params.magnets` pockets at figure scale `s` that sit on the steel while the figure fits.

    The figure frame's origin is at offset o in the ball frame, so the steel disc
    (on the ball axis) is centred at -o in the figure frame. The fit margin is
    1-Lipschitz in o, so every offset within the best margin m* of the best
    offset o* still fits; o* and 36 such offsets are tried.
    """
    spec, n = session.pocket_spec(params), params.magnets
    pm = _pocket_map(session, params, s)
    o_star, m_star = best_offset(session.points(params), cavity, s)
    o0 = (float(o_star[0]), float(o_star[1]))
    if m_star < 0:
        return [], [Check("pockets:feet", "Underside", "fail", "Figure does not fit at this size.")], o0
    lo, hi = _steel_band(steel, spec.diameter, relaxed)
    cands = [o_star] + [o_star + m_star * f * np.array([np.cos(a), np.sin(a)])
                        for f in (0.33, 0.66, 0.95) for a in np.linspace(0, 2 * np.pi, 12, endpoint=False)]
    first: list[Check] = []
    for o in cands:
        pockets, checks = choose_pockets(pm, spec, n, (-float(o[0]), -float(o[1]), lo, hi), allow_fewer=False)
        if len(pockets) == n:
            return pockets, checks, (float(o[0]), float(o[1]))
        first = first or checks
    return [], first, o0


def _offset_for_pockets(session: Session, params: Params, cavity: Cavity, steel: Steel, s: float,
                        pockets: list[Pocket]) -> tuple[float, float]:
    """Offset that keeps the figure fitting and puts the given pockets as well on the steel as it can.

    The fit comes first: only offsets within the best fit margin m* of the best
    offset o* are considered (the margin is 1-Lipschitz in the offset).
    """
    o_star, m_star = best_offset(session.points(params), cavity, s)
    if m_star <= 0:
        return float(o_star[0]), float(o_star[1])
    g = np.linspace(-m_star, m_star, 21)
    grid = np.stack(np.meshgrid(g, g), axis=-1).reshape(-1, 2)
    grid = grid[np.linalg.norm(grid, axis=1) <= m_star] + o_star
    pxy = np.array([[p.x, p.y] for p in pockets])
    lo, hi = steel.annulus(params.pocket_diameter)
    r = np.linalg.norm(pxy[None, :, :] + grid[:, None, :], axis=2)
    score = np.min(np.minimum(r - lo, hi - r), axis=1)
    best = grid[int(np.argmax(score))]
    return float(best[0]), float(best[1])


def _largest_with_pockets(session: Session, params: Params, cavity: Cavity, steel: Steel, s_fit: float,
                          relaxed: bool) -> tuple[float, list[Pocket], list[Check], tuple[float, float]] | None:
    """Largest scale <= s_fit where the pockets fit the underside AND sit on the steel.

    Not monotone at the small end (walls are absolute mm), so scan down in 4 %
    steps from the fit limit, then bisect between the last failure and the first success.
    The scan stops at 60 % of the fit size: a steel disc that needs the figure
    smaller than that is the wrong size, and the steel check says so.
    """
    best = None
    prev_fail = None
    s = s_fit
    while s >= MIN_SCALE_FOR_MAGNETS * s_fit:      # (no absolute floor: generated GLBs fit at ~4 %)
        pk, ch, off = _place(session, params, cavity, steel, s, relaxed)
        if pk:
            best = (s, pk, ch, off)
            break
        prev_fail, s = s, s * 0.96
    if best is not None and prev_fail is not None:
        a, b = best[0], prev_fail
        for _ in range(6):
            mid = (a + b) / 2
            pk, ch, off = _place(session, params, cavity, steel, mid, relaxed)
            if pk:
                best, a = (mid, pk, ch, off), mid
            else:
                b = mid
    return best


def shape_key(params: Params) -> str:
    """`params` without the colour-only settings (`COLOUR_ONLY`): equal keys give the same fit and pockets."""
    return json.dumps({k: v for k, v in asdict(params).items() if k not in COLOUR_ONLY}, sort_keys=True)


def _evict(cache: dict) -> None:
    """Make room in a small per-session cache (oldest entry out)."""
    while len(cache) >= SHAPE_CACHE:
        cache.pop(next(iter(cache)))


def _solve(session: Session, params: Params, cavity: Cavity, steel: Steel
           ) -> tuple[float, float, list[Pocket], list[Check], tuple[float, float]]:
    """(scale, max scale, pockets in the figure frame, pocket checks, XY offset)."""
    hp = session.points(params)
    if params.figure_scale is None and params.figure_height is not None:
        # A height asked for: that size, unless it is larger than the largest that fits (with the magnets).
        auto = _solve(session, replace(params, figure_height=None), cavity, steel)
        want = params.figure_height / hp.height
        if auto[0] <= 0 or want < auto[0] * (1 - 1e-4):
            return _solve(session, replace(params, figure_height=None, figure_scale=want), cavity, steel)
        note = Check("size:height", "Size", "info",
                     f"{params.figure_height:g} mm was asked for; the largest that fits"
                     f"{' with the magnets on the steel' if params.magnets else ''} is {auto[0] * hp.height:.1f} mm, "
                     "so it prints at that.")
        return auto[0], auto[1], auto[2], [*auto[3], note], auto[4]
    spec, n = session.pocket_spec(params), params.magnets
    free = max_scale(hp, cavity)
    if free is None:
        return 0.0, 0.0, [], [], (0.0, 0.0)
    s_fit = free.max_scale

    def fit_offset(s: float) -> tuple[float, float]:
        o, _ = best_offset(hp, cavity, s)
        return float(o[0]), float(o[1])

    if not n:
        scale = params.figure_scale or s_fit
        return scale, s_fit, [], [], fit_offset(scale)

    if params.pockets is not None:
        # Manual pockets: figure-frame XY as placed by the user; seats follow the underside.
        scale = params.figure_scale or s_fit
        manual = seat_pockets(session.underside(params, scale),
                              [Pocket(float(p["x"]), float(p["y"])) for p in params.pockets], spec)
        if not manual:
            return scale, s_fit, [], [], fit_offset(scale)
        return (scale, s_fit, manual, [Check("pockets:feet", "Underside", "info", "Pockets placed by hand.")],
                _offset_for_pockets(session, params, cavity, steel, scale, manual))

    # Shrinking the figure only shrinks the area that can hold a walled pocket
    # (walls are absolute mm). If the pockets do not fit even without the steel
    # ring at the size being asked for (or the largest that fits), skip the search
    # and show as many as do fit.
    probe = params.figure_scale or s_fit
    free_pk, free_ch = choose_pockets(_pocket_map(session, params, probe), spec, n)
    if not free_pk:
        return probe, s_fit, free_pk, free_ch + _more_room(session, params), fit_offset(probe)
    if len(free_pk) < n:
        # Fewer fit than asked: place those like a full set, on the steel (a lone pocket placed freely sat on a
        # Pikachu's centre, over a washer's hole; on a solid disc the steel is a whole disc), keeping the "only room
        # for k" warning.
        scale, top, pk, ch, off = _solve(session, replace(params, magnets=len(free_pk)), cavity, steel)
        return scale, top, pk, free_ch + _more_room(session, params) + [c for c in ch if c.id != "pockets:feet"], off

    def largest(relaxed: bool) -> tuple[float, list[Pocket], list[Check], tuple[float, float]] | None:
        key = (session._key(params), session.ball_scale(params), steel.key, round(cavity.seat_diameter, 3),
               params.clearance, spec, n, relaxed)
        if key not in session._auto:
            session._auto[key] = _largest_with_pockets(session, params, cavity, steel, s_fit, relaxed)
        return session._auto[key]

    if params.figure_scale is not None:
        sc = params.figure_scale
        for relaxed in (False, True):
            pk, ch, off = _place(session, params, cavity, steel, sc, relaxed)
            if pk:
                best = largest(relaxed)
                return sc, best[0] if best else s_fit, pk, ch, off
        # Nothing on steel: show the best unconstrained spots so the user sees why.
        return sc, s_fit, free_pk, free_ch, fit_offset(sc)

    for relaxed in (False, True):
        best = largest(relaxed)
        if best is not None:
            scale, pk, ch, off = best
            if scale < s_fit * 0.999:
                ch = ch + [Check("pockets:scale", "Size vs. magnets", "info",
                                 f"Reduced from {s_fit:.1%} to {scale:.1%} so the magnets sit on the steel; "
                                 f"a larger disc may allow more (Compare steel sizes).")]
            return scale, scale, pk, ch, off
    return s_fit, s_fit, free_pk, free_ch, fit_offset(s_fit)


def _more_room(session: Session, params: Params) -> list[Check]:
    """When fewer pockets fit than asked: the settings that can make room under the figure (none on the raised seat,
    which uses the figure's own underside, or when the fill is already the deepest offered)."""
    cspec = session.conform_spec(params)
    if params.pocket_seat != "steel":
        return []
    if cspec is None or cspec.fill <= 0:            # no flat base yet (the default): offer one at the default fill,
        flat = get_steel(params.steel).od if params.flat_base is None else float(params.flat_base)   # which
        if flat <= 0 and params.fill_area == "steel":                     # `_auto_fill` deepens if magnets need it
            return []
        return [Check("pockets:room", "More magnets", "info",
                      f"More may fit with a flat base under the figure: \"Fill gaps up to\" {DEFAULT_FILL:g} mm "
                      f"(off now; it adds a solid part under the belly).", DEFAULT_FILL)]
    if cspec.fill >= AUTO_FILLS[-1] or not (cspec.flat_diameter > 0 or cspec.fill_all):   # no flat base: no use
        return []
    return [Check("pockets:room", "More magnets", "info",
                  f"More may fit with a deeper flat base: \"Fill gaps up to\" {AUTO_FILLS[-1]:g} mm (now "
                  f"{cspec.fill:g}){'' if cspec.fill_all else ', or Fill where: everywhere under the figure'}.",
                  AUTO_FILLS[-1])]


def solved(session: Session, params: Params) -> tuple[float, float, list[Pocket], list[Check], tuple[float, float]]:
    """`_solve` for these settings, cached per shape (`shape_key`): a colour edit reuses it."""
    skey = shape_key(params)
    if skey not in session._solved:
        _evict(session._solved)
        cavity = session.cavity(params)
        session._solved[skey] = _solve(session, params, cavity, cavity.steel)
    return session._solved[skey]


def steel_table(session: Session, params: Params) -> list[dict[str, Any]]:
    """Max figure scale with each catalogue steel disc and washer (magnets full / partial / off steel), best first.

    They are evaluated in parallel threads: the work is numpy/shapely/
    manifold3d, which release the GIL for most of it. The session's caches are
    warmed first so the threads only read them (each writes its own _auto key).
    """
    session.use_simplify(params.simplify)
    from concurrent.futures import ThreadPoolExecutor

    session.unit_parts(params)
    height = session.points(params).height
    floor = session.floor(params)

    def row(key: str, w: Steel) -> dict[str, Any]:
        # The same figure (its shape as conformed for the current steel and floor) on the same printed floor (at
        # least this steel's seat): only the steel differs, so the rows compare the steel, not reshaped figures.
        cav = Cavity(session.ball, session.ball_scale(params), w, params.clearance, floor)
        p = replace(params, figure_scale=None, figure_height=None, pockets=None)
        _, s_max, pockets, _, off = _solve(session, p, cav, w)
        on = "off"
        if pockets and len(pockets) == p.magnets:
            pxy = np.array([[q.x, q.y] for q in pockets])
            if annulus_margin(pxy, 1.0, np.array(off), w.annulus(p.pocket_diameter)) >= -1e-6:
                on = "full"
            elif annulus_margin(pxy, 1.0, np.array(off), (w.id / 2, w.od / 2)) >= -1e-6:
                on = "partial"
        return {"key": key, "label": w.label, "max_scale": round(s_max, 4), "height_mm": round(s_max * height, 2),
                "pockets_on_steel": on == "full", "steel": on, "floor_z": round(cav.floor_z, 2), "solid": w.solid,
                "floor_diameter": round(cav.seat_diameter, 1)}

    if sys.platform == "emscripten":      # the browser build has no threads
        rows = [row(*kv) for kv in CATALOGUE.items()]
    else:
        with ThreadPoolExecutor(max_workers=len(CATALOGUE)) as pool:
            rows = list(pool.map(lambda kv: row(*kv), CATALOGUE.items()))
    rank = {"full": 0, "partial": 1, "off": 2}
    rows.sort(key=lambda r: (rank[r["steel"]], -float(r["max_scale"])))
    return rows


def analyse(session: Session, params: Params, recommend: bool = False,
            printing: bool = True) -> tuple[Report, list[Part]]:
    """Fit, pockets, checks. Returns the report and the final (cut) figure-frame parts.

    `printing=False`: leave the printability checks (thickness, overhangs, islands, bed contact: about a quarter
    of a first analysis) out unless they are cached for this geometry, marking the report `printing_pending`
    (its status then counts only the checks made), so the UI shows the fit and the pockets first and asks again."""
    session.use_simplify(params.simplify)
    t: dict[str, float] = {}
    t0 = time.time()
    cavity = session.cavity(params)
    steel = cavity.steel
    hp = session.points(params)
    unit = session.figure_parts(params)
    obj = session.obj(params)
    checks: list[Check] = list(input_checks(session, params, printing))
    if (dense := _dense_hint(obj, params)) is not None:
        checks.append(dense)
    t["input_checks"] = time.time() - t0

    t1 = time.time()
    skey = shape_key(params)
    scale, s_max, pockets, pchecks, off = solved(session, params)
    t["fit"] = time.time() - t1
    fit_dict: dict[str, Any] = {"max_scale": s_max, "scale": scale, "offset": off,
                                "height_mm": scale * hp.height, "max_height_mm": s_max * hp.height,
                                "unit_height": hp.height, "unit_extents": _extents(unit)}
    if scale <= 0:
        checks.append(Check("fit", "Fits in the ball", "fail",
                            "Does not fit even when very small — check the orientation (z up) and the file's units."))
        rep = Report(asdict(params), _obj_info(session, obj, params), _ball_info(cavity, steel), fit_dict, [],
                     [c.to_dict() for c in checks], "fail", [], t)
        return rep, unit

    final = scaled(unit, scale)
    if obj.flexi is not None:
        t5 = time.time()
        final, joints = clear_joints(final, obj.flexi.piece, params.flexi_gap, params.flexi_wall)
        t["flexi"] = time.time() - t5
        checks.append(_flexi_check(obj.flexi, joints, scale, params.flexi_gap, params.flexi_wall,
                                   _links_below(final, obj.flexi.piece)))
    units = _units_hint(hp.height)
    if units:
        checks.append(units)
    fc = check_fit(hp, cavity, scale, off)
    limit = [fc.point[0] - off[0], fc.point[1] - off[1], fc.point[2] - cavity.floor_z]
    fit_dict.update({"margin": fc.margin, "limit_kind": fc.kind, "limit_point": limit})
    if fc.margin >= -1e-3:
        checks.append(Check("fit", "Fits in the ball", "pass",
                            f"{scale * hp.height:.1f} mm tall ({scale:.1%} of the file); largest that fits is "
                            f"{s_max * hp.height:.1f} mm ({s_max:.1%}), limited by the {_kind_text(fc.kind)}.",
                            round(fc.margin, 2), [limit]))
    else:
        checks.append(Check("fit", "Fits in the ball", "fail",
                            f"Pokes {-fc.margin:.1f} mm into the {_kind_text(fc.kind)} at this size; "
                            f"max is {s_max:.1%} ({s_max * hp.height:.1f} mm).", round(fc.margin, 2), [limit]))

    info = session.conform_info(params)
    if info is not None:
        fit_dict["conform"] = info.to_dict()
        spec = session.conform_spec(params)
        fit_dict["conform"]["fill_mm"] = spec.fill if spec else 0.0
        raised = spec.fill if spec and spec.fill > params.flat_fill and info.fill_mm2 > 0 else None
        conform_check = _conform_check(info, raised)
        if conform_check:
            checks.append(conform_check)
    sinfo = session.strengthen_info(params)
    if sinfo is not None:
        fit_dict["strengthen"] = sinfo.to_dict()
        tall = f"{sinfo.scale * hp.height:.1f} mm tall"
        each = (f" {sinfo.features} feature{'s' if sinfo.features != 1 else ''} thickened to {'their' if sinfo.features != 1 else 'its'} "
                f"own minimum." if sinfo.features else "")
        if sinfo.target_mm <= 0:
            text = f"At {tall}:{each} (up to {sinfo.max_push_mm:.2f} mm out)"
        elif sinfo.thin_share > 0:
            text = (f"{sinfo.thin_share:.1%} of the surface was thinner than {sinfo.target_mm:g} mm at {tall}: thickened "
                    f"at the joins, tapering to the tips (up to {sinfo.max_push_mm:.2f} mm out).{each}")
        else:
            text = f"Nothing was thinner than {sinfo.target_mm:g} mm at {tall}.{each}"
        checks.append(Check("strengthen", "Thin parts strengthened", "info", text, round(sinfo.thin_share, 4)))

    t2 = time.time()
    uncut = False                         # pockets left uncut by a quick analysis (the full one cuts them)
    pspec = session.pocket_spec(params)
    meshes = [p.mesh() for p in final]
    if skey not in session._undersides:
        _evict(session._undersides)
        fill = [m for p, m in zip(final, meshes) if p.name == FILL_NAME]
        session._undersides[skey] = _underside(session, params, meshes, scale, steel, off, fill)
    underside = session._undersides[skey]
    if params.magnets:
        checks.extend(pchecks)
        if pockets:
            field_s = session.underside(params, scale)
            pocket_checks = validate_pockets(field_s, pockets, pspec)  # pocket:N (+ pocket:gap)
            checks.extend(pocket_checks)
            lo, hi = steel.annulus(params.pocket_diameter)
            pxy = np.array([[p.x, p.y] for p in pockets])
            am = annulus_margin(pxy, 1.0, np.array(off), (lo, hi))
            am_centre = annulus_margin(pxy, 1.0, np.array(off), (steel.id / 2, steel.od / 2))
            if am >= -1e-6:
                where = (f"steel disc (magnet centres up to {hi:.1f} mm from its centre)" if steel.solid else
                         f"washer's steel ring ({lo:.1f}–{hi:.1f} mm from the centre)")
                checks.append(Check("steel", "Magnets on the steel", "pass",
                                    f"{'The magnet lies' if len(pockets) == 1 else 'All magnets lie'} fully on the "
                                    f"{where}."))
            elif am_centre >= -1e-6:
                checks.append(Check("steel", "Magnets on the steel", "warn",
                                    f"{'The pocket centre is' if len(pockets) == 1 else 'Pocket centres are'} on "
                                    "the steel but the magnets overhang its edge "
                                    f"by up to {-am:.1f} mm, so they hold with roughly half force. "
                                    "A larger disc avoids this (Compare steel sizes).", round(am, 2)))
            else:
                od, idd = required_steel(pockets, pspec)
                need = (f"a disc of Ø ≥ {od:.1f} mm" if steel.solid else
                        f"a washer of OD ≥ {od:.1f} mm and hole ≤ {idd:.1f} mm, or a solid disc of Ø ≥ {od:.1f} mm")
                checks.append(Check("steel", "Magnets on the steel", "fail",
                                    f"Pockets miss the steel by {-am:.1f} mm with this {'disc' if steel.solid else 'washer'}"
                                    f"; needs {need}.", round(am, 2)))
            # Per-pocket checks come first, in pocket order; a failed one is not cut.
            cuttable = [p for p, c in zip(pockets, pocket_checks) if c.status != "fail"]
            # The quick analysis shows the fit and where the pockets go (the preview draws them on the uncut figure):
            # cutting them (~2 s on 300k triangles) waits for the full one unless that cut was made already.
            if printing or pockets_cut_cached(final, cuttable, pspec):
                final, cut_checks = cut_pockets(final, cuttable, pspec)
                checks.extend(cut_checks)
            else:
                uncut = True
    t["pockets"] = time.time() - t2

    t3 = time.time()
    st = session.settings(params) or {}
    layer = float(st.get("layer_height", 0.2) or 0.2)
    angle = float(st.get("support_threshold_angle", 30) or 30)
    ignore = [(p.x, p.y, params.pocket_diameter / 2, p.z + params.pocket_depth) for p in pockets] if params.magnets else []
    # Geometry only: a colour edit re-analyses the same shape, so the checks are reused.
    pkey = (parts_digest(final), layer, angle, repr(ignore))
    pending = not printing and (uncut or pkey not in session._printing)
    if pending:
        checks.append(Check("printing", "Print checks", "info",
                            ("Cutting the magnet pockets, checking" if uncut else "Checking")
                            + " wall thickness, overhangs, layers that start in mid-air and bed contact…"))
    elif pkey not in session._printing:
        solid = printable_solid(final)
        found = [thickness_check(solid), overhang_check(solid, angle, ignore),
                 islands_check(solid, 2 * layer), bed_contact_check(solid)]
        found.append(supports_verdict(found))
        _evict(session._printing)
        session._printing[pkey] = found
    if not pending:
        checks.extend(session._printing[pkey])
    t["printability"] = time.time() - t3

    t4 = time.time()
    toolchange = toolchange_info(session, params, final, scale)
    check = pose_check(session, params, final, scale, toolchange.get("pose"))
    if check is not None:
        checks.append(check)
    t["toolchange"] = time.time() - t4

    steels = steel_table(session, params) if recommend else []
    t["total"] = time.time() - t0
    rep = Report(asdict(params), _obj_info(session, obj, params), _ball_info(cavity, steel), fit_dict,
                 [p.to_dict() for p in pockets], [c.to_dict() for c in checks], worst(checks), steels,
                 {k: round(v, 2) for k, v in t.items()}, underside,
                 [m.to_dict() for m in session.slot_matches(params)], toolchange, pending)
    return rep, final


def _layer_use(parts: list[Part], object_extruder: int, n: int, settings: dict) -> np.ndarray:
    """Which of the n filaments each layer of these (final-mm, as laid on the bed) parts prints."""
    lh = float(settings.get("layer_height", 0.2) or 0.2)
    first = float(settings.get("initial_layer_print_height", lh) or lh)
    return tc.layer_use(parts, object_extruder, max(1, n), lh, first)


def _print_use(final: list[Part], turn: Sequence[float], object_extruder: int, n: int, settings: dict) -> np.ndarray:
    """`_layer_use` of a print: `final` turned to `turn`, with the pieces printed beside it on the plate
    (`fixed_pieces`, standing as they are) sharing its layers from the bed up."""
    use = _layer_use(turned(list(final), turn), object_extruder, n, settings)
    for _, parts in fixed_pieces(final):
        fu = _layer_use(parts, object_extruder, n, settings)
        if is_sequential(final):              # by object: this piece's layers follow, they are not shared
            tail = np.zeros((len(fu), use.shape[1]), bool)
            tail[:, :fu.shape[1]] = fu[:, :use.shape[1]]
            use = np.vstack([use, tail])
            continue
        rows = max(len(use), len(fu))
        both = np.zeros((rows, use.shape[1]), bool)
        both[:len(use)] |= use
        both[:len(fu)] |= fu
        use = both
    return use


def _tc_estimate(use: np.ndarray, colours: list[str], settings: dict,
                 pinned: list[int] | None = None) -> dict[str, Any]:
    """Colour changes for a print's layer use (`_layer_use`): the best nozzle split (what Bambu's Auto For Flush
    finds, within the model's error) and, on a two-nozzle printer, everything on one nozzle. `pinned`: the
    nozzle the user gave each filament (`Params.nozzles`), which the estimate then keeps; filaments past the list
    print on the left, as `print_overrides` writes them for the slice."""
    n = max(1, len(colours))
    nozzles = tc.nozzle_count(settings)
    allowed = None
    if pinned and nozzles >= 2:
        allowed = [{pinned[f] if f < len(pinned) else 1} for f in range(n)]
    flush = tc.flush_matrix(settings, n)
    best, single = tc.plan(use, flush, n_nozzles=nozzles, allowed=allowed)
    if allowed:      # the comparison stays "everything on one nozzle", not the pinned split's own floor
        single = tc.simulate(use, [1] * n, flush, nozzles, tc.layer_lists(use))
    return {"filaments": int(use.any(axis=0).sum()), "nozzles": nozzles, "changes": best.changes,
            "switches": best.switches, "purge_g": round(tc.grams(best), 1),
            "minutes": round(best.seconds / 60), "nozzle_of": best.nozzle_of,
            "one_nozzle": {"changes": single.changes, "purge_g": round(tc.grams(single), 1),
                           "minutes": round(single.seconds / 60)}}


def toolchange_info(session: Session, params: Params, final: list[Part], scale: float) -> dict[str, Any]:
    """Estimated colour changes of the figure as exported (module toolchange.py); for a glTF, also per
    palette size, so the Filaments slider can show what each extra colour costs."""
    st = export_settings(session, params) or {}
    colours = session.colours(params)
    if len(colours) < 2 or scale <= 0:
        return {}
    obj = session.obj(params)
    piece = apart_piece(session, params, final, scale)
    if piece is not None:               # printed apart: what THIS print's layers mix (`print_piece`)
        final = piece[1]
    # The pose readout's parts (`_pose_final`): kept from this analysis, so its first estimate is not another one.
    session._pose_final = (_pose_key(params), final)
    pose = safe_pose(session, params, final)
    use = _print_use(final, pose.turn if pose else (0.0, 0.0, 0.0), session.extruder(params), len(colours), st)
    info = _tc_estimate(use, colours, st, params.nozzles)
    if pose is not None:
        info["pose"] = pose.to_dict()
    inlets = _inlet_summary(session, params, use, st, info["nozzle_of"])
    if inlets:
        info["inlets"] = inlets
    rows = colour_rows(session, params, scale)
    if rows:
        info["by_count"] = rows
        info["best_count"] = tc.best_value_count(rows)
    return info


INLET_SAVE_S = 60.0     # inlet_advice: another way must save at least this much time to be offered


def _inlet_summary(session: Session, params: Params, use: np.ndarray, settings: dict,
                   nozzle_of: list[int]) -> dict[str, Any] | None:
    """Before slicing: the reloads the spools pokefit would print from (`spool_plan`) cost on the estimated nozzle
    split, when a track switch feeds both nozzles and some printed filaments share an inlet across them. None when
    there are none. The send panel asks what to do (`inlet_advice`); this only says it is coming."""
    if not session.track_switch or tc.nozzle_count(settings) < 2:
        return None
    printed = {int(f) + 1 for f in np.flatnonzero(use.any(axis=0))}
    plan = session.spool_plan(params, printed)
    if plan is None or len(plan.spools) < use.shape[1]:
        return None
    inlet = [a.inlet for a in plan.spools[:use.shape[1]]]
    est = tc.simulate(use, nozzle_of, tc.flush_matrix(settings, use.shape[1]), 2, None, inlet)
    if est.reloads == 0:
        return None
    shared = [f"{k} ({plan.spools[k - 1].label})" for k in sorted(printed)
              if any(j != k and nozzle_of[j - 1] != nozzle_of[k - 1] and inlet[j - 1] == inlet[k - 1]
                     for j in printed)]
    return {"reloads": est.reloads, "minutes": round(est.reloads * tc.RELOAD_S / 60), "shared": shared}


def inlet_advice(session: Session, params: Params, slots: list[int], nozzles: list[int] | None) -> dict[str, Any]:
    """What to do when printed filaments share a track-switch inlet across the two nozzles (the X2D keeps one filament
    per inlet: each nozzle switch between them unloads one and loads the other, `toolchange.simulate`).

    `slots`: the AMS tray (0..15) each filament prints from now (file order, -1 none); `nozzles`: the nozzle the print
    file put each filament on (1 left, 2 right; None: estimate Bambu's split). Returns {} without a track switch or
    a printed filament without a loaded spool, {"reloads": 0} when nothing shares an inlet, else
    {"reloads", "seconds" (colour-change time now), "reload_s", "shared": [labels], "options": [...]}, each option
    {"kind", "title", "detail", "seconds" (its colour-change time: the print takes the sliced time + reload_s
    - seconds + this; Bambu's estimate leaves the reloads out, the firmware does them, not the G-code: the flame's
    two-colour layers took 70-84 s each where its 28 min estimate averages 17 s a layer),
    "reloads", "slots" (new trays per filament, or None), "nozzles" (pin these, or None = as sliced), "moves"}:
      - keep: print as it is;
      - spools: other loaded spools of the same material and still "the same colour" (NEW_SLOT_DELTA_E), on the
        other inlet, with the sliced nozzles if that clears the reloads, else with the best nozzles for them;
      - nozzles: the same spools, the nozzle split that suits their inlets (a new slice);
      - move: when neither reaches the best split's time, the spool(s) to move to a unit on the other inlet (into an
        empty slot, or swapped with a spool this print does not use), then sliced for that split.
    Nothing is chosen here: the user picks in the send panel."""
    if not session.track_switch or not session.ams:
        return {}
    st = export_settings(session, params) or {}
    if tc.nozzle_count(st) < 2:
        return {}
    rep_, final = analyse(session, params)
    scale = float(rep_.fit["scale"])
    colours = session.colours(params)
    piece = apart_piece(session, params, final, scale)
    if piece is not None:
        final = piece[1]
    use = _print_use(final, print_pose(session, params, final).turn, session.extruder(params), len(colours), st)
    return _inlet_options(session, params, use, st, slots, nozzles)


def _inlet_options(session: Session, params: Params, use: np.ndarray, st: dict, slots: list[int],
                   nozzles: list[int] | None) -> dict[str, Any]:
    """`inlet_advice` for a print's layer use (`use`, the pose it prints in): shared by the send panel and
    `pose_savings` (which prices the same ways before slicing)."""
    if not session.track_switch or not session.ams:
        return {}
    colours = session.colours(params)
    n = use.shape[1]
    printed = [f for f in range(n) if use[:, f].any()]
    trays = {a.slot: a for a in session.ams if 0 <= a.slot <= 15}
    cur = [trays.get(slots[f]) if f < len(slots) else None for f in range(n)]
    if len(printed) < 2 or any(cur[f] is None or cur[f].inlet is None for f in printed):   # type: ignore[union-attr]
        return {}
    flush = tc.flush_matrix(st, n)
    layers = tc.layer_lists(use)

    def inlets_of(spools: list[AmsSlot | None]) -> list[int | None]:
        return [a.inlet if a is not None and f in printed else None for f, a in enumerate(spools)]

    sliced = ([int(nozzles[f]) if f < len(nozzles) and nozzles[f] in (1, 2) else 1 for f in range(n)]
              if nozzles else tc.plan(use, flush)[0].nozzle_of)
    now = tc.simulate(use, sliced, flush, 2, layers, inlets_of(cur))
    if now.reloads == 0:
        return {"reloads": 0}
    shared = sorted({cur[f].label for f in printed                                       # type: ignore[union-attr]
                     for g in printed if g != f and sliced[g] != sliced[f] and cur[g].inlet == cur[f].inlet})  # type: ignore[union-attr]
    col = [colours[f] if f < len(colours) else "#808080" for f in range(n)]
    lab = {f: f"filament {f + 1}" for f in range(n)}

    def opt(kind: str, title: str, detail: str, est: tc.Estimate, new_slots: list[int] | None,
            pin: list[int] | None, moves: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        return {"kind": kind, "title": title, "detail": detail, "seconds": round(est.seconds),
                "reloads": est.reloads, "slots": new_slots, "nozzles": pin, "moves": moves or []}

    options = [opt("keep", "Print as it is",
                   f"{now.reloads} reloads: {', '.join(shared)} share a track-switch inlet, so each nozzle switch "
                   "between them unloads one and feeds the other.", now, None, None)]
    best_s = now.seconds

    # Other loaded spools: per printed filament the closest same-material spool on each other inlet.
    used_slots = {cur[f].slot for f in printed}                                          # type: ignore[union-attr]
    alts: dict[int, AmsSlot] = {}
    for f in printed:
        here = cur[f]
        assert here is not None
        near = [t for t in trays.values() if t.type == here.type and t.inlet is not None and t.inlet != here.inlet
                and t.slot not in used_slots and delta_e(col[f], t.colour) <= NEW_SLOT_DELTA_E]
        if near:
            alts[f] = min(near, key=lambda t: delta_e(col[f], t.colour))
    flips = sorted(alts, key=lambda f: delta_e(col[f], alts[f].colour) - delta_e(col[f], cur[f].colour))[:6]  # type: ignore[union-attr]
    found: tuple[float, float, list[int], tc.Estimate, list[int] | None] | None = None
    for r in range(1, len(flips) + 1):
        for combo in itertools.combinations(flips, r):
            if len({alts[f].slot for f in combo}) < len(combo):
                continue
            spools = [alts[f] if f in combo else cur[f] for f in range(n)]
            inl = inlets_of(spools)
            cost = sum(delta_e(col[f], alts[f].colour) for f in combo)
            est = tc.simulate(use, sliced, flush, 2, layers, inl)
            pin: list[int] | None = None
            if est.reloads:
                est = tc.plan(use, flush, inlet_of=inl)[0]
                pin = est.nozzle_of
            # Fastest by the minute, a new slice counting one minute against it; then the least colour drift.
            key = (round(est.seconds / INLET_SAVE_S) + (0 if pin is None else 1), cost)
            if found is None or key < (found[0], found[1]):
                found = (key[0], cost, list(combo), est, pin)
    if found is not None and found[3].seconds <= now.seconds - INLET_SAVE_S:
        _, _, picked, est, pin = found
        new_slots = [alts[f].slot if f in picked else (slots[f] if f < len(slots) else -1) for f in range(n)]
        what = "; ".join(f"{lab[f]} from {alts[f].label} rather than {cur[f].label} "              # type: ignore[union-attr]
                         f"(ΔE {delta_e(col[f], alts[f].colour):.0f})" for f in picked)
        options.append(opt("spools", "Use other loaded spools",
                           what + (": then sliced again for the nozzles that suit them." if pin else "."), est,
                           new_slots, pin))
        best_s = min(best_s, est.seconds)

    # The same spools on the nozzles that suit their inlets.
    renoz = tc.plan(use, flush, inlet_of=inlets_of(cur))[0]
    if renoz.seconds <= now.seconds - INLET_SAVE_S and renoz.nozzle_of != sliced:
        side = {1: "left", 2: "right"}
        what = ", ".join(f"{f + 1} {side[renoz.nozzle_of[f]]}" for f in printed)
        options.append(opt("nozzles", "Change which nozzle prints each colour",
                           f"Same spools, sliced again with filaments {what}: more filament changes on one nozzle, "
                           "fewer reloads.", renoz, None, renoz.nozzle_of))
        best_s = min(best_s, renoz.seconds)

    # Move spools between AMS units: what the best split costs once each nozzle's filaments have an inlet of their own.
    ideal = tc.plan(use, flush)[0]
    if best_s > ideal.seconds + INLET_SAVE_S:
        move = _inlet_moves(cur, printed, ideal.nozzle_of, session.ams, slots)
        if move is not None:
            moves, new_slots = move
            steps = "; ".join(f"move {m['spool']} ({lab[m['filament'] - 1]}) to {m['to']}"
                              + (f", and {m['swap_with']} into {m['spool']}" if m["swap_with"] else "")
                              for m in moves)
            options.append(opt("move", "Move a spool to the other inlet",
                               f"{steps[0].upper()}{steps[1:]}: units {_inlet_units(session.ams)} share the track-switch "
                               "inlets. Then each nozzle keeps its colours loaded (sliced again for that split).",
                               ideal, [new_slots[f] if f < len(new_slots) else -1 for f in range(n)],
                               ideal.nozzle_of, moves))
    return {"reloads": now.reloads, "seconds": round(now.seconds), "reload_s": round(now.reloads * tc.RELOAD_S),
            "shared": shared, "options": options}


def _inlet_units(ams: list[AmsSlot]) -> str:
    """'A and C / B and D': the AMS units on each track-switch inlet."""
    by: dict[int, list[str]] = {}
    for a in ams:
        if a.inlet is not None and 0 <= a.slot <= 15 and a.label[0] not in by.setdefault(a.inlet, []):
            by[a.inlet].append(a.label[0])
    return " / ".join(" and ".join(sorted(v)) for _, v in sorted(by.items()))


def _inlet_moves(cur: list[AmsSlot | None], printed: list[int], nozzle_of: list[int],
                 ams: list[AmsSlot], slots: list[int]) -> tuple[list[dict[str, Any]], list[int]] | None:
    """The fewest spools to move so each nozzle's filaments (`nozzle_of`) come in through one inlet of their own:
    each into an empty slot of a unit on the other inlet, else swapped with a spool this print does not use (the
    first by label). Of the two ways round (left nozzle on inlet 0 or 1), the one with fewer moves. Returns (moves, trays per filament after) or
    None when there is nowhere to put one."""
    unit_inlet: dict[int, int] = {}
    for a in ams:
        if a.inlet is not None and 0 <= a.slot <= 15:
            unit_inlet[a.slot // 4] = a.inlet
    taken = {a.slot for a in ams if 0 <= a.slot <= 15}
    used = {cur[f].slot for f in printed}                                                 # type: ignore[union-attr]
    best: tuple[list[dict[str, Any]], list[int]] | None = None
    for left_inlet in (0, 1):
        want = {f: left_inlet if nozzle_of[f] == 1 else 1 - left_inlet for f in printed}
        go = [f for f in printed if cur[f].inlet != want[f]]                              # type: ignore[union-attr]
        free = {i: [u * 4 + k for u, ui in sorted(unit_inlet.items()) if ui == i for k in range(4)
                    if u * 4 + k not in taken] for i in (0, 1)}
        spare = {i: [a for a in sorted(ams, key=lambda a: a.slot) if 0 <= a.slot <= 15 and a.inlet == i
                     and a.slot not in used] for i in (0, 1)}
        moves: list[dict[str, Any]] = []
        # Filaments that do not move keep the tray the panel had (an unprinted one too: the local server wants one
        # tray per project filament).
        new = [slots[f] if f < len(slots) else -1 for f in range(len(cur))]
        for f in go:
            src = cur[f]
            assert src is not None
            if free[want[f]]:
                to, partner = free[want[f]].pop(0), None
            elif spare[want[f]]:
                other = spare[want[f]].pop(0)
                to, partner = other.slot, other.label
            else:
                break
            label = f"{chr(ord('A') + to // 4)}{to % 4 + 1}"
            moves.append({"filament": f + 1, "spool": src.label, "colour": src.colour, "to": label,
                          "swap_with": partner})
            new[f] = to
        else:
            if best is None or len(moves) < len(best[0]):
                best = (moves, new)
    return best


def colour_rows(session: Session, params: Params, scale: float) -> list[dict[str, Any]]:
    """A glTF's estimated colour-change cost per palette size at figure scale `scale`: rows {count, changes,
    purge_g, minutes} (empty for other files or without printer settings). From the texture's colour spans
    (TextureColours.colour_spans): no paint is built, so all sizes cost about one paint (30 s -> 3 s on
    200k faces). The two most recent scales are kept (the fit limit for "auto", the chosen size)."""
    tex = session.project.texture
    ref = session.settings(params)
    if tex is None or not ref or scale <= 0:
        return []
    key = (session._key(params), round(scale, 5), params.slot, params.process,
           session.presets.version if session.presets else 0, params.texture_details)
    if key not in session._tc_table:
        rows = []
        unit = session.base_parts(params)
        p0 = unit[0]
        corner_z = p0.vertices[p0.faces][:, :, 2] * scale
        lh = float(ref.get("layer_height", 0.2) or 0.2)
        first = float(ref.get("initial_layer_print_height", lh) or lh)
        for k in range(1, min(MAX_PICK, max(tex.auto_count + 2, 6)) + 1):
            cols, spans, base = tex.colour_spans(k, corner_z, params.texture_details)
            use = tc.layer_use_arrays(spans[:, 2], spans[:, 3], spans[:, 1].astype(np.int64), len(cols), lh, first)
            rest = [Part(p.name, base, p.vertices, p.faces, {}, p.subtype) for p in unit[1:]]
            if rest:                         # the flat base prints in the base filament
                extra_use = tc.layer_use(scaled(rest, scale), base, len(cols), lh, first)
                rows_n = max(len(use), len(extra_use))
                use = np.pad(use, ((0, rows_n - len(use)), (0, 0))) | np.pad(extra_use, ((0, rows_n - len(extra_use)), (0, 0)))
            st_k = adapt_settings(ref, list(cols), session.slot(params), False)
            best, _ = tc.plan(use, tc.flush_matrix(st_k, len(cols)), n_nozzles=tc.nozzle_count(st_k))
            rows.append({"count": k, "changes": best.changes, "purge_g": round(tc.grams(best), 1),
                         "minutes": round(best.seconds / 60)})
        if len(session._tc_table) > 1:
            session._tc_table.pop(next(iter(session._tc_table)))
        session._tc_table[key] = rows
    return session._tc_table[key]



def _conform_check(info: ConformInfo, raised_fill: float | None = None) -> Check | None:
    """One line on what the conform step did (bend, flat base), or None if it changed nothing. `raised_fill`:
    the default fill was raised to this (`Session._auto_fill`)."""
    said = []
    if info.bend > 0:
        gain = info.scale_after / info.scale_before - 1 if info.scale_before else 0.0
        said.append(f"legs/tail beyond the steel bent up by up to {info.lift_mm:.1f} mm"
                    f"{' (automatic)' if info.auto else ''}, so it fits {gain:+.1%} larger")
    if info.flat_depth_mm > 0:
        said.append(f"base pressed {info.flat_depth_mm:.1f} mm flat over the steel")
    if info.fill_mm2 > 0:
        said.append(f"a {info.fill_mm2:.0f} mm² flat base fills the gap under it"
                    + (f" (gaps up to {raised_fill:g} mm: with less, no magnet pocket fits)" if raised_fill else ""))
    if not said:
        return None
    text = "; ".join(said)
    return Check("conform", "Shaped for the ball", "info", text[0].upper() + text[1:] + ".",
                 round(info.lift_mm, 2))


def _rings(geom: Any) -> list[list[list[float]]]:
    """Polygon / MultiPolygon -> list of closed rings (exteriors and holes), simplified to 0.05 mm."""
    if geom is None or geom.is_empty:
        return []
    polys = list(geom.geoms) if hasattr(geom, "geoms") else [geom]
    out: list[list[list[float]]] = []
    for poly in polys:
        if poly.geom_type != "Polygon":
            continue
        poly = poly.simplify(0.05)
        out.append(np.round(np.asarray(poly.exterior.coords), 3).tolist())
        out.extend(np.round(np.asarray(i.coords), 3).tolist() for i in poly.interiors)
    return out


def _underside(session: Session, params: Params, meshes: list[trimesh.Trimesh], scale: float, steel: Steel,
               off: tuple[float, float], fill: list[trimesh.Trimesh] | None = None) -> dict[str, Any]:
    """Figure-frame 2D data for the pocket editor.

    feet: outline of what touches the bed; fill: outline of the flat base the conform step added (the gap fill:
    what "Fill gaps" changed); valid: outline of where a pocket centre satisfies every rule; height: the underside
    as an image (darker = lower, transparent = no material) over `extent` [x0, y0, x1, y1]; ring: where the
    magnets lie fully on the steel (a disc, or a washer's ring) as the ball holds it.
    """
    lo, hi = steel.annulus(params.pocket_diameter)
    feet = find_feet(meshes)
    base = find_feet(fill) if fill else []
    f = session.underside(params, scale)
    out: dict[str, Any] = {"feet": _rings(unary_union(feet) if feet else None),
                           "fill": _rings(unary_union(base) if base else None), "valid": [],
                           "ring": {"x": -off[0], "y": -off[1], "inner": lo, "outer": hi,
                                    "steel_od": steel.od, "steel_id": steel.id},
                           "pocket_d": params.pocket_diameter}
    out.update(_height_image(f))
    if params.magnets:
        out["valid"] = _mask_rings(pocket_map(f, session.pocket_spec(params)).valid, f)
    return out


def _mask_rings(mask: np.ndarray, f: HeightField) -> list[list[list[float]]]:
    """Outlines of a boolean grid mask as figure-frame rings (even-odd: holes come out as rings too)."""
    import contourpy

    if not mask.any():
        return []
    padded = np.pad(mask.astype(float), 1)
    rings = []
    # contourpy: small, numpy-only, in Pyodide (scikit-image would pull in matplotlib there).
    for line in contourpy.contour_generator(z=padded, line_type="Separate").lines(0.5):
        c = np.asarray(line, np.float64)                  # (n, 2): column, row
        if len(c) < 4:
            continue
        xy = np.c_[f.x0 + (c[:, 0] - 1) * f.step, f.y0 + (c[:, 1] - 1) * f.step]
        poly = Polygon(xy).simplify(f.step / 2)
        if poly.is_empty or poly.geom_type != "Polygon":
            continue
        rings.append(np.round(np.asarray(poly.exterior.coords), 3).tolist())
    return rings


def _height_image(f: HeightField) -> dict[str, Any]:
    """The underside heights as a PNG data URL: black at the bed, lighter higher up, transparent = none."""
    import base64
    import io

    from PIL import Image

    z = f.z1
    have = np.isfinite(z)
    top = float(z[have].max()) if have.any() else 1.0
    span = max(min(top, 6.0), 0.5)            # shade the lowest 6 mm; anything higher is the lightest
    t = np.clip(np.where(have, z, 0) / span, 0, 1)
    rgba = np.zeros(z.shape + (4,), np.uint8)
    rgba[..., 0] = (40 + 150 * t).astype(np.uint8)
    rgba[..., 1] = (50 + 150 * t).astype(np.uint8)
    rgba[..., 2] = (70 + 160 * t).astype(np.uint8)
    rgba[..., 3] = np.where(have, 255, 0)
    buf = io.BytesIO()
    # Row 0 = y0: the editor draws it inside its own figure-frame group (which mirrors it).
    Image.fromarray(rgba).save(buf, format="PNG", optimize=True)
    ny, nx = z.shape
    return {"height_png": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode(),
            "extent": [f.x0 - f.step / 2, f.y0 - f.step / 2, f.x0 + (nx - 0.5) * f.step, f.y0 + (ny - 0.5) * f.step],
            "height_span": round(span, 2)}


def _dense_hint(obj: FigureObject, params: Params) -> Check | None:
    """A mesh far denser than a print shows, not simplified: say what Simplify would save."""
    if params.simplify or obj.face_count <= DENSE_FACES:
        return None
    low = round(obj.face_count * SIMPLIFY_LOW)
    return Check("dense", "Dense mesh", "info",
                 f"{obj.face_count:,} triangles, far more than a print this size shows. Simplify (Model card) at "
                 f"Low (about {low:,} triangles) makes painting, the analysis and Bambu Studio several times faster; "
                 "the surface moves by at most 0.1 % of the figure's size (about 0.03 mm).", obj.face_count)


def _links_below(parts: list[Part], piece: list[int]) -> float:
    """How far (mm) the lowest flexible part reaches below the lowest rigid one; 0 when none does. Such a link
    would print under the bed, or lift the body off it when the slicer drops the object onto the plate."""
    rigid = [p for i, p in enumerate(parts) if (i >= len(piece) or piece[i] == 0) and p.subtype == "normal_part"
             and len(p.vertices)]
    links = [p for i, p in enumerate(parts) if i < len(piece) and piece[i] != 0 and p.subtype == "normal_part"
             and len(p.vertices)]
    if not rigid or not links:
        return 0.0
    low = min(float(p.vertices[:, 2].min()) for p in rigid)
    return max(0.0, low - min(float(p.vertices[:, 2].min()) for p in links))


def _flexi_check(info: Any, joints: JointResult, scale: float, gap: float, wall: float,
                 below: float = 0.0) -> Check:
    """The "Flexible parts" check: what was left out of the fit and what opening the joints did (print mm).
    `below`: how far the links reach under the body's lowest point (`_links_below`)."""
    reach = info.reach * scale
    text = (f"{info.pieces} moving piece{'s' if info.pieces != 1 else ''} on {info.joints} joint"
            f"{'s' if info.joints != 1 else ''} (print-in-place). The size counts the body only: the "
            f"{'links reach' if info.pieces != 1 else 'link reaches'} {reach:.0f} mm past it and must curl round it "
            "inside the ball; set the size yourself (Scale %) if they need room.")
    status: Status = "info"
    if gap <= 0:
        text += " Joints left as scaled (Joint clearance off)."
        if np.isfinite(joints.before) and joints.before < FLEXI_CLEARANCE:
            status = "warn"
            text += f" The narrowest is {joints.before:.2f} mm: links this close may fuse."
    elif joints.opened:
        if joints.thickened:
            text += (f" {joints.thickened} thin link{'s' if joints.thickened != 1 else ''} thickened (up to "
                     f"{joints.grow_mm:.2f} mm a side, towards {wall:g} mm).")
        after = f"now {joints.after:.2f} mm" if np.isfinite(joints.after) else "now wider"
        was = (f"narrowest was {joints.before:.2f} mm at this size, {after}" if np.isfinite(joints.before)
               else "no link was that close")
        text += (f" Every joint opened to at least {gap:g} mm, the clearance taken from whichever link has more to "
                 f"give ({was}).")
    elif np.isfinite(joints.before):
        text += f" Every joint already has {joints.before:.2f} mm or more."
    if joints.broken:
        status = "warn"
        text += f" Opening split {', '.join(joints.broken)}: a hook too thin for the clearance at this size."
    if below > BELOW_BED_MM:
        status = "warn"
        text += (f" The links hang {below:.1f} mm below the body's lowest point: they would print under the bed, "
                 "or lift the body off it. Set Bend legs/tail to off and Flat base Ø to 0 (a flexi prints flat, as "
                 "it was made), or lay the figure so its links rest on the bed.")
    value = round(joints.after, 3) if np.isfinite(joints.after) else None
    return Check("flexi", "Flexible parts", status, text, value)


BELOW_BED_MM = 0.05     # links lower than the body by more than this are flagged (the grid's own step is 0.04)


def _units_hint(height: float) -> Check | None:
    """STL/OBJ carry no units: a figure a few mm or several metres tall as saved was probably not modelled in mm.

    The fitted size in mm is right either way; only the "% of the file" figures look odd.
    """
    if 2.0 <= height <= 2000.0:
        return None
    guess = "metres or centimetres" if height < 2.0 else "micrometres"
    return Check("units", "File units", "info",
                 f"The figure is {height:.3g} mm tall as saved, so the file was probably modelled in {guess}. "
                 "The fitted size in mm is still right; only the percentages of the file look unusual.",
                 round(height, 4))


def _kind_text(kind: str) -> str:
    return {"ring": "connector ring", "shell": "shell wall", "top": "top of the ball",
            "aperture": "ring opening (it must pass through when closing)"}.get(kind, kind)


def _extents(parts: list[Part]) -> list[float]:
    v = np.vstack([p.vertices for p in parts])
    return np.ptp(v, axis=0).round(3).tolist()


def _made_with(session: Session) -> dict[str, Any] | None:
    """The recorded base settings of a reopened export (only known keys, values checked by `Params.from_dict`)."""
    made = session.project.pokefit
    saved = made.get("params") if made else None
    if not isinstance(saved, dict):
        return None
    keep = {k: saved[k] for k in (*MADE_WITH_KEYS, *SPLIT_MADE_KEYS) if k in saved}
    try:
        Params.from_dict(keep)
    except (TypeError, ValueError):
        return None
    return keep or None


def _join_info(session: Session, params: Params) -> list[dict[str, Any]]:
    """The pieces that plug into the chosen object: {"id", "name", "joined", "size"} (socket mm, file scale)."""
    if params.join is not None and not params.join:
        # Left apart: still say which would fit (from what was found before), so the UI can offer them again.
        found = [j for (m, _), j in session._joints.items() if j is not None and m == session.chosen(params).id]
        joined = set()
    else:
        found = session.joints(params)
        joined = {j.piece for j in found}
    by_id = {o.id: o for o in session.project.objects}
    return [{"id": j.piece, "name": by_id[j.piece].name, "joined": j.piece in joined,
             "size": [round(j.size[0], 2), round(j.size[1], 2)]} for j in found]


@dataclass
class MovedPiece:
    """A piece of a joined figure that was moved onto the base (`_joined_object`)."""
    obj: FigureObject
    to_base: np.ndarray            # 4x4, its world frame -> the joined figure's world frame (the base's)
    peg: Feature                   # its peg, in its world frame (every moved piece holds the peg)
    names: frozenset[str]          # its parts' names in the joined figure


@dataclass
class JoinedFigure:
    obj: FigureObject              # the joined object the pipeline fits
    base: FigureObject             # the piece that stays put (holds the socket)
    moved: list[MovedPiece]


def _joined_object(project: Project, main: FigureObject, joints: list[Joint]) -> JoinedFigure:
    """One object of `main` and the pieces of `joints` seated in their sockets. The base (whose frame and build
    transform the joined object keeps) is the piece holding the socket: `main` when every piece plugs into it,
    else the first piece whose socket takes `main`'s peg (that piece stays put and `main` moves onto it)."""
    by_id = {o.id: o for o in project.objects}
    # The base: the first piece whose socket takes main's peg, else main. `g` moves main onto it (world frame).
    holder = next((j for j in joints if not j.piece_has_peg), None)
    base = by_id[holder.piece] if holder else main
    g = np.linalg.inv(holder.transform) if holder else np.eye(4)
    # (object, world transform onto the base, its peg). The pieces that move always hold the peg.
    moves: list[tuple[FigureObject, np.ndarray, Feature | None]] = []
    if holder:
        moves.append((main, g, holder.peg))
    for j in joints:
        if j.piece_has_peg:
            moves.append((by_id[j.piece], g @ j.transform, j.peg))   # seated on main, then carried with it
        elif j is not holder:
            # TODO: a second piece with a socket for main's peg (two bases) is not joined.
            continue
    local = np.linalg.inv(base.transform)
    # Part names in the joined figure, unique (a moved piece's part named like one before it takes its object's
    # name too): printed apart, a piece's parts are found again by name after the fit, conform and cuts.
    taken = {p.name for p in base.parts}
    names: list[list[str]] = []
    for o, _, _ in moves:
        own = []
        for p in o.parts:
            n = p.name if p.name not in taken else f"{p.name} ({o.name})"
            taken.add(n)
            own.append(n)
        names.append(own)

    def load() -> list[Part]:
        parts = list(base.parts)
        for (o, m, _), own in zip(moves, names):
            to_base = local @ m @ o.transform
            for p, n in zip(o.parts, own):
                q = p.transformed(to_base)
                q.extruder = p.extruder or o.extruder or 1
                q.name = n
                parts.append(q)
        return parts

    joined = FigureObject("+".join([base.id] + [o.id for o, _, _ in moves]),
                          " + ".join([base.name] + [o.name for o, _, _ in moves]), base.extruder,
                          None, base.transform, load)
    # Each object's parts were already repaired and stripped of old pockets as they loaded: taken as they are (the
    # seated peg overlaps its socket on purpose). Flexi links, old pockets and the load notes are the base's.
    joined.as_written = True
    joined.flexi, joined.old_pockets, joined.old_bases = base.flexi, base.old_pockets, base.old_bases
    joined.repaired, joined.simplified = base.repaired, base.simplified
    moved = [MovedPiece(o, m, peg, frozenset(own)) for (o, m, peg), own in zip(moves, names) if peg is not None]
    return JoinedFigure(joined, base, moved)


def pieces_apart(session: Session, params: Params, final: list[Part], scale: float
                 ) -> list[tuple[str, list[Part]]] | None:
    """`final` (the joined figure at print size, `analyse`) as its pieces for `Params.join_apart`: the base's parts
    (with the pockets, the flat base and pads) first, then each moved piece stood on its peg (`_stand_on_peg`).
    Each piece keeps what the pipeline did to it (strengthen, paint). None when not printing apart or nothing is
    joined. Parts are in print mm about their own XY centre, on z = 0."""
    laid = _pieces_laid(session, params, final, scale)
    return None if laid is None else [(name, parts) for name, parts, _ in laid]


def _pieces_laid(session: Session, params: Params, final: list[Part], scale: float
                 ) -> list[tuple[str, list[Part], np.ndarray]] | None:
    """`pieces_apart` with each piece's rigid move from the figure frame (`final`) to its own place on the plate
    (4x4; the peg's narrowing aside): the bed view lays the preview's parts out with it (`plate_layout`)."""
    joined = session.joined(params) if params.join_apart else None
    if joined is None or not joined.moved:
        return None
    # TODO: a reshaped limb that lowers the figure (`_shaped_parts` lifts it back) shifts the pieces by that lift.
    figure = np.diag([scale, scale, scale, 1.0]) @ session.orientation(params)
    rest = list(final)
    pieces: list[tuple[str, list[Part], np.ndarray]] = []
    for mv in joined.moved:
        own = [q for q in final if q.name in mv.names]
        rest = [q for q in rest if q.name not in mv.names]
        parts, move = _stand_on_peg(own, mv.peg, figure @ mv.to_base, scale,
                                    peg_clearance(params, (figure @ mv.to_base)[:3, :3] @ mv.peg.normal)
                                    + max(0.0, float(params.peg_extra)), max(0.0, float(params.peg_round)))
        pieces.append((mv.obj.name, parts, move))
    to_plate = _plate_move(rest)
    return [(joined.base.name, [p.transformed(to_plate) for p in rest], to_plate)] + pieces


def plate_layout(session: Session, params: Params, final: list[Part], scale: float) -> list[dict[str, Any]]:
    """Printed apart on one plate (`ALL_PIECES`): for each piece beside the base, the preview meshes it is made of
    (indices of `figure_parts`, the meshes `preview_glb` names `p<i>`) and the 4x4 (row-major) taking them from the
    preview's frame (scale 1) to the piece's own place on the bed (print mm, XY centred, z = 0), and the `gap` the
    print file leaves between pieces (by object: the extruder's clearance, `seqprint.clearance`). The bed view stands
    them beside the turned base in that order. [] otherwise."""
    if not params.join_apart or params.print_piece >= 0 or scale <= 0:
        return []
    laid = _pieces_laid(session, params, final, scale)
    if laid is None:
        return []
    joined = session.joined(params)
    assert joined is not None
    names = [p.name for p in session.figure_parts(params)]
    gap = seqprint.clearance(export_settings(session, params))[0] if plate_by_object(params) else PIECE_GAP
    if plate_by_object(params) and params.one_plate == SPLICED:
        gap += SPLICE_MARGIN
    out = []
    for mv, (name, _, move) in zip(joined.moved, laid[1:]):
        m = move @ np.diag([scale, scale, scale, 1.0])
        out.append({"name": name, "parts": [i for i, n in enumerate(names) if n in mv.names],
                    "matrix": [round(float(v), 6) for v in m.reshape(-1)], "gap": gap})
    return out


def peg_clearance(params: Params, axis: np.ndarray) -> float:
    """mm a side a peg is narrowed by so it goes into its socket in the base as the base is printed: `axis` is the
    socket's direction in the figure's frame, turned by the base's print pose (`Params.print_turn`); the more the
    socket lies over, the more its layer steps and its sagging upper wall narrow it (`JOIN_PEG_TILT`)."""
    a = np.asarray(axis, float)
    a = a / max(float(np.linalg.norm(a)), 1e-12)
    if params.print_turn is None:
        # TODO: the automatic pose is chosen from these pieces (`safe_pose`), so it is not known here: counted as
        # lying on its side, the loosest fit.
        lean = 1.0
    else:
        up = float((turn_matrix(params.print_turn) @ a)[2])
        lean = float(np.sqrt(max(0.0, 1.0 - up * up)))
    return JOIN_PEG_CLEARANCE + JOIN_PEG_TILT * lean


def _stand_on_peg(parts: list[Part], peg: Feature, to_final: np.ndarray, scale: float,
                  clearance: float = JOIN_PEG_CLEARANCE, round_mm: float = 0.0) -> tuple[list[Part], np.ndarray]:
    """A moved piece's parts (print size) turned to stand on its peg's end, the peg narrowed by `clearance` a side
    (`peg_clearance`; vertex moves: paint and triangles stay), eased off just below its shoulder so the shoulder keeps
    its shape, its four corners rounded to `round_mm` radius when > 0 (`_round_peg`); and the rigid move that stood it
    there. `to_final` maps the piece's world frame (where `peg` was found) to these parts' frame."""
    r = to_final[:3, :3] / scale
    centre = to_final[:3, :3] @ peg.centre + to_final[:3, 3]
    normal = r @ peg.normal
    turn = trimesh.geometry.align_vectors(normal / np.linalg.norm(normal), [0.0, 0.0, -1.0])
    m = turn @ trimesh.transformations.translation_matrix(-centre)
    # The peg's rectangle axes on the bed (z = 0 is its end, its walls run up to z = depth).
    ax = (turn[:3, :3] @ (r @ peg.axis))[:2]
    ax /= np.linalg.norm(ax)
    ay = np.array([-ax[1], ax[0]])
    half = np.array(peg.size) * scale / 2
    depth = peg.depth * scale
    # The peg was found on the file's pieces, but `parts` come after the pipeline's vertex moves (conform, fit):
    # the Cyndaquil's peg sat 0.79 mm off the mapped centre, so the narrowing pivoted off-centre and missed a whole
    # wall (8.54 -> 8.25 x 8.49 for 0.33 a side). Re-measure the peg's rectangle on these parts' walls.
    m, ax, ay, half = _refit_peg([p.transformed(m) for p in parts], m, ax, half, depth)
    keep = (half - clearance) / half                           # scale of the peg across, per axis
    ease, gone = JOIN_PEG_TAPER
    out = []
    for p in parts:
        q = p.transformed(m)
        v = q.vertices.copy()
        x, y, z = v[:, :2] @ ax, v[:, :2] @ ay, v[:, 2]
        on_peg = (np.abs(x) <= half[0] + JOIN_PEG_EDGE) & (np.abs(y) <= half[1] + JOIN_PEG_EDGE) & \
            (z >= -JOIN_PEG_EDGE) & (z <= depth)
        w = np.clip((depth - gone - z) / (ease - gone), 0.0, 1.0) * on_peg
        dx, dy = x * (1 - keep[0]) * w, y * (1 - keep[1]) * w
        v[:, :2] -= dx[:, None] * ax + dy[:, None] * ay
        q.vertices = v
        out.append(q)
    if round_mm > 0:
        # The peg as narrowed (its straight part below the eased shoulder), measured in its own axes.
        v = np.vstack([q.vertices for q in out])
        x, y, z = v[:, :2] @ ax, v[:, :2] @ ay, v[:, 2]
        sel = (np.abs(x) <= half[0] + JOIN_PEG_EDGE) & (np.abs(y) <= half[1] + JOIN_PEG_EDGE) & \
            (z >= -JOIN_PEG_EDGE) & (z <= depth - ease)
        if sel.sum() >= 4:
            lo, hi = np.array([x[sel].min(), y[sel].min()]), np.array([x[sel].max(), y[sel].max()])
            out = _round_peg(out, ax, ay, (lo + hi) / 2, (hi - lo) / 2, depth - gone, round_mm)
    to_plate = _plate_move(out)
    return [p.transformed(to_plate) for p in out], to_plate @ m


def _round_peg(parts: list[Part], ax: np.ndarray, ay: np.ndarray, centre: np.ndarray, half: np.ndarray, top: float,
               radius: float) -> list[Part]:
    """`parts` (a piece stood on its peg: end on z = 0, sides along `ax` / `ay`) with the peg's four corners cut
    round: whatever lies outside a rounded rectangle (`centre`, half sides `half`, both in the peg's axes; corner
    `radius`), within each corner's
    square, from below the end up to `top` (just under the shoulder). A boolean, not vertex moves: a peg's walls are
    often single triangles from corner to corner. Paint is carried (`remesh_part`); a part that is not a valid solid,
    or that the cut misses, is left as it is."""
    r = float(min(radius, *(half * 0.999)))
    if r <= 0 or top <= 0:
        return parts
    pad = 2.0                                                   # mm the cutter reaches past the corner
    lo_z = -1.0
    box = trimesh.creation.box(extents=[r + pad, r + pad, top - lo_z])
    box.apply_translation([(r + pad) / 2, (r + pad) / 2, (top + lo_z) / 2])   # corner square from the arc centre out
    cyl = trimesh.creation.cylinder(radius=r, height=top - lo_z + 2.0, sections=96)
    cyl.apply_translation([0.0, 0.0, (top + lo_z) / 2])
    try:
        corner = to_manifold(box) - to_manifold(cyl)
    except RuntimeError:
        return parts
    frame = np.eye(4)
    frame[:2, 0], frame[:2, 1] = ax, ay
    cutter = None
    for sx, sy in ((1, 1), (-1, 1), (-1, -1), (1, -1)):
        # The first-quadrant corner mirrored into each quadrant (trimesh's apply_transform re-winds a mirrored mesh).
        mirror = np.diag([float(sx), float(sy), 1.0, 1.0])
        place = trimesh.transformations.translation_matrix([centre[0] + sx * (half[0] - r),
                                                            centre[1] + sy * (half[1] - r), 0.0])
        c = from_manifold(corner)
        c.apply_transform(frame @ place @ mirror)
        cm = to_manifold(c)
        cutter = cm if cutter is None else cutter + cm
    assert cutter is not None
    out = []
    for p in parts:
        try:
            man = to_manifold(trimesh.Trimesh(p.vertices, p.faces, process=False)) - cutter
        except RuntimeError:
            out.append(p)
            continue
        m = from_manifold(man)
        if len(m.faces) == 0:
            out.append(p)
            continue
        v, f = repaired(np.asarray(m.vertices, np.float64), np.asarray(m.faces, np.int64))
        out.append(remesh_part(p, trimesh.Trimesh(v, f, process=False)))
    return out


def _refit_peg(stood: list[Part], m: np.ndarray, ax: np.ndarray, half: np.ndarray, depth: float
               ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """The peg's rectangle measured on `stood` (parts moved by `m`: peg end on z = 0, walls up to `depth`): the
    vertices of the peg's end and straight walls (up to where its shoulder eases off, within reach of the expected
    rectangle), their minimum-area rectangle. Returns `m` re-centred on it, its axes (`ax` the side nearest the given one) and
    half sides; the given frame when too few wall vertices are found."""
    v = np.vstack([p.vertices for p in stood]) if stood else np.zeros((0, 3))
    reach = float(np.hypot(*half)) + PEG_REFIT_REACH
    lo, hi = -JOIN_PEG_EDGE, depth - JOIN_PEG_TAPER[0]
    wall = v[(v[:, 2] >= lo) & (v[:, 2] <= hi) & (np.linalg.norm(v[:, :2], axis=1) <= reach)][:, :2]
    if len(wall) < 4 or hi <= lo:
        return m, ax, np.array([-ax[1], ax[0]]), half
    from .joinpieces import _min_rect
    d, (long, short), centre = _min_rect(wall)
    # Keep the given axis order: x along the side the peg's own axis names (sizes may swap for a near-square peg).
    if abs(float(d @ ax)) < abs(float(np.array([-d[1], d[0]]) @ ax)):
        d, sides = np.array([-d[1], d[0]]), np.array([short, long]) / 2
    else:
        sides = np.array([long, short]) / 2
    if float(d @ ax) < 0:
        d = -d
    # Measured far from the expected rectangle: something else was caught (keep the given frame).
    if np.any(np.abs(sides - half) > PEG_REFIT_TOL) or float(np.linalg.norm(centre)) > PEG_REFIT_TOL:
        return m, ax, np.array([-ax[1], ax[0]]), half
    shift = trimesh.transformations.translation_matrix([-centre[0], -centre[1], 0.0])
    return shift @ m, d, np.array([-d[1], d[0]]), sides


def _plate_move(parts: list[Part]) -> np.ndarray:
    """The translation moving `parts` to their XY centre, lowest point on z = 0."""
    v = np.vstack([p.vertices for p in parts])
    lo, hi = v.min(axis=0), v.max(axis=0)
    return trimesh.transformations.translation_matrix([-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, -lo[2]])


def with_tower(settings: dict | None) -> dict | None:
    """`settings` printing by layer with the prime tower. A figure of two or more filaments needs it: after a nozzle
    switch or a filament change the tower primes the nozzle before the part. Without it ("by object", or the tower
    off) the X2D went straight from a reload onto a 0.2 mm outer wall with a 2 mm prime, and a 22 mm Cyndaquil's
    walls starved into spaghetti twice (NOTES 31). Bambu prints no tower for a single filament, so this costs
    single-colour figures nothing."""
    if not settings:
        return settings
    return {**settings, "print_sequence": "by layer", "enable_prime_tower": "1"}


class PrintParts(list[Part]):
    """The parts a print pose turns, plus the pieces printed beside them on the same plate that stay as they stand
    (`fixed`: (name, parts) in print mm about their own XY centre, on z = 0). A figure printed apart on one plate
    (`ALL_PIECES`): the base turns, each moved piece stands on its peg. The pose model, the layer use, the printed
    filaments and the print file all read `fixed` (`fixed_pieces`)."""

    def __init__(self, parts: list[Part], fixed: list[tuple[str, list[Part]]], sequential: bool = False,
                 towers: bool = False) -> None:
        super().__init__(parts)
        self.fixed = fixed
        # Printed piece after piece (`Params.one_plate` BY_OBJECT or SPLICED where this engine can slice it so:
        # `plate_by_object`): each piece finished before the next, primed on its own pillar (seqprint.py) or, spliced,
        # round its own prime tower (`towers`, splice.py).
        self.sequential = sequential and bool(fixed)
        self.towers = self.sequential and towers


def fixed_pieces(parts: list[Part]) -> list[tuple[str, list[Part]]]:
    """The pieces printed beside `parts` that the pose does not turn (`PrintParts.fixed`; none for a plain list)."""
    return parts.fixed if isinstance(parts, PrintParts) else []


def is_sequential(parts: list[Part]) -> bool:
    """Whether a plate of pieces (`PrintParts`) prints by object."""
    return isinstance(parts, PrintParts) and parts.sequential


def plate_by_object(params: Params) -> bool:
    """Whether a plate of pieces prints by object: asked for (`Params.one_plate`) and sliced here, where the print
    file can be re-ordered after slicing (seqprint.py: a Bambu Studio CLI on this machine, so never in the browser).
    Elsewhere (the site's beambam slice, a project opened in Bambu Studio) the pillars would prime only the changes
    Bambu happens to print them first for, so those print by layer round the prime tower."""
    # TODO: the site slices through beambam (`print_project`); re-ordering its print file in the browser engine
    # (seqprint is pure Python) would let the site print by object too.
    return params.one_plate in (BY_OBJECT, SPLICED) and find_slicer() is not None


def apart_piece(session: Session, params: Params, final: list[Part], scale: float
                ) -> tuple[str, list[Part]] | None:
    """What a figure printed apart (`pieces_apart`) prints: the piece `Params.print_piece`, or for `ALL_PIECES` the
    base as `PrintParts` carrying the other pieces (`fixed`). None when not printing apart."""
    pieces = pieces_apart(session, params, final, scale)
    if pieces is None:
        return None
    if params.print_piece < 0:
        return pieces[0][0], PrintParts(pieces[0][1], pieces[1:], plate_by_object(params),
                                        towers=params.one_plate == SPLICED)
    return pieces[min(params.print_piece, len(pieces) - 1)]


def piece_names(session: Session, params: Params) -> list[str]:
    """The pieces a figure printed apart is printed as, in `Params.print_piece` order (empty when not apart)."""
    joined = session.joined(params) if params.join_apart else None
    if joined is None or not joined.moved:
        return []
    return [joined.base.name] + [mv.obj.name for mv in joined.moved]


def _write_print(session: Session, params: Params, final: list[Part], scale: float, out_path: Path,
                 settings: dict | None, made: dict | None = None, matches: list[SlotMatch] | None = None,
                 positions: list[tuple[float, float]] | None = None, by_object: bool = False,
                 pillar_tools: list[dict[float, list[int]] | None] | None = None,
                 splice_piece: int | None = None, splice_shift: float = 0.0) -> Path:
    """The Bambu 3MF printing `final` (cored and reinforced: `_print_parts`), by layer with the prime tower
    (`with_tower`): the figure, or printed apart the one piece `Params.print_piece` (`apart_piece`). `matches`:
    filaments renumbered to the user's slots (the import file). `positions`: copies (a plate of 10).
    `by_object`: a plate of pieces (`ALL_PIECES`) printed one piece after another (`seqprint`: spaced for the
    extruder, shortest first), each with a prime pillar built from `pillar_tools` (per piece in that order: the
    filaments of each layer in print order, from a first slice: `seqprint.layer_orders`; None or missing = no
    pillar). Only the local
    slice asks for it (`slice_variants`): it re-orders the sliced G-code so every change primes on a pillar.
    `splice_piece`: that piece of the plate alone, at its place in the by-object row, by layer with its own prime
    tower behind it (`_splice_tower`); `_slice_spliced` joins the pieces' slices into one job (splice.py).
    `splice_shift`: mm that piece (and its tower) moves along the row, away from the pieces before it (their slices
    reached further than planned: `_slice_spliced`)."""
    name = session.obj(params).name
    piece = apart_piece(session, params, final, scale)
    if piece is not None:
        name, final = piece
    pose = safe_pose(session, params, final)
    written, ext = _print_parts(session, params, final)
    if matches:
        written, ext = remap_parts(written, ext, matches)
    turn = None
    if pose is not None and any(pose.turn):
        # The build item turns the print (`printpose`); the parts stay upright, and the file says so, so opening the
        # export again stands the figure in the ball as before.
        turn = turn_matrix(pose.turn)
        made = {**(made or {}), PRINT_TURN: list(pose.turn)}
    fixed = fixed_pieces(final)
    copies = max(1, int(params.copies))
    if not fixed:
        if positions is None and copies > 1:
            positions = _figure_copies(written, turn, copies, settings or session.project.settings)
        return write_project(session.project, name, ext, written, out_path, positions=positions,
                             settings=with_tower(settings), made=made, turn=turn)
    # Every piece on one plate, one print by layer with the tower: the base as posed, each other piece on its peg.
    objects = [PlateObject(name, ext, written, [(0.0, 0.0)], turn)]
    for piece_name, parts in fixed:
        w, e = _print_parts(session, params, parts)
        if matches:
            w, e = remap_parts(w, e, matches)
        objects.append(PlateObject(piece_name, e, w, [(0.0, 0.0)]))
    if splice_piece is not None:
        # Spliced: the plate laid out as by object, then only this piece written, its tower behind it.
        st = with_tower(settings) if settings is not None else with_tower(session.project.settings)
        assert st is not None
        gap, rod = seqprint.clearance(st)
        gap += SPLICE_MARGIN
        objects = _sequence_order(objects, rod)
        for o, xys in zip(objects, _group_positions(objects, st, gap, copies)):
            o.positions = xys
        one = objects[splice_piece]
        tx, ty = _splice_tower(objects, splice_piece, st, gap)
        if splice_shift:
            one.positions = [(x + splice_shift, y) for x, y in one.positions]
            tx += splice_shift
            width, _ = plate_size(st)
            if _plate_box(one)[2] > width - PLATE_EDGE / 2 or tx + float(st.get("prime_tower_width", 35) or 35) > \
                    width - PLATE_EDGE / 2:
                raise ValueError(f"{one.name} does not fit on the plate clear of the pieces before it (their prime "
                                 "towers are wider than planned): print the plate by layer, or fewer copies")
        st = {**st, "wipe_tower_x": [f"{tx:.2f}", *list(st.get("wipe_tower_x") or [])[1:]],
              "wipe_tower_y": [f"{ty:.2f}", *list(st.get("wipe_tower_y") or [])[1:]]}
        return write_objects(session.project, one.name, [one], out_path, st, made)
    if by_object:
        if copies > 1:
            raise ValueError("copies of a plate printed by object would each need the extruder's clearance: print "
                             "it spliced or by layer")
        st = {**(settings if settings is not None else session.project.settings or {}), "print_sequence": "by object"}
        gap, rod = seqprint.clearance(st)
        objects = _sequence_order(objects, rod)
        lh = float(st.get("layer_height", 0.2) or 0.2)
        cell = seqprint.cell_size(st, lh)
        for o, orders in zip(objects, pillar_tools or []):
            if orders:
                o.parts = list(o.parts) + _pillar(o, orders, lh, cell)
        for o, xy in zip(objects, _row_positions(objects, st, gap)):
            o.positions = [xy]
        return write_objects(session.project, name, objects, out_path, st, made)
    tower = with_tower(settings) if settings is not None else with_tower(session.project.settings)
    for o, xys in zip(objects, _group_positions(objects, tower, copies=copies)):
        o.positions = xys
    return write_objects(session.project, name, objects, out_path, front_wipe_tower(tower), made)


def _figure_copies(parts: list[Part], turn: np.ndarray | None, copies: int,
                   settings: dict | None) -> list[tuple[float, float]]:
    """Plate XY of `copies` of a whole figure (`Params.copies`) in a grid on the plate, as it lies on the bed.
    ValueError when they do not fit."""
    v = np.vstack([p.vertices for p in parts if len(p.vertices)])
    if turn is not None:
        v = v @ turn.T
    size = np.ptp(v, axis=0)
    pos = grid_positions((float(size[0]), float(size[1])), copies, plate_size(settings))
    if pos is None:
        raise ValueError(f"{copies} copies do not fit on one plate")
    return pos


def _plate_box(o: PlateObject) -> tuple[float, float, float, float]:
    """(x0, y0, x1, y1) an object covers on the plate, all its copies (`item_transform`: a turned item is centred
    on its position, one placed as it stands sits at its own origin)."""
    lo, hi = _bed_extent(o)
    boxes = []
    for x, y in o.positions:
        if o.turn is not None:
            w, d = float(hi[0] - lo[0]), float(hi[1] - lo[1])
            boxes.append((x - w / 2, y - d / 2, x + w / 2, y + d / 2))
        else:
            boxes.append((x + float(lo[0]), y + float(lo[1]), x + float(hi[0]), y + float(hi[1])))
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def _splice_tower(objects: list[PlateObject], k: int, settings: dict, gap: float) -> tuple[float, float]:
    """Where piece `k`'s prime tower stands when the plate is spliced (front-left corner, `wipe_tower_x/y`): behind
    the piece (the next piece's nozzle load line runs along the front edge), and, across the row, never nearer the
    other pieces than the piece itself: within its own x span, or past its far edge (the first piece's tower
    reaches left, the others' right). ValueError when it does not fit on the plate."""
    tw = float(settings.get("prime_tower_width", 35) or 35)
    x0, _, x1, y1 = _plate_box(objects[k])
    width, depth = plate_size(settings)
    left = min(x0, x1 - tw) if k == 0 else x0
    if k > 0:
        prev = _plate_box(objects[k - 1])
        left = max(left, prev[2] + gap)
    # The X2D's right nozzle cannot reach x < 20.5 (`extruder_printable_area`): keep the tower within both.
    reach = 0.0
    for area in settings.get("extruder_printable_area") or []:
        try:
            reach = max(reach, min(float(p.split("x")[0]) for p in str(area).split(",")))
        except ValueError:
            continue
    y = y1 + TOWER_GAP
    if left < reach + PLATE_EDGE / 2 or left + tw > width - PLATE_EDGE / 2 or y + tw > depth - PLATE_EDGE / 2:
        raise ValueError(f"no room on the plate for {objects[k].name}'s prime tower behind it: print the plate by "
                         "object or by layer instead")
    return left, y


def _bed_extent(o: PlateObject) -> tuple[np.ndarray, np.ndarray]:
    """(lowest corner, highest corner) of an object's parts as they lie on the bed (turned: `PlateObject.turn`)."""
    v = np.vstack([p.vertices for p in o.parts if len(p.vertices)])
    if o.turn is not None:
        v = v @ o.turn.T
    return v.min(axis=0), v.max(axis=0)


def _sequence_order(objects: list[PlateObject], rod: float) -> list[PlateObject]:
    """Pieces printed by object in the plate's order (the base, the piece with the socket, first: the user's order
    for the Cyndaquil, body then flame), unless a piece but the last is taller than the gantry rod clears (`rod`: the
    printer's extruder clearance height); then the tallest goes last. ValueError when two are taller."""
    def height(o: PlateObject) -> float:
        lo, hi = _bed_extent(o)
        # A piece placed as it stands (no turn) is not lifted: its height is its top over the bed (z = 0).
        return float(hi[2] - (lo[2] if o.turn is not None else 0.0))
    ordered = list(objects)
    if any(height(o) > rod for o in ordered[:-1]):
        tallest = max(ordered, key=height)
        ordered = [o for o in ordered if o is not tallest] + [tallest]
    for o in ordered[:-1]:
        if height(o) > rod:
            raise ValueError(f"{o.name} is {height(o):.1f} mm tall: printed by object, every piece but the last must "
                             f"stay under the printer's {rod:.1f} mm clearance; print the plate by layer instead")
    return ordered


def _pillar(o: PlateObject, orders: dict[float, list[int]], layer_height: float,
            cell: float = seqprint.CELL) -> list[Part]:
    """The prime pillar of a piece printed by object (`seqprint`), as parts of its object: in front of it on the
    bed, from the bed up (a turned item is lifted onto the bed by its lowest point; one placed as it stands is not,
    so its bed is z = 0), turned back into the object's own frame. `orders`: the piece's filaments per layer in
    print order (solid where a change primes, sparse between)."""
    tools = {z: {t for t in seq if t >= 0} for z, seq in orders.items()}
    cells, bands = seqprint.pillar_bands(tools, layer_height, orders)
    if not cells:
        return []
    lo, _ = _bed_extent(o)
    bed = float(lo[2]) if o.turn is not None else 0.0
    corner = seqprint.pillar_corner(lo, bed, seqprint.pillar_depth(len(cells), cell))
    parts = seqprint.pillar_parts(cells, bands, corner, cell)
    if o.turn is None:
        return parts
    return [replace(p, vertices=p.vertices @ o.turn) for p in parts]


def _row_positions(objects: list[PlateObject], settings: dict | None,
                   gap: float = PIECE_GAP) -> list[tuple[float, float]]:
    """Plate XY for each object (one copy each) in a row across the plate centre, `gap` apart, as each lies on
    the bed (turned: `PlateObject.turn`). Raises ValueError when the row is wider than the plate."""
    widths, offsets = [], []
    for o in objects:
        lo, hi = _bed_extent(o)
        widths.append(float(hi[0] - lo[0]))
        # A turned item is centred on its position (`item_transform`); one placed as it stands sits at its own
        # origin, so the position is moved by its box centre (off the origin once a prime pillar stands beside it).
        offsets.append((0.0, 0.0) if o.turn is not None else (float(lo[0] + hi[0]) / 2, float(lo[1] + hi[1]) / 2))
    total = sum(widths) + gap * (len(widths) - 1)
    width, _ = plate_size(settings)
    if total > width - 2 * PLATE_EDGE:
        raise ValueError(f"the pieces side by side are {total:.0f} mm wide: more than the plate ({width:.0f} mm)")
    cx, cy = plate_centre(settings)
    out, x = [], cx - total / 2
    for w, (ox, oy) in zip(widths, offsets):
        out.append((x + w / 2 - ox, cy - oy))
        x += w + gap
    return out


def copy_grid(n: int) -> tuple[int, int]:
    """(columns, rows) of `n` copies of a piece on a plate: as square as it goes, columns first (4 -> 2 x 2)."""
    cols = max(1, math.ceil(math.sqrt(max(1, n))))
    return cols, max(1, math.ceil(max(1, n) / cols))


def _group_positions(objects: list[PlateObject], settings: dict | None, gap: float = PIECE_GAP,
                     copies: int = 1) -> list[list[tuple[float, float]]]:
    """Plate XY of every copy of each object: each object's `copies` in a `copy_grid` (`PIECE_GAP` apart) standing
    where `_row_positions` stands one copy, the groups `gap` apart across the plate centre (a spliced plate: each
    piece's copies print round its own tower, so only the groups need the extruder's clearance). ValueError when the
    row is wider or a group deeper than the plate."""
    copies = max(1, int(copies))
    if copies == 1:
        return [[xy] for xy in _row_positions(objects, settings, gap)]
    cols, rows = copy_grid(copies)
    cells = []
    for o in objects:
        lo, hi = _bed_extent(o)
        cells.append((float(hi[0] - lo[0]), float(hi[1] - lo[1])))
    # Stand-ins as wide and deep as each group lay the groups out as one copy each would be.
    groups = []
    for o, (w, d) in zip(objects, cells):
        gw, gd = cols * w + (cols - 1) * PIECE_GAP, rows * d + (rows - 1) * PIECE_GAP
        box = Part("group", 0, np.array([[-gw / 2, -gd / 2, 0.0], [gw / 2, gd / 2, 0.0], [0.0, 0.0, 1.0]]),
                   np.array([[0, 1, 2]]))
        groups.append(PlateObject(o.name, o.extruder, [box], [(0.0, 0.0)]))
        _, depth = plate_size(settings)
        if gd > depth - 2 * PLATE_EDGE:
            raise ValueError(f"{copies} copies of {o.name} are {gd:.0f} mm deep: more than the plate ({depth:.0f} mm)")
    out = []
    for o, (w, d), (gx, gy) in zip(objects, cells, _row_positions(groups, settings, gap)):
        lo, hi = _bed_extent(o)
        # A turned item is centred on its position; one placed as it stands sits at its own origin (`_row_positions`).
        ox, oy = (0.0, 0.0) if o.turn is not None else (float(lo[0] + hi[0]) / 2, float(lo[1] + hi[1]) / 2)
        xys = []
        for i in range(copies):
            c, r = i % cols, i // cols
            xys.append((gx + (c - (cols - 1) / 2) * (w + PIECE_GAP) - ox,
                        gy + ((rows - 1) / 2 - r) * (d + PIECE_GAP) - oy))
        out.append(xys)
    return out


def _paint_digest(parts: list[Part]) -> bytes:
    """`parts_digest` plus every part's paint and filament: what a print pose depends on."""
    h = hashlib.blake2b(parts_digest(parts), digest_size=16)
    for p in parts:
        h.update(f"{p.extruder}|{p.subtype}|{len(p.tri_extra)}".encode())
        for i, attrs in p.tri_extra.items():
            h.update(f"{i}:{attrs};".encode())
    return h.digest()


def _spool_inlets(session: Session, params: Params, n: int, settings: dict) -> list[int | None] | None:
    """The track-switch inlet each filament's spool feeds, as pokefit would print it (`spool_plan`), when a track
    switch feeds both nozzles; else None (no reloads to count)."""
    if not session.track_switch or tc.nozzle_count(settings) < 2:
        return None
    plan = session.spool_plan(params)
    if plan is None or len(plan.spools) < n:
        return None
    return [a.inlet for a in plan.spools[:n]]


def pose_model(session: Session, params: Params, final: list[Part]) -> PoseModel:
    """The pose estimator of `final` (the figure, or the piece printed apart): one per geometry, paint, nozzle pins,
    loaded spools' inlets and the settings layers and supports read. The POSE_MODELS_KEPT most recent are kept."""
    st = export_settings(session, params) or {}
    n = len(session.colours(params))
    allowed = None
    if params.nozzles and tc.nozzle_count(st) >= 2:
        allowed = [{params.nozzles[f] if f < len(params.nozzles) else 1} for f in range(n)]
    inlets = _spool_inlets(session, params, n, st)
    supports = params.supports != "off"
    # Hashing every painted triangle took ~110 ms on a 330k-triangle figure: once per parts list.
    fixed = [p for _, parts in fixed_pieces(final) for p in parts]
    if session._pose_digest is None or session._pose_digest[0] is not final:
        session._pose_digest = (final, _paint_digest(list(final) + fixed))
    key = (session._pose_digest[1], session.extruder(params), n, repr(allowed), repr(inlets), supports,
           is_sequential(final), isinstance(final, PrintParts) and final.towers,
           json.dumps({k: st.get(k) for k in ("layer_height", "initial_layer_print_height", "support_threshold_angle",
                                              "flush_volumes_matrix", "flush_multiplier", "nozzle_diameter")},
                      sort_keys=True))
    models = session._pose_models
    if key not in models:
        while len(models) >= POSE_MODELS_KEPT:
            models.pop(next(iter(models)))
        models[key] = PoseModel(list(final), session.extruder(params), n, st, allowed, inlets, supports, fixed,
                                is_sequential(final), isinstance(final, PrintParts) and final.towers)
        # A pose of a model no longer kept is never asked again: drop it (each pins its model's soup).
        live = [id(m) for m in models.values()]
        for k in [k for k, (m, _) in session._poses.items() if id(m) not in live]:
            del session._poses[k]
    session._pose_current = models[key]
    return models[key]


def print_pose(session: Session, params: Params, final: list[Part]) -> PrintPose:
    """How `final` (the figure, or the piece printed apart) lies on the bed: `Params.print_turn`, or the automatic
    pose (`printpose.choose`: the fastest needing no more support than upright, when it saves enough). A flexi stays
    upright unless turned by hand (its joints are made for the way it was designed to print). Cached per pose
    model and request."""
    model = pose_model(session, params, final)
    requested = tuple(params.print_turn) if params.print_turn is not None else None
    key = (id(model), requested, session.obj(params).flexi is not None)
    if key not in session._poses or session._poses[key][0] is not model:
        if len(session._poses) > 8:
            session._poses.clear()
        session._poses[key] = (model, choose_pose(model, requested, upright_only=key[2]))
    return session._poses[key][1]


def safe_pose(session: Session, params: Params, final: list[Part]) -> PrintPose | None:
    """`print_pose`, or None (print upright) when it fails: a pose is an optimisation and must never stop an analysis
    or an export. The error is kept for the "Print pose" check (`Session._pose_error`)."""
    try:
        pose = print_pose(session, params, final)
    except Exception as e:                                       # noqa: BLE001 (any engine failure: upright)
        logging.getLogger(__name__).exception("print pose failed; printing upright")
        session._pose_error = f"{type(e).__name__}: {e}"
        return None
    session._pose_error = None
    return pose


def pose_check(session: Session, params: Params, final: list[Part], scale: float,
               pose: dict[str, Any] | None) -> Check | None:
    """The report's "Print pose" check: how the print lies on the bed and what that costs, warn when the pose has
    warnings (empty layers, pieces in mid-air, little bed contact) or could not be worked out (then it prints
    upright). None for an upright one-colour print nobody turned (nothing to say)."""
    if pose is None and session._pose_error is None and params.print_turn is not None and scale > 0:
        piece = apart_piece(session, params, final, scale)
        p = safe_pose(session, params, piece[1] if piece is not None else final)
        pose = p.to_dict() if p is not None else None
    if session._pose_error is not None and pose is None:
        return Check("pose", "Print pose", "warn",
                     f"Could not work out how it lies on the bed ({session._pose_error}): it prints upright.")
    if pose is None:
        return None
    e, u = pose["estimate"], pose["upright"]
    how = pose_name(pose["turn"]) + (" (chosen automatically)" if pose["auto"] else "")
    text = f"Prints {how}: about {_hours(e['seconds'])}"
    if abs(e["seconds"] - u["seconds"]) >= 60:          # a turn that changes the time: say against what
        text += f" against {_hours(u['seconds'])} upright"
    warnings = list(e.get("warnings") or [])
    text += "." + "".join(f" It {w}." for w in warnings)
    text += _one_plate_note(session, params, final, scale, float(e["seconds"]))
    return Check("pose", "Print pose", "warn" if warnings else "info", text, round(e["seconds"]))


def _one_plate_note(session: Session, params: Params, final: list[Part], scale: float, seconds: float) -> str:
    """Printed apart on one plate (`ALL_PIECES`): what one print per piece would take instead, each in its own
    automatic pose. On one plate every piece's colours join the layers it shares with the others (the Cyndaquil's
    flame beside its body: Bambu 297 min against 131 + 35 min apart), so the user should see both."""
    if not params.join_apart or params.print_piece >= 0 or scale <= 0:
        return ""
    names = piece_names(session, params)
    times = []
    # The plate's model stays the current one (a running "Fastest" search on it must not turn stale).
    current, error = session._pose_current, session._pose_error
    try:
        for i in range(len(names)):
            one = replace(params, print_piece=i, print_turn=None)
            piece = apart_piece(session, one, final, scale)
            pose = safe_pose(session, one, piece[1]) if piece is not None else None
            if pose is None:
                return ""
            times.append(pose.estimate.seconds)
    finally:
        session._pose_current, session._pose_error = current, error
    if not times:
        return ""
    each = " + ".join(_hours(t) for t in times)
    if plate_by_object(params):
        how = "round its own prime tower" if params.one_plate == SPLICED else "primed on a pillar beside it"
        return f" The {len(names)} pieces print one after another, each {how} (pieces alone: {each})."
    return (f" All {len(names)} pieces print together; one print per piece would take {each}"
            f" ({_hours(sum(times))} in all, {_hours(abs(seconds - sum(times)))} "
            f"{'less' if sum(times) < seconds else 'more'}).")


def _hours(seconds: float) -> str:
    """4h 19m / 42 min (the UI's formatDuration)."""
    m = int(round(seconds / 60))
    return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m} min"


def _pose_key(params: Params) -> str:
    """What the parts a pose turns depend on: every setting but the pose itself."""
    return json.dumps({k: v for k, v in asdict(params).items() if k != "print_turn"}, sort_keys=True, default=str)


def _pose_final(session: Session, params: Params) -> list[Part]:
    """The parts a print pose turns (the figure, or the piece printed apart) for `params`, reusing the last
    analysis when only the pose differs (the UI asks for estimates while a slider moves)."""
    key = _pose_key(params)
    hit = session._pose_final
    if hit is not None and hit[0] == key:
        return hit[1]
    rep, final = analyse(session, replace(params, print_turn=[0.0, 0.0, 0.0]), printing=False)
    scale = float(rep.fit["scale"])
    piece = apart_piece(session, params, final, scale) if scale > 0 else None
    out = piece[1] if piece is not None else final
    session._pose_final = (key, out)
    return out


def pose_estimate(session: Session, params: Params, turn: list[float] | None = None,
                  quick: bool = False, sliced: list[float] | None = None) -> dict[str, Any]:
    """The predicted print time of a pose (`printpose.PoseEstimate`, dict) for the live readout: `turn` (None: the
    pose `params` prints with: `print_turn`, else the automatic one), with upright's for comparison. `quick`: the
    thinned soup (while a slider moves); exact otherwise. `sliced`: the turn of the user's slice of this print: its
    exact estimate comes back as `at_slice`, so the page shows totals from the slice (`anchoredSeconds`: the slice's
    time plus this pose's estimate minus the sliced pose's). {} for a figure that does not fit."""
    final = _pose_final(session, params)
    if not final:
        return {}
    model = pose_model(session, params, final)
    upright = model.estimate((0.0, 0.0, 0.0))
    auto = turn is None and params.print_turn is None
    if turn is None:
        est = print_pose(session, params, final).estimate
    else:
        est = model.estimate(normal_turn(turn), quick)
    return {"estimate": est.to_dict(), "upright": upright.to_dict(), "auto": auto,
            "more_support": _pose_more_support(est, upright), "layer_height": model.lh,
            "flexi": session.obj(params).flexi is not None, "model": model.serial,
            "support_angle": model.support_angle,
            "plate": _pose_plate(session, params),
            **({"at_slice": model.estimate(normal_turn(sliced)).to_dict()} if sliced is not None else {})}


def _pose_plate(session: Session, params: Params) -> list[dict[str, Any]]:
    """`plate_layout` for the pose readout (cached with the parts it turns: `_pose_final`)."""
    if not params.join_apart or params.print_piece >= 0:
        return []
    hit = session._pose_plate
    key = _pose_key(params)
    if hit is None or hit[0] != key:
        rep, final = analyse(session, replace(params, print_turn=[0.0, 0.0, 0.0]), printing=False)
        hit = (key, plate_layout(session, params, final, float(rep.fit["scale"])))
        session._pose_plate = hit
    return hit[1]


def _pose_more_support(est: Any, upright: Any) -> bool:
    from .printpose import SUPPORT_SLACK
    return bool(est.support_mm2 > upright.support_mm2 * SUPPORT_SLACK[0] + SUPPORT_SLACK[1])


SEARCH_KEEP = 2         # pose searches a session keeps (the newest)


def pose_search_start(session: Session, params: Params) -> dict[str, Any]:
    """Start the "Fastest" search (`printpose.search` over SEARCH_DIRECTIONS up directions) for the pose model of
    `params`; the page then calls `pose_search_step` until it finishes, so other calls interleave and Cancel is
    just not calling again. Returns {"search": id}."""
    final = _pose_final(session, params)
    if not final:
        raise ValueError("the figure does not fit: nothing to turn")
    model = pose_model(session, params, final)
    sid = uuid.uuid4().hex[:12]
    while len(session._searches) >= SEARCH_KEEP:
        session._searches.pop(next(iter(session._searches)))
    budget = StepBudget()
    session._searches[sid] = (pose_search_gen(model, current=params.print_turn, step_seconds=budget), model, budget)
    return {"search": sid}


SEARCH_BUDGET_MS = (20, 2000)    # pose_search_step: the step lengths a caller may ask for (ms)


def pose_search_step(session: Session, search_id: str, budget_ms: int | None = None) -> dict[str, Any]:
    """Advance a search by about `budget_ms` (None: `printpose.STEP_SECONDS`; clamped to SEARCH_BUDGET_MS):
    {"done", "total", "finished", "best", "shortlist"} (shortlist on the last step). An unknown or finished id
    answers finished with no result."""
    entry = session._searches.get(search_id)
    if entry is None:
        return {"done": 0, "total": 0, "finished": True, "best": None, "shortlist": None, "unknown": True}
    gen, model, budget = entry
    if budget_ms is not None:
        budget.seconds = min(max(float(budget_ms), SEARCH_BUDGET_MS[0]), SEARCH_BUDGET_MS[1]) / 1000
    if session._pose_current is not None and session._pose_current is not model:
        # The paint, a setting or the spools changed since it started: its times are for another print.
        session._searches.pop(search_id, None)
        return {"done": 0, "total": 0, "finished": True, "best": None, "shortlist": None, "stale": True}
    try:
        prog = next(gen)
    except StopIteration:
        session._searches.pop(search_id, None)
        return {"done": 0, "total": 0, "finished": True, "best": None, "shortlist": None, "unknown": True}
    out = {**prog.to_dict(), "model": model.serial}
    if prog.shortlist is not None:
        session._searches.pop(search_id, None)
        session._shortlist = (model, prog.shortlist)
    return out


MERGE_DELTA_E = NEW_SLOT_DELTA_E   # pose_savings offers printing two colours this close as one
FASTER_LAYERS = (0.24, 0.28)       # pose_savings: thicker layers it prices


FACE_FLAT_DEG = 5.0      # pose_for_face: faces within this of the flat area's mean normal belong to it
FACE_PASSES = 4          # pose_for_face: re-centre on the area's mean normal at most this often
FACE_SEED_EDGES = 3.0    # pose_for_face: the first reference averages the triangles this many edges round the tap


def pose_for_face(session: Session, params: Params, point: list[float], normal: list[float] | None) -> dict[str, Any]:
    """"Lay a face down": the turn that puts the flat area under a tap (figure frame, scale 1, as `pick`) on the bed.
    The area is the tapped triangle and every triangle joined to it whose normal is within FACE_FLAT_DEG of the
    area's area-weighted mean normal (found from the tapped triangle in a few passes; each compares with one fixed
    reference, so a gentle curve does not drift round); that mean normal points down. One triangle's normal tilts a facetted flat face by its noise. {turn, normal, faces, area_mm2 (file mm²)}."""
    session.use_simplify(params.simplify)
    parts = session.base_parts(params)
    pi, fi, _ = pick_face(parts, np.asarray(point, float)[:3],
                          None if normal is None else np.asarray(normal, float)[:3], trees=_pick_trees_for(session, params))
    if pi < 0:
        raise ValueError("no triangle near that point")
    topo = session.topology(params)
    if pi >= len(topo):
        raise ValueError("That is the flat base under the figure: it already lies on the floor.")
    t = topo.part(pi)
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    n = t.n_faces
    cos_tol = float(np.cos(np.radians(FACE_FLAT_DEG)))
    # Start from the tapped triangle, then re-centre on the area's own mean normal: a noisy tapped triangle (a
    # facetted scan) is itself several degrees off the face it belongs to.
    # The first reference: the mean normal of the triangles within a few edge lengths of the tap that face the same
    # side (within 30 degrees), so one noisy triangle does not set it.
    reach = FACE_SEED_EDGES * float(np.sqrt(2.0 * max(float(t.areas[fi]), 1e-12)))
    local = np.asarray(t.tree.query_ball_point(t.centroids[fi], reach), np.int64)
    local = local[t.normals[local] @ t.normals[fi] >= np.cos(np.radians(30.0))]
    weighted = (t.normals[local] * t.areas[local, None]).sum(axis=0)
    norm = float(np.linalg.norm(weighted))
    down = weighted / norm if norm > 1e-12 else t.normals[fi]
    area = np.zeros(n, bool)
    for _ in range(FACE_PASSES):
        near = t.normals @ down >= cos_tol
        near[fi] = True
        pairs = t.pairs[near[t.pairs[:, 0]] & near[t.pairs[:, 1]]]
        graph = coo_matrix((np.ones(len(pairs), np.int8), (pairs[:, 0], pairs[:, 1])), shape=(n, n))
        _, label = connected_components(graph, directed=False)
        # The flat piece reaching furthest into the tap's neighbourhood (by area there), not only the tapped
        # triangle's own: a bump round the tapped triangle can cut it off from the face it lies on.
        here = local[near[local]]
        if len(here):
            share = np.bincount(label[here], weights=t.areas[here])
            pick = int(np.argmax(share))
        else:
            pick = int(label[fi])
        grown = (label == pick) & near
        weighted = (t.normals[grown] * t.areas[grown, None]).sum(axis=0)
        norm = float(np.linalg.norm(weighted))
        if norm <= 1e-12:
            break
        down, settled = weighted / norm, bool((grown == area).all())
        area = grown
        if settled:
            break
    return {"turn": list(normal_turn(turn_for_up(-down))), "normal": [round(float(v), 5) for v in down],
            "faces": int(area.sum()), "area_mm2": round(float(t.areas[area].sum()), 2)}  # file mm²


def pose_savings(session: Session, params: Params, turn: list[float] | None = None,
                 slots: list[int] | None = None, nozzles: list[int] | None = None) -> dict[str, Any]:
    """What would make the print of `turn` (None: the pose it prints with) faster, each way with its predicted
    time: {"now": PoseEstimate dict, "options": [{"kind", "title", "detail", "seconds" (total with it), "saves_s",
    "apply" (Params fields to set; None for something done by hand), "moves", "slots", "nozzles"}]} sorted by
    saving, only ways saving at least INLET_SAVE_S. Kinds:
      - spools / nozzles / move: the track-switch ways of `inlet_advice` (other loaded spools, another nozzle split,
        moving a spool by hand), for the spools `slots` (None: those pokefit would print from) and `nozzles`
        (None: the estimated split);
      - merge: print filament f in filament g's colour (CIE76 within MERGE_DELTA_E, same material): one colour
        fewer. Changes how the figure looks, so it is offered, never applied for the user (the UI lists it last);
      - layer: thicker layers (FASTER_LAYERS above the current height);
      - pose: the fastest pose a finished "Fastest" search found, when it is not this one.
    Nothing here changes the print: the user picks."""
    final = _pose_final(session, params)
    if not final:
        return {"now": None, "options": []}
    model = pose_model(session, params, final)
    t = normal_turn(turn) if turn is not None else print_pose(session, params, final).turn
    now = model.estimate(t)
    use = model.layer_use(t)
    options: list[dict[str, Any]] = []
    st = export_settings(session, params) or {}
    colours = session.colours(params)
    n = use.shape[1]
    printed = [f for f in range(n) if use[:, f].any()]

    def add(kind: str, title: str, detail: str, total: float, apply: dict[str, Any] | None,
            **extra: Any) -> None:
        saves = now.seconds - total
        if saves >= INLET_SAVE_S:
            options.append({"kind": kind, "title": title, "detail": detail, "seconds": round(total),
                            "saves_s": round(saves), "apply": apply, "moves": [], "slots": None, "nozzles": None,
                            **extra})

    # Track-switch ways, for the spools as they would print.
    if slots is None and session.ams:
        plan = session.spool_plan(params)
        slots = [a.slot for a in plan.spools] if plan is not None else None
    if slots is not None and session.track_switch and tc.nozzle_count(st) >= 2:
        advice = _inlet_options(session, params, use, st, slots, nozzles if nozzles is not None else now.nozzle_of)
        for o in advice.get("options", []):
            if o["kind"] == "keep":
                continue
            # The option's colour-change time against the estimate's (same model): the total moves by the difference.
            total = now.seconds - (advice["seconds"] - o["seconds"])
            apply = None
            if o["kind"] == "spools":
                apply = {"slots": o["slots"], "nozzles": o["nozzles"]}
            elif o["kind"] == "nozzles":
                apply = {"nozzles": o["nozzles"]}
            add(o["kind"], o["title"], o["detail"], total, apply, moves=o["moves"], slots=o["slots"],
                nozzles=o["nozzles"])

    # One colour fewer: filament f printed in filament g's colour (same material, close colour).
    kinds = _filament_kinds(session, params, n)
    for f in printed:
        for g in printed:
            if f == g or kinds[f] != kinds[g]:
                continue
            cf = colours[f] if f < len(colours) else "#808080"
            cg = colours[g] if g < len(colours) else "#808080"
            de = delta_e(cf, cg)
            # Offered one way round: the filament printing fewer layers takes the other's colour.
            if de > MERGE_DELTA_E or (int(use[:, f].sum()), f) > (int(use[:, g].sum()), g):
                continue
            merged = use.copy()
            merged[:, g] |= merged[:, f]
            merged[:, f] = False
            est = model.time_of_use(merged)
            area = model.filament_area(f)
            add("merge", f"Print filament {f + 1} in filament {g + 1}'s colour",
                f"ΔE {de:.0f}; {area:.0f} mm² ({100 * area / max(model.total_area, 1e-9):.0f} % of the surface) "
                "changes colour: one colour fewer to change between.",
                now.seconds - now.tower_s - now.change_s - now.switch_s - now.reload_s + est, {"merge": [f + 1, g + 1]},
                delta_e=round(de, 1), colour_from=cf, colour_to=cg, area_mm2=round(area, 1),
                area_share=round(area / max(model.total_area, 1e-9), 4))

    # Thicker layers.
    for lh in FASTER_LAYERS:
        if lh > model.lh + 1e-6:
            e = model.estimate_at_layer(t, lh)
            add("layer", f"{lh:.2f} mm layers",
                f"{e.layers} layers instead of {now.layers}: fewer layers mixing colours, steps show more on a small "
                "figure.", e.seconds, {"layer_height": lh})

    # The fastest pose a finished search found for this model.
    if session._shortlist is not None and session._shortlist[0] is model and session._shortlist[1]:
        best = session._shortlist[1][0].estimate
        if angle_between_turns(best.turn, t) > 1.0:
            add("pose", "Lay it the fastest way",
                f"{pose_name(best.turn)}: {best.changes} filament changes, {best.layers} layers"
                + (" (needs more support than upright)" if session._shortlist[1][0].more_support else "") + ".",
                best.seconds, {"print_turn": list(best.turn)})
    options.sort(key=lambda o: (o["kind"] == "merge", -o["saves_s"]))
    # A two-nozzle printer whose spools were never read: the spool / nozzle / move ways are unknown, not absent.
    spools_unread = not session.ams and tc.nozzle_count(st) >= 2 and len(printed) >= 2
    return {"now": now.to_dict(), "options": options, "spools_unread": spools_unread}


def _filament_kinds(session: Session, params: Params, n: int) -> list[str]:
    """The material each filament prints in: its spool's when the printer was read, else the same for all."""
    plan = session.spool_plan(params) if session.ams else None
    if plan is None:
        return ["?"] * n
    return [plan.spools[f].type if f < len(plan.spools) else "?" for f in range(n)]


def _obj_info(session: Session, obj: FigureObject, params: Params) -> dict[str, Any]:
    return {"id": obj.id, "name": obj.name, "faces": obj.face_count,
            # The object picked, and the file's pieces plugged into it (joinpieces.py): each found piece with
            # whether it is joined, so the UI can offer to leave them apart.
            "chosen": session.chosen(params).id,
            "joins": _join_info(session, params),
            # Printed apart: the pieces, one print each (`Params.print_piece` indexes them).
            "pieces": piece_names(session, params),
            # A plate of pieces prints by object here (`plate_by_object`: asked, and this engine can slice it so).
            "plate_by_object": plate_by_object(params),
            # Triangles in the file itself: the UI's Simplify levels are shares of this.
            "file_faces": obj.simplified.faces_before if obj.simplified else obj.face_count,
            # Triangles before and after the import's simplify step, and how far the surface moved (file mm).
            "simplified": obj.simplified.to_dict() if obj.simplified else None,
            # What the import's repair fixed (repair.RepairInfo), None when the mesh was sound.
            "repaired": obj.repaired.to_dict() if obj.repaired else None,
            # Pockets of an earlier export, filled as it loaded: centres in the figure frame at scale 1 (x, y; the UI
            # places the magnets there, times the scale). Empty when the figure is turned off its base.
            "old_pockets": session.old_pockets(params),
            # The base settings a pokefit export was made with (`made_with`): the UI opens it with them. None otherwise.
            "made_with": _made_with(session),
            # A flexi's links (flexi.FlexiInfo, file mm): left out of the fit, the conform step and the pockets.
            "flexi": obj.flexi.to_dict(1.0) if obj.flexi is not None else None,
            "parts": [{"name": p.name, "extruder": p.extruder or session.extruder(params), "faces": len(p.faces),
                       "painted": len(p.tri_extra)} for p in session.figure_parts(params)],
            "colours": session.colours(params), "file_colours": session.project.colours,
            # glTF colour: the automatic filament count and the count in use (None for other files).
            # "auto": the count used when none is chosen (best value, else the file's own palette).
            "texture_colours": None if session.project.texture is None else {
                "auto": _auto_count(session, params),
                "count": params.texture_colours or _auto_count(session, params), "max": MAX_PICK,
                "details": params.texture_details, "max_details": MAX_DETAILS},
            "objects": [{"id": o.id, "name": o.name, "faces": o.face_count} for o in session.project.objects]}


def _auto_count(session: Session, params: Params) -> int:
    assert session.project.texture is not None
    return session.auto_texture_count(params) or session.project.texture.auto_count


def _ball_info(cavity: Cavity, steel: Steel) -> dict[str, Any]:
    z, r = cavity.profile(160)
    s = cavity.scale
    return {"scale": s, "r_inner": cavity.r_inner, "r_outer": cavity.ball.r_outer * s,
            "inner_diameter": 2 * cavity.r_inner, "native_r_inner": cavity.ball.r_inner,
            "floor_z": cavity.floor_z, "seat_z": cavity.seat_z, "top_z": cavity.top_z,
            "ring_span": cavity.ball.ring_span * s, "ring_h": [h * s for h in cavity.ball.ring_h],
            "ring_r": [x * s for x in cavity.ball.ring_r], "aperture": cavity.ball.aperture * s,
            "profile_z": z.tolist(), "profile_r": r.tolist(), "steel": steel.to_dict(),
            "floor_diameter": cavity.seat_diameter, "floor_radius": cavity.floor_radius,
            "annulus": list(steel.annulus(4.18)), "clearance": cavity.clearance}


# ------------------------------------------------------------------ outputs


def face_colours(part: Part, colours: list[str], default_extruder: int) -> np.ndarray:
    """Extruder index (1-based) per face: paint wins, else the part's, else the object's."""
    base = part.extruder or default_extruder
    ext = np.full(len(part.faces), base, np.int64)
    if part.tri_extra:
        faces, ids, uniq = distinct_attrs(part.tri_extra)
        maj = np.asarray([fp.majority if (fp := attr_paint(a)) is not None else 0 for a in uniq], np.int64)
        own = maj[ids] > 0
        ext[faces[own]] = maj[ids][own]
    return ext


def map_filament(n: int, colour_map: list[int] | None) -> int:
    """Filament `n` of the file as it prints after colours were removed (`Params.colour_map`)."""
    return colour_map[n - 1] if colour_map and 1 <= n <= len(colour_map) else n


def remap_filaments(parts: list[Part], colour_map: list[int], default_extruder: int) -> list[Part]:
    """Copies of `parts` with every filament number n (paint states, split paint exactly; the part's filament,
    made explicit) replaced by `colour_map[n - 1]`."""
    mapping = {n: m for n, m in enumerate(colour_map, start=1) if m != n}
    out = []
    for p in parts:
        ext = map_filament(p.extruder or default_extruder, colour_map)
        extra: dict[int, str] = {}
        done: dict[str, str] = {}
        for i, attrs in p.tri_extra.items():
            if attrs not in done:
                fp = attr_paint(attrs)
                done[attrs] = attrs if fp is None or not mapping else attrs.replace(
                    f'paint_color="{fp.code}"', f'paint_color="{remap_states(fp.code, mapping)}"')
            extra[i] = done[attrs]
        out.append(Part(p.name, ext, p.vertices, p.faces, extra, p.subtype))
    return out


def cored(parts: list[Part], default_extruder: int, core: int | None) -> tuple[list[Part], int]:
    """`parts` (and the object's filament) printing their inside in filament `core`, the surface unchanged: every
    unpainted triangle, and every unpainted piece of a split one, is painted the filament it showed (its part's, else
    the object's), then each part's own filament becomes `core`. Bambu prints a part's filament past the paint depth
    (`mmu_segmented_region_max_width`). Modifier volumes are kept as they are (a filament there recolours the solid
    inside them). Unchanged when `core` is None or already the filament everything inherits."""
    if core is None or all(p.subtype == "modifier_part" or (p.extruder or default_extruder) == core for p in parts):
        return parts, default_extruder if core is None else core
    out = []
    for p in parts:
        base = p.extruder or default_extruder
        if p.subtype == "modifier_part" or base == core:
            out.append(p)
            continue
        whole = f'paint_color="{encode_tree(base)}"'
        extra: dict[int, str] = {}
        done: dict[str, str] = {}
        for i, attrs in p.tri_extra.items():
            if attrs not in done:
                fp = attr_paint(attrs)
                done[attrs] = (f"{attrs} {whole}".strip() if fp is None else attrs.replace(
                    f'paint_color="{fp.code}"', f'paint_color="{remap_states(fp.code, {}, base)}"'))
            extra[i] = done[attrs]
        for i in np.setdiff1d(np.arange(len(p.faces)), np.fromiter(p.tri_extra, np.int64, len(p.tri_extra))):
            extra[int(i)] = whole
        out.append(Part(p.name, core, p.vertices, p.faces, extra, p.subtype, dict(p.settings)))
    return out, core


def painted_mesh(part: Part, default_extruder: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """(vertices, faces, extruder per face, source triangle per face) with split paint drawn as its sub-triangles,
    so the preview shows brush strokes and texture-derived colour edges as the slicer will print them. The drawn
    triangles are not the part's (unsplit ones first, then each split one's sub-triangles): `source` maps them back."""
    ext = face_colours(part, [], default_extruder)
    split: list[int] = []
    if part.tri_extra:
        faces, ids, uniq = distinct_attrs(part.tri_extra)
        is_split = np.asarray([(fp := attr_paint(a)) is not None and fp.whole is None for a in uniq], bool)
        split = faces[is_split[ids]].tolist()
    if not split:
        return part.vertices, part.faces, ext, np.arange(len(part.faces), dtype=np.int64)
    base = part.extruder or default_extruder
    keep = np.ones(len(part.faces), bool)
    keep[split] = False
    tris, states = [], []
    if len(_LEAVES) > MAX_LEAVES:
        _LEAVES.clear()
    for i in split:
        code = part.tri_extra[i].split('paint_color="', 1)[1].split('"', 1)[0]
        corners = part.vertices[part.faces[i]]
        key = (code, corners.tobytes())
        if key not in _LEAVES:
            lv = leaves(parse_tree(code), list(corners))
            _LEAVES[key] = (np.asarray([t for t, _ in lv], np.float64).reshape(-1, 3, 3),
                            np.asarray([st for _, st in lv], np.int64))
        t, st = _LEAVES[key]
        tris.append(t)
        states.append(st)
    sub = np.concatenate(tris).reshape(-1, 3)
    n = len(part.vertices)
    sub_faces = np.arange(n, n + len(sub), dtype=part.faces.dtype).reshape(-1, 3)
    sub_ext = np.concatenate(states)
    source = np.concatenate([np.flatnonzero(keep), np.repeat(np.asarray(split, np.int64), [len(s) for s in states])])
    return (np.vstack([part.vertices, sub]), np.vstack([part.faces[keep], sub_faces]),
            np.concatenate([ext[keep], np.where(sub_ext == 0, base, sub_ext)]), source)


# Sub-triangles of split paint (`painted_mesh`) by (paint code, the triangle's corners): each paint step redraws the
# preview, and decoding every split triangle of every earlier stroke again made each step slower than the last.
_LEAVES: dict[tuple[str, bytes], tuple[np.ndarray, np.ndarray]] = {}
MAX_LEAVES = 200_000


# Overlap clipping by part geometry (`parts_digest`): a colour edit clips the same shapes again.
_CLIPS: dict[bytes, list[tuple[np.ndarray, np.ndarray] | None]] = {}


def _clipped_geometry(parts: list[Part]) -> list[tuple[np.ndarray, np.ndarray] | None]:
    """Per part, its (vertices, faces) after `clip_overlaps`, or None when clipping leaves it as it is."""
    key = parts_digest(parts)
    if key in _CLIPS:
        return _CLIPS[key]
    out: list[tuple[np.ndarray, np.ndarray] | None] = []
    done: list[tuple[Part, Any]] = []
    for part in parts:
        res = None
        lo, hi = part.vertices.min(axis=0), part.vertices.max(axis=0)
        if part.subtype == "normal_part":
            try:
                base = to_manifold(merged(part))
                man = base
                for prev, pman in done:
                    plo, phi = prev.vertices.min(axis=0), prev.vertices.max(axis=0)
                    if np.all(phi >= lo) and np.all(plo <= hi):
                        man = man - pman
                if abs(man.volume() - base.volume()) > 1e-6:
                    m = from_manifold(man)
                    res = repaired(np.asarray(m.vertices, np.float64), np.asarray(m.faces, np.int64))
                done.append((part, base))
            except RuntimeError:
                pass
        out.append(res)
    _evict(_CLIPS)
    _CLIPS[key] = out
    return out


def clip_overlaps(parts: list[Part]) -> list[Part]:
    """What the slicer prints for overlapping parts: each part minus all earlier ones.

    Bambu/Prusa clip multi-part objects in list order — the 2nd part is clipped
    by the 1st, the 3rd by the 1st and 2nd — so an eye listed before the body
    keeps its colour even though the body mesh encloses it. Parts that are not
    valid solids are left as they are.
    """
    return [part if g is None else remesh_part(part, trimesh.Trimesh(g[0], g[1], process=False))
            for part, g in zip(parts, _clipped_geometry(parts))]


REGION_PALETTE = 64          # "show regions" colours, reused cyclically (a figure can have thousands of regions)
REGION_OTHER = "#5a6270"     # parts taps cannot paint (the conform step's flat base)


@dataclass
class PreviewMeshes:
    """What the 3D preview draws: per part (vertices, faces) and a colour key per face, plus a geometry hash."""
    meshes: list[tuple[np.ndarray, np.ndarray]]
    keys: list[np.ndarray]           # per face: 1-based filament, or (regions) region id, -1 = REGION_OTHER
    signature: str
    # Per drawn face, the part's own triangle it shows (split paint is drawn as sub-triangles, overlapping parts are
    # clipped): what a highlight of the part's triangles (`view_faces`) draws.
    sources: list[np.ndarray]


def _preview_meshes(session: Session, params: Params, regions: tuple[str, float] | None) -> PreviewMeshes:
    """The preview's parts at scale 1 in the figure frame, cached for the last setting (the
    glTF and the face colours of one view are asked for one after the other)."""
    pad = None if regions else session.pads(params)
    key = json.dumps([session._key(params), session.texture_count(params), params.texture_details, params.paint,
                      regions, digest(pad.vertices, pad.faces).hex() if pad is not None else None],
                     sort_keys=True, default=str)
    hit = session._preview.get(key)
    if hit is not None:
        return hit
    obj = session.obj(params)
    unit = session.base_parts(params) if regions else session.figure_parts(params)
    named = session.painted_parts(params)             # the triangles a highlight names (`sources`)
    meshes: list[tuple[np.ndarray, np.ndarray]] = []
    keys: list[np.ndarray] = []
    sources: list[np.ndarray] = []
    if regions:
        # Overlap clipping re-meshes parts and loses the face order the region labels need: skip it here.
        topo = session.topology(params)
        mode = "part" if regions[0] in ("brush", "stamp") else regions[0]   # no fixed regions: show parts
        for pi, part in enumerate(unit):
            meshes.append((part.vertices, part.faces))
            sources.append(np.arange(len(part.faces), dtype=np.int64))
            if mode == "shape":                 # the shape map is drawn per vertex (`preview_faces`)
                keys.append(np.where(np.arange(len(part.faces)) >= 0, 0 if pi < len(topo) else -1, 0))
            else:
                keys.append(topo.labels(pi, mode, regions[1]) if pi < len(topo)
                            else np.full(len(part.faces), -1, np.int64))
    else:
        for pi, clipped in enumerate(clip_overlaps(unit)):
            pv, pf, ext, src = painted_mesh(clipped, session.extruder(params))
            own = named[pi] if pi < len(named) else unit[pi]
            if clipped is not own:
                src = _nearest_faces(own, clipped)[src]           # re-meshed (clip, strengthen): by position
            meshes.append((pv, pf))
            keys.append(ext)
            sources.append(src)
    sig = hashlib.blake2b(b"".join(digest(v, f) for v, f in meshes), digest_size=12).hexdigest()
    out = PreviewMeshes(meshes, keys, sig, sources)
    session._preview.clear()
    session._preview[key] = out
    return out


def _nearest_faces(part: Part, other: Part) -> np.ndarray:
    """Per triangle of `other` (a re-meshed copy of `part`), the triangle of `part` whose centre is nearest its own."""
    from scipy.spatial import cKDTree

    if not len(part.faces):
        return np.full(len(other.faces), -1, np.int64)
    _, idx = cKDTree(part.vertices[part.faces].mean(axis=1)).query(other.vertices[other.faces].mean(axis=1))
    return np.asarray(idx, np.int64)


def view_faces(session: Session, params: Params, part: int, faces: np.ndarray) -> list[int]:
    """The preview's triangles (`preview_glb` without regions, mesh `p<part>`) that show `faces` of that part."""
    pm = _preview_meshes(session, params, None)
    if not 0 <= part < len(pm.sources):
        return []
    src = pm.sources[part]
    mask = np.zeros(int(max(src.max(initial=-1), faces.max(initial=-1))) + 1, bool)
    mask[faces] = True
    return np.flatnonzero((src >= 0) & mask[np.maximum(src, 0)]).tolist()


def preview_glb(session: Session, params: Params, regions: tuple[str, float] | None = None) -> bytes:
    """Figure at scale 1 in the figure frame: one uncoloured mesh per part, named `p<i>`, faces in
    the order `preview_faces` colours them. Split paint is drawn as its sub-triangles, so brush
    strokes and texture colour edges show as the slicer prints them.

    With `regions` (colorize mode, angle) the parts are the unclipped ones whose
    face order the region labels follow.
    """
    session.use_simplify(params.simplify)
    pm = _preview_meshes(session, params, regions)
    scene = trimesh.Scene()
    for pi, (v, f) in enumerate(pm.meshes):
        if len(f):
            scene.add_geometry(trimesh.Trimesh(v, f, process=False), node_name=f"p{pi}", geom_name=f"p{pi}")
    out = scene.export(file_type="glb")
    assert isinstance(out, bytes)
    return out


def preview_faces(session: Session, params: Params, regions: tuple[str, float] | None = None) -> dict[str, Any]:
    """Colours of `preview_glb`'s triangles: {signature, colours, parts}.

    `parts[i]` is base64 of one byte per face of mesh `p<i>`: an index into `colours` ("#rrggbb").
    `signature` names the geometry: while it equals the loaded glTF's, a paint or palette edit
    only recolours the view (a few hundred kB) instead of re-sending the whole mesh.
    With `regions`, colours are the regions a tap would paint (cycling REGION_PALETTE colours).
    """
    session.use_simplify(params.simplify)
    import base64

    pm = _preview_meshes(session, params, regions)
    if regions and regions[0] == "shape":
        # Shape map: one neutral colour; per vertex, crease and relief bytes the viewer shades and draws lines of.
        topo = session.topology(params)
        shape = []
        for pi, (v, f) in enumerate(pm.meshes):
            per = np.full((len(v), 2), (0, 128), np.uint8)
            if pi < len(topo):
                t = topo.part(pi)
                per[f.ravel()] = t.shape_map()[t.vfaces.ravel()]
            shape.append(base64.b64encode(per.tobytes()).decode("ascii"))
        return {"signature": pm.signature, "colours": [SHAPE_COLOUR, REGION_OTHER],
                "parts": [base64.b64encode(np.where(k < 0, 1, 0).astype(np.uint8).tobytes()).decode("ascii")
                          for k in pm.keys], "shape": shape}
    if regions:
        colours = ["#%02x%02x%02x" % tuple(int(c) for c in rgb) for rgb in region_colours(REGION_PALETTE)]
        colours.append(REGION_OTHER)
        idx = [np.where(k < 0, REGION_PALETTE, k % REGION_PALETTE) for k in pm.keys]
    else:
        colours = [c[:7] for c in session.colours(params)] or ["#cccccc"]
        idx = [(k - 1) % len(colours) for k in pm.keys]
    out: dict[str, Any] = {"signature": pm.signature, "colours": colours,
                           "parts": [base64.b64encode(np.asarray(i, np.uint8).tobytes()).decode("ascii") for i in idx]}
    if regions is None:
        # Which slot each used colour prints from: cheap, and a paint step changes which colours are used, so the
        # UI's "Prints from" follows every tap without waiting for the next analysis.
        out["import_map"] = [m.to_dict() for m in session.slot_matches(params)]
    return out


def _pick_trees_for(session: Session, params: Params) -> list[Any]:
    key = session._key(params)
    if key not in session._pick_trees:
        session._pick_trees.clear()                 # one orientation at a time: trees are large
        session._pick_trees[key] = centroid_trees(session.base_parts(params))
    return session._pick_trees[key]


def prepare_paint(session: Session, params: Params, mode: str = "part", angle: float = 15.0,
                  mirror: bool = False) -> dict[str, Any]:
    """Build what taps need (pick trees, edge topology, the mode's regions; with `mirror`, the symmetry plane)
    before the first tap: the UI calls it when painting starts, so the first tap on a big mesh answers as fast as
    the rest. Says whether the figure is symmetric enough to paint both sides at once."""
    session.use_simplify(params.simplify)
    _pick_trees_for(session, params)
    topo = session.topology(params)
    for i in range(len(topo)):
        t = topo.part(i)
        if mode in ("wand", "brush", "stamp"):  # soft edges walk the vertex graph; the stamp and wand use the KD-tree
            t.vertex_graph()
            _ = t.tree
        if mode == "wand":                     # its bend field and the "part" regions it also offers
            t.wall()
            for a in WAND_ANGLES:
                topo.labels(i, "part", a)
        elif mode not in ("brush", "face", "stamp"):
            topo.labels(i, mode, angle)
    out: dict[str, Any] = {"parts": len(topo)}
    if mirror:
        out["mirror"] = _mirror_info(topo)
    return out


def pieces_of_colour(session: Session, params: Params, filament: int) -> dict[str, Any]:
    """The connected patches of one colour (`colorize.colour_pieces`), largest first, for "Split by piece": the UI
    keeps the largest in the colour and gives each other one a new filament with a "fill" step at its seed.
    Areas are at the print size (mm²; the file's mm when nothing fits)."""
    session.use_simplify(params.simplify)
    if not 1 <= filament <= 64:
        raise ValueError(f"filament must be 1-64, not {filament}")
    s = session.paint_scale(params) or 1.0
    found = colour_pieces(session.topology(params), session.painted_parts(params), filament,
                          session.extruder(params))
    return {"filament": filament, "pieces": [{"part": p.part, "face": p.face, "area_mm2": round(p.area * s * s, 3),
                                              "faces": p.faces} for p in found]}


def limb_region(session: Session, params: Params, point: list[float] | None, normal: list[float] | None,
                angle: float = 15.0, at: tuple[int, int] | None = None) -> dict[str, Any]:
    """The limb under a tap on the 3D preview (figure frame, scale 1), or at triangle `at` = (part, face), for
    "Reshape a part": the triangle that names it in a `reshape.LimbOp` (part, face), its triangles (the view
    highlights them), its length along the surface at the print size and whether it meets the body (a separate
    piece turns about its own middle)."""
    session.use_simplify(params.simplify)
    if at is not None:
        pi, fi = int(at[0]), int(at[1])
    elif point is not None:
        parts = session.base_parts(params)
        pi, fi, _ = pick_face(parts, np.asarray(point, float)[:3],
                              None if normal is None else np.asarray(normal, float)[:3],
                              trees=_pick_trees_for(session, params))
    else:
        raise ValueError("a limb needs a point or a triangle")
    if pi < 0:
        raise ValueError("no triangle near that point")
    topo = session.topology(params)
    if pi >= len(topo):
        raise ValueError("That is the flat base under the figure, not a part of it.")
    # A tap (not a stored limb's own triangle and angle) steps down to a smaller angle if this one takes the body.
    limb, angle = find_limb_at(topo, pi, fi, angle) if at is None else (find_limb(topo, pi, fi, angle), angle)
    s = session.paint_scale(params) or 1.0
    return {"part": pi, "face": fi, "angle": angle, "faces": limb.faces.tolist(),
            "view_faces": view_faces(session, params, pi, limb.faces),
            "share": round(float(topo.part(pi).areas[limb.faces].sum() / max(topo.part(pi).areas.sum(), 1e-12)), 4),
            "length_mm": round(limb.length * s, 2), "joined": bool(len(limb.joint))}


def weak_points(session: Session, params: Params) -> dict[str, Any]:
    """Thin features graded by the push at their far end that would snap them (joints.py), weakest first, measured
    on the figure as it prints (strengthened, at the fitted size). Each names a triangle of `base_parts` (`part`,
    `face`: what `Params.strengthen_at` takes) and carries the preview triangles that show the piece that would
    break off (`view_faces`)."""
    from . import joints

    session.use_simplify(params.simplify)
    scale = solved(session, params)[0]
    unit, base = session.unit_parts(params), session.base_parts(params)
    t0 = time.time()
    found = joints.weak_points(unit, scale) if scale > 0 else []
    out = []
    for w in found:
        d = w.to_dict()
        faces = w.faces
        if unit[w.part] is not base[w.part] and len(faces):         # strengthened: a re-meshed copy of the part
            faces = np.unique(_nearest_faces(base[w.part], replace(unit[w.part], faces=unit[w.part].faces[faces])))
        # `strengthen_at`'s triangles (strengthen.Local): `root` nearest the section's centre, `face` the piece's
        # triangle nearest the last section past it still under joints.GOAL: thickening covers the stretch between.
        bp = base[w.part]
        cen = bp.vertices[bp.faces].mean(axis=1)
        d["root"] = int(np.argmin(((cen - np.asarray(w.centre)) ** 2).sum(axis=1))) if len(bp.faces) else -1
        d["face"] = int(faces[np.argmin(((cen[faces] - np.asarray(w.end)) ** 2).sum(axis=1))]) if len(faces) else -1
        d["view_faces"] = view_faces(session, params, w.part, faces) if len(faces) else []
        out.append(d)
    return {"scale": scale, "height_mm": round(scale * session.points(params).height, 2), "points": out,
            "grades": {g: lim for lim, g in joints.GRADES}, "probe_mm": joints.PROBE,
            "seconds": round(time.time() - t0, 2)}


def _mirror_info(topo: TopologyCache) -> dict[str, Any]:
    plane = topo.mirror()
    return {"ok": plane.error <= MIRROR_MAX_ERROR, "error": round(plane.error, 4),
            "normal": [round(float(x), 4) for x in plane.normal]}


def pick(session: Session, params: Params, point: list[float], normal: list[float] | None,
         mode: str = "part", angle: float = 15.0, radius: float = 0.0,
         stroke: list[dict[str, Any]] | None = None, mirror: bool = False, grow: float = 0.0,
         level: int = 0, stamp_axes: list[float] | None = None) -> dict[str, Any]:
    """The triangle under a tap on the 3D preview (figure frame, scale 1) and the size of its region.

    A stamp (`mode` "stamp") is an ellipse centred on `point` with semi-axes `stamp_axes` = [u, v] (6 numbers,
    figure frame, scale 1, seen along u x v); the answer's `stamp` carries it in the paint operation's own frame.

    The answer's part/face go into a colorize paint operation, which then
    paints the same region on every later analysis and export. `stroke` (brush
    only): further {point, normal} samples of a drag; their triangles on the
    same part come back as `path`. Fills are counted against the current
    paint, so a fill that stops at a painted outline reports the faces inside it.
    With `mirror` the count includes the other side (`mirrored`: one was found).
    `filament` is the colour shown under the tap (the UI's colour picker).
    """
    session.use_simplify(params.simplify)
    PaintOp.from_dict({"part": 0, "face": 0, "filament": 0, "mode": mode, "angle": angle, "radius": radius,
                       "grow": grow, "level": level, **({"stamp": UNIT_STAMP} if mode == "stamp" else {})})
    if stroke and mode != "brush":
        raise ValueError("only the brush paints strokes")
    if (mode == "stamp") != (stamp_axes is not None):
        raise ValueError("a stamp needs its two semi-axes, and only a stamp has them")
    parts = session.base_parts(params)
    trees = _pick_trees_for(session, params)

    def at(pt: list[float], nrm: list[float] | None) -> tuple[int, int, float]:
        return pick_face(parts, np.asarray(pt, float)[:3], None if nrm is None else np.asarray(nrm, float)[:3],
                         trees=trees)

    pi, fi, dist = at(point, normal)
    if pi < 0:
        raise ValueError("no triangle near that point")
    topo = session.topology(params)
    if pi >= len(topo):
        raise ValueError("That is the flat base under the figure: it prints in the figure's main colour.")
    path: list[int] = []
    # A stroke's own points, in the frame paint operations live in: the brush follows where the drag went.
    points: list[float] = []
    if mode == "brush" and stroke:
        points.extend(_file_point(session, params, pi, fi, np.asarray(point, float)[:3]))
    for sample in (stroke or [])[:MAX_PATH]:
        sp, sf, _ = at(sample["point"], sample.get("normal"))
        if sp != pi:
            continue
        points.extend(_file_point(session, params, sp, sf, np.asarray(sample["point"], float)[:3]))
        if sf != fi and (not path or path[-1] != sf):
            path.append(sf)
    figure = session.painted_parts(params)
    states: dict[int, PaintState] = {}

    def state(i: int) -> PaintState | None:
        if mode not in BOUNDED or not params.paint:
            return None
        if i not in states:
            states[i] = PaintState(figure[i])
        return states[i]

    stamp: tuple[float, ...] = ()
    if stamp_axes is not None:
        stamp = _stamp_frame(session, params, pi, fi, np.asarray(point, float)[:3], np.asarray(stamp_axes, float))
    op = PaintOp.from_dict(PaintOp(pi, fi, 0, mode, angle, radius, tuple(path), mirror, grow, level,
                                   stamp, tuple(points)).to_dict())
    sides = op_faces(topo, op, state)
    n = sum(len(f) for _, f in sides)
    area = 0.0
    for sp_, f in sides:
        tri = parts[sp_].vertices[parts[sp_].faces[f]]
        area += float(np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1).sum() / 2)
    attrs = figure[pi].tri_extra.get(fi)
    fp = attr_paint(attrs) if attrs else None
    shown = fp.majority if fp is not None and fp.majority > 0 else (figure[pi].extruder or session.extruder(params))
    return {"part": pi, "face": fi, "distance": dist, "faces": int(n), "path": path,
            "share": round(len(sides[0][1]) / max(1, len(parts[pi].faces)), 4), "area_mm2": round(area, 2),
            "mirrored": len(sides) > 1, "filament": int(shown), **({"stamp": list(stamp)} if stamp else {}),
            **({"points": [round(x, 5) for x in points]} if points else {})}


def _file_point(session: Session, params: Params, pi: int, fi: int, point: np.ndarray) -> tuple[float, float, float]:
    """A point on triangle `fi` of part `pi` in the figure frame (scale 1), at the same spot of the same triangle in
    the frame paint operations live in (the file's, before rotation and the conform step)."""
    fig_tri = session.base_parts(params)[pi]
    src = session.topology(params)._parts[pi]
    a, b, c = fig_tri.vertices[fig_tri.faces[fi]]
    # Barycentric coordinates of the point in the figure-frame triangle, applied to the same triangle in the file.
    m = np.column_stack([b - a, c - a])
    uv, *_ = np.linalg.lstsq(m, point - a, rcond=None)
    sa, sb, sc = src.vertices[src.faces[fi]]
    q = sa + uv[0] * (sb - sa) + uv[1] * (sc - sa)
    return float(q[0]), float(q[1]), float(q[2])


def _stamp_frame(session: Session, params: Params, pi: int, fi: int, point: np.ndarray, axes: np.ndarray
                 ) -> tuple[float, ...]:
    """A stamp drawn in the figure frame (centre `point` on triangle `fi`, semi-axes `axes` = u, v), in the frame
    paint operations live in (the file's, before rotation): the centre at the same spot of the same triangle,
    the axes turned back by the figure's rotation."""
    if len(axes) != 6 or not np.isfinite(axes).all():
        raise ValueError("stamp_axes must be 6 numbers (two semi-axes)")
    centre = np.asarray(_file_point(session, params, pi, fi, point))
    _, rx, ry, rz = session._orientation(params)
    rot = (trimesh.transformations.rotation_matrix(np.radians(rz), [0, 0, 1]) @
           trimesh.transformations.rotation_matrix(np.radians(ry), [0, 1, 0]) @
           trimesh.transformations.rotation_matrix(np.radians(rx), [1, 0, 0]))[:3, :3]
    u, v = rot.T @ axes[:3], rot.T @ axes[3:]
    v = v - u * (u @ v) / max(float(u @ u), 1e-12)        # exactly at right angles
    return tuple(float(x) for x in (*centre, *u, *v))


def with_paint_depth(settings: dict | None, params: Params) -> dict | None:
    """`settings` with the chosen paint depth (a copy; unchanged when `params.paint_depth` is None)."""
    if settings is None or params.paint_depth is None:
        return settings
    return {**settings, "mmu_segmented_region_max_width": f"{params.paint_depth:g}"}


def export_settings(session: Session, params: Params, supports: bool = False) -> dict | None:
    """The settings an export (and the checks that read the process: islands, colour changes) uses, with the
    user's print settings (`print_overrides`)."""
    st = _export_base(session, params, supports)
    return print_overrides(st, params) if st else st


def _export_base(session: Session, params: Params, supports: bool) -> dict | None:
    if params.settings_source == "reference":
        built = session.print_settings(params, supports)
        if built is not None:
            return with_paint_depth(built[0], params)
    if params.colours and session.project.settings:
        return with_paint_depth(resize_filaments(session.project.settings, session.colours(params)), params)
    return with_paint_depth(session.project.settings, params)


def safe_stem(name: str) -> str:
    keep = "".join(c if c.isalnum() or c in "-_" else "_" for c in Path(name).stem)
    return keep.strip("_") or "figure"


def export_stem(session: Session, params: Params) -> str:
    """The start of exported file names: the figure's own name in a file of several ("jolteon" from the object
    "jolteon.stl" in "Eevee+Evolutions.3mf"), else the file's name."""
    pieces = piece_names(session, params)
    if pieces and params.print_piece >= 0:          # printed apart, one piece: the piece this print is
        name = pieces[min(params.print_piece, len(pieces) - 1)]
        if safe_stem(name) != "figure":
            return safe_stem(name)
    if len(session.project.objects) > 1:
        name = session.obj(params).name
        if name and safe_stem(name) != "figure":
            return safe_stem(name)
    return safe_stem(session.project.path.name)


# Params an export's shape was made with that opening it again must reuse: its base (press, gap fill, pads) is in the
# mesh already, and the app's defaults would press and fill a figure that was exported without them.
MADE_WITH_KEYS = ("flat_base", "flat_depth", "flat_fill", "fill_area")
# What a file written by "Split by colour" (`split_by_colour`) opens with: its pieces printed apart on one plate,
# spliced, and the figure's own print settings that a newly opened file would otherwise reset.
SPLIT_MADE_KEYS = ("join_apart", "print_piece", "one_plate", "strengthen", "filament_map", "nozzles")


def made_with(params: Params) -> dict[str, Any]:
    """What an export records about how it was made (model3mf.POKEFIT_META; report `object.made_with` on reopening)."""
    return {"version": 1, "params": {k: getattr(params, k) for k in MADE_WITH_KEYS}}


def export(session: Session, params: Params, out_dir: str | Path, ball_model: Path | None = None) -> dict[str, Any]:
    """Write the figure 3MF, its import variant, a coloured STL (`stlcolour`), the steel seat shell STL and a
    JSON report.

    `<stem>_pokefit_<pct>.3mf` opens as a project (File > Open). `..._import.3mf`
    is for dragging into an open project with "Import geometry only": its
    filament numbers are the user's project slots of the closest colour.
    """
    session.use_simplify(params.simplify)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rep, final = analyse(session, params)
    obj = session.obj(params)
    ball_s = session.ball_scale(params)
    # File tag: the ball's print percentage, or its inner diameter when that was given.
    pct = f"d{params.ball_diameter:.0f}mm" if params.ball_diameter else str(int(round(ball_s * 100)))
    stem = export_stem(session, params)
    # Weak features printed solid (joints.reinforcements): Bambu modifier volumes, written to the 3MFs only.
    settings = export_settings(session, params)
    mods, held = reinforced(final, settings) if params.reinforce else ([], [])
    scale = float(rep.fit["scale"])
    f3 = _write_print(session, params, final, scale, out_dir / f"{stem}_pokefit_{pct}.3mf", settings,
                      made=made_with(params))
    shell_path = out_dir / f"shell_floor{session.cavity(params).seat_diameter:.1f}mm_{pct}.stl"
    shell_note = ""
    try:
        shell = _shell_mesh(ball_model or BALL_MODEL)
        fs = flat_spot(shell, ball_s, SHELL_DISK, session.cavity(params).seat_diameter)   # the floor the fit used
        fs.mesh.export(shell_path)
    except (OSError, ValueError, RuntimeError) as exc:
        shell_path, shell_note = None, f"steel seat shell not written: {exc}"  # type: ignore[assignment]
    # For "Import geometry only" into the user's own project: filaments renumbered to its slots.
    imp = None
    matches = [m for m in session.slot_matches(params) if m.used]
    if matches and session.reference:
        imp = _write_print(session, params, final, scale, out_dir / f"{stem}_pokefit_{pct}_import.3mf",
                           session.import_settings(), made=made_with(params), matches=matches)
    # The same figure as one STL with a colour per triangle, for tools that take STL (Bambu Studio ignores it).
    cstl, cnote = write_coloured_stl(out_dir / f"{stem}_pokefit_{pct}_colour.stl", final, session.extruder(params),
                                     session.colours(params))
    shell_note = "; ".join(n for n in (shell_note, cnote) if n)
    rpath = out_dir / f"{stem}_pokefit_{pct}.json"
    rpath.write_text(json.dumps(rep.to_dict(), indent=1), encoding="utf-8")
    return {"figure_3mf": str(f3), "import_3mf": str(imp) if imp else None, "colour_stl": str(cstl),
            "shell_stl": str(shell_path) if shell_path else None, "report": str(rpath),
            "note": shell_note, "status": rep.status, "import_map": [m.to_dict() for m in matches],
            "reinforced": [w.to_dict() for w in held], "reinforce_volumes": len(mods)}


# `reinforced` by part geometry and the settings it strengthens: grading the weak points takes ~8 s for a 31 mm
# figure, and an export, each slice variant and the daemon's project all ask for the same shape.
_REINFORCED: dict[tuple[bytes, str], tuple[list[Part], list[Any]]] = {}
_REINFORCED_MAX = 8


def reinforced(final: list[Part], process: dict | None) -> tuple[list[Part], list[Any]]:
    """Modifier parts printing the weak features of `final` (print size) more solid than `process` does, and the
    weak points graded for it (joints.reinforcements)."""
    from .joints import reinforcements, stronger

    key = (parts_digest(final), json.dumps(stronger(process), sort_keys=True))
    if key not in _REINFORCED:
        if len(_REINFORCED) >= _REINFORCED_MAX:
            _REINFORCED.pop(next(iter(_REINFORCED)))
        _REINFORCED[key] = reinforcements(final, 1.0, process=process)
    mods, held = _REINFORCED[key]
    return list(mods), list(held)


def _shell_mesh(model: Path) -> trimesh.Trimesh:
    """The ball's shell mesh from its model (third-party: MakerWorld #2045372, not redistributed)."""
    if not model.exists():
        raise ValueError("it is cut from the ball model, which pokefit cannot redistribute: load your copy of "
                         "the MakerWorld model #2045372 (.3mf) to get it")
    proj = read_project(model)
    shells = [o for o in proj.objects if o.name.startswith("0_ball_shell")]
    if not shells:
        raise ValueError("pokeball.3mf has no 0_ball_shell object")
    m = trimesh.util.concatenate([p.mesh() for p in shells[0].parts])
    assert isinstance(m, trimesh.Trimesh)
    return m


def slice_variants(session: Session, params: Params, x10: bool = True,
                   work_root: str | Path | None = None) -> dict[str, Any]:
    """Bambu slices: supports off, auto supports, and (best-effort) 10 copies with supports as needed."""
    session.use_simplify(params.simplify)
    rep, final = analyse(session, params)
    scale = float(rep.fit["scale"])
    apart = bool(piece_names(session, params))
    root = Path(work_root) if work_root else session.work_dir / f"slice_{int(time.time() * 1000)}"
    root.mkdir(parents=True, exist_ok=True)
    out: dict[str, Any] = {}
    stem = export_stem(session, params)
    # Supports chosen by the user ("off" / "plate"): one slice, shown as both variants (`supports_mode` says so).
    variants = (("off", False), ("auto", True)) if params.supports == "auto" else (("auto", True),)
    piece = apart_piece(session, params, final, scale)
    sequential = piece is not None and is_sequential(piece[1])
    for name, sup in variants:
        label = name if params.supports == "auto" else params.supports
        if sequential and params.one_plate == SPLICED:
            out[name] = _slice_spliced(session, params, final, scale, root / name,
                                       _slice_settings(session, params, sup), f"{stem}_{label}.gcode.3mf")
            continue
        if sequential:
            out[name] = _slice_by_object(session, params, final, scale, root / name,
                                         _slice_settings(session, params, sup), f"{stem}_{label}.gcode.3mf")
            continue
        f = _write_print(session, params, final, scale, root / f"{name}.3mf", _slice_settings(session, params, sup))
        out[name] = slice_3mf(f, work_dir=root / name, export_name=f"{stem}_{label}.gcode.3mf").to_dict()
    out.setdefault("off", out["auto"])
    out["supports_mode"] = params.supports
    needs = out["auto"].get("support_seconds", 0) > 0
    out["supports_needed"] = needs if out["auto"].get("ok") else None
    # The print file of the variant the slicer says to print (supports only if it generated any).
    chosen = out["auto"] if needs else out["off"]
    out["print_file"] = chosen.get("print_file") or None
    # The AMS slot each filament of the print file is sliced for (send-to-printer passes them on).
    used = printed_filaments(session, params, final, scale)
    out["ams_slots"], out["ams_guessed"] = _print_slots(session, params, used)
    out["ams_notes"] = _spool_notes(session, params, used)
    if apart:
        out["x10"] = SliceResult(False, error="a figure printed apart fills its own plate (no plate of 10)",
                                 copies=10).to_dict()
    elif x10:
        pose = safe_pose(session, params, final)
        v = np.vstack([p.vertices for p in turned(final, pose.turn if pose else (0.0, 0.0, 0.0))])
        size = np.ptp(v, axis=0)        # the footprint as it lies on the bed (turned: `print_pose`)
        st = _slice_settings(session, params, needs)
        pos = grid_positions((float(size[0]), float(size[1])), 10, plate_size(st))
        if pos is None:
            out["x10"] = SliceResult(False, error="10 copies do not fit on one plate", copies=10).to_dict()
        else:
            f = _write_print(session, params, final, scale, root / "x10.3mf", st, positions=pos)
            out["x10"] = slice_3mf(f, copies=10, work_dir=root / "x10").to_dict()
    return out


def _slice_by_object(session: Session, params: Params, final: list[Part], scale: float, root: Path,
                     settings: dict | None, export_name: str) -> dict[str, Any]:
    """Slice a plate of pieces by object, each primed on its own pillar (seqprint.py). A first slice without pillars
    says which filaments each piece prints at each layer; the second carries the pillars built from it; its G-code is
    re-ordered so every tool change extrudes on a pillar first, checked, and written back into the print file. The
    result is the second slice's, plus `sequence`: {by, changes, primed, plain_seconds, same_order} and a warning
    when a change still goes straight onto a piece or the pillars changed the layers' filament order."""
    root.mkdir(parents=True, exist_ok=True)
    plain = _write_print(session, params, final, scale, root / "plain.3mf", settings, by_object=True)
    first = slice_3mf(plain, work_dir=root / "plain", export_name="plain.gcode.3mf")
    if not first.ok or not first.print_file:
        return first.to_dict()
    _, g1 = seqprint.print_file_gcode(first.print_file)
    tools = seqprint.layer_tools(g1)
    orders = seqprint.layer_orders(g1)
    ids = sorted(tools)                  # label ids follow the objects' order in the file (`_write_print`'s order)
    with_pillars = _write_print(session, params, final, scale, root / "pillars.3mf", settings, by_object=True,
                                pillar_tools=[orders.get(k) for k in ids])
    second = slice_3mf(with_pillars, work_dir=root / "pillars", export_name=export_name)
    res = second.to_dict()
    if not second.ok or not second.print_file:
        return res
    _, g2 = seqprint.print_file_gcode(second.print_file)
    pillared = [k for k in ids if seqprint.needs_pillar(tools[k])]
    lh = float((settings or {}).get("layer_height", 0.2) or 0.2)
    cell = seqprint.cell_size(settings, lh)
    depths = {k: seqprint.pillar_depth(len({t for s in tools[k].values() for t in s}), cell) for k in pillared}
    boxes = seqprint.pillar_boxes(g2, pillared, depths)
    g3, _, _ = seqprint.reorder(g2, boxes)
    changes, on_pillar, flushed = seqprint.primed(g3, boxes)
    same = seqprint.layer_orders(g1) == seqprint.layer_orders(g3)
    # Bambu's own file stays beside it (`.bambu.zip`: same 3MF, not re-ordered) to compare against.
    src = Path(second.print_file)
    kept = src.with_name(src.name.replace(".gcode.3mf", "") + ".bambu.zip")
    src.replace(kept)
    seqprint.rewrite(kept, src, g3)
    res["sequence"] = {"by": BY_OBJECT, "changes": changes, "primed": on_pillar, "flushed": flushed,
                       "plain_seconds": first.seconds, "same_order": same}
    # The slicer counted every change as unprimed (no tower); what counts now is the pillar.
    res["warnings"] = [w for w in res.get("warnings", []) if UNPRIMED_WARNING not in w]
    bare = changes - on_pillar - flushed
    if bare:
        res["warnings"].append(f"{bare} of {changes} tool changes still go straight onto a piece (no pillar or "
                               "flush first): watch the first layers after them")
    if not same:
        res["warnings"] = [*res.get("warnings", []), "the prime pillars changed which filaments some layers print "
                           "(extra tool changes): print the plate by layer instead"]
    return res


def _split_source(session: Session, params: Params) -> list[Part]:
    """The figure as "Split by colour" cuts it: oriented and reshaped (`_shaped_parts`: the split file is written in
    the figure's frame, so it opens upright with the same pockets) with its colour (the file's, the palette, the paint
    steps: `painted_parts`), but not the conform step's moves or its flat base, which the split file gets again from
    the same settings when it opens (they move vertices only, so the paint lines up by face)."""
    painted = [p for p in session.painted_parts(params) if p.name != FILL_NAME]
    if session.conform_spec(params) is None:
        return painted
    shaped = {p.name: p for p in session._shaped_parts(params)}
    out = []
    for p in painted:
        q = shaped.get(p.name)
        out.append(replace(p, vertices=q.vertices) if q is not None and len(q.faces) == len(p.faces) else p)
    return out


def colour_split_groups(session: Session, params: Params) -> dict[str, Any]:
    """What "Split by colour" offers: every filament of the figure with its colour and share of the surface, and
    the suggested groups (`colorsplit.suggest`: the body's filaments first, then each piece's; [] when none cuts
    cleanly and saves colour changes), with a `note` saying why not, and `changes`: the estimated colour changes
    printed whole and as the suggested pieces."""
    from . import colorsplit

    if session.joined(params) is not None:
        return {"colours": [], "groups": [], "note": "This figure is already made of pieces that plug together."}
    surf = colorsplit.surface(_split_source(session, params), session.extruder(params))
    colours = session.colours(params)
    rows = [{"filament": c, "colour": colours[c - 1] if 0 < c <= len(colours) else "#808080", "share": round(v, 4)}
            for c, v in sorted(surf.shares().items())]
    if len(rows) < 2:
        return {"colours": rows, "groups": [], "note": "The figure has one colour: nothing to split by."}
    rep, _ = analyse(session, params, printing=False)
    scale = float(rep.fit.get("scale") or 0.0) or 1.0
    named = {int(str(r["filament"])): f"filament {r['filament']} ({r['colour']})" for r in rows}
    sug = colorsplit.suggest(surf, colorsplit.LAYER / scale,
                             min_seam=(colorsplit.PEG_SIDE_MIN + 2 * colorsplit.WALL) / scale, names=named)
    note = "" if sug.groups else (
        "No group of colours comes off cleanly along one seam (flat, or a cut following it), holds a peg and saves "
        "colour changes "
        f"(about {sug.whole} printed whole)" + (f": {'; '.join(sug.skipped[:3])}" if sug.skipped else "") +
        ". Pick the colours of each piece by hand to try anyway.")
    return {"colours": rows, "groups": sug.groups, "note": note, "changes": {"whole": sug.whole, "split": sug.split}}


def split_by_colour(session: Session, params: Params, groups: list[list[int]], out_dir: str | Path
                    ) -> dict[str, Any]:
    """Cut the figure into pieces by colour (`colorsplit.split`: the body holds `groups[0]`'s filaments, each later
    group is a piece plugged in with a peg) and write them as the objects of a new 3MF, `<stem>_split.3mf`, recording
    (`SPLIT_MADE_KEYS`) that it prints as its pieces, spliced: opened, it joins into the same figure (joinpieces.py)
    and prints each piece round its own prime tower. Returns {file, name, pieces: [{name, filaments, peg_mm,
    depth_mm, misplaced, cut ("flat" / "prism": along the colour seam), pocket_mm}], notes, params}. ValueError when the colours do not cut off cleanly or no peg fits."""
    from . import colorsplit

    if session.joined(params) is not None:
        raise ValueError("this figure is already made of pieces that plug together")
    rep, _ = analyse(session, params)
    scale = float(rep.fit.get("scale") or 0.0)
    stem = export_stem(session, params)
    names = [f"{stem} body"] + [f"{stem} piece {k}" for k in range(1, len(groups))]
    res = colorsplit.split(_split_source(session, params), session.extruder(params), groups, scale, names)
    colours = session.colours(params)
    st = export_settings(session, params)
    st = resize_filaments(st, colours) if st else st
    objects = []
    for pc in res.pieces:
        move = _plate_move([pc.part])
        objects.append(PlateObject(pc.name, session.extruder(params), [pc.part.transformed(move)], [(0.0, 0.0)]))
    try:
        positions = _row_positions(objects, st, PIECE_GAP)
    except ValueError:                       # wider than the plate side by side: pokefit joins them anyway
        positions = [plate_centre(st)] * len(objects)
    for o, xy in zip(objects, positions):
        o.positions = [xy]
    made_params: dict[str, Any] = {"join_apart": True, "print_piece": ALL_PIECES, "one_plate": SPLICED,
                                   "strengthen": params.strengthen, "filament_map": params.filament_map,
                                   "nozzles": params.nozzles}
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = write_objects(session.project, stem, objects, out_dir / f"{stem}_split.3mf", st,
                         {"version": 1, "params": made_params, "split": [list(g) for g in groups]})
    return {"file": str(path), "name": path.name, "notes": res.notes, "params": made_params,
            "changes": {"whole": res.changes[0], "split": res.changes[1]},
            "pieces": [{"name": pc.name, "filaments": pc.filaments, "peg_mm": round(pc.peg_mm, 2),
                        "depth_mm": round(pc.depth_mm, 2), "misplaced": round(pc.misplaced, 4), "cut": pc.cut,
                        "pocket_mm": round(pc.pocket_mm, 2)}
                       for pc in res.pieces]}


def _slice_spliced(session: Session, params: Params, final: list[Part], scale: float, root: Path,
                   settings: dict | None, export_name: str) -> dict[str, Any]:
    """Slice a plate of pieces as one job of pieces printed in turn, each by layer round its own prime tower
    (splice.py): each piece sliced alone at its place in the row (`_write_print(splice_piece=)`, moved further along
    when the pieces before it printed wider than planned), the later pieces with the first piece's nozzle per
    filament, the G-code joined, checked (no move after a piece is done near it below its top), and written into the first piece's print file. The result is the first slice's with the joined
    time, weight and file, plus `splice`: {pieces, seconds, problems}."""
    from . import splice

    root.mkdir(parents=True, exist_ok=True)
    piece = apart_piece(session, params, final, scale)
    assert piece is not None
    count = 1 + len(fixed_pieces(piece[1]))
    results: list[SliceResult] = []
    maps: list[str] | None = None
    st = settings
    radius = seqprint.clearance(settings)[0] - seqprint.CLEARANCE_MARGIN
    # The row is laid out from the pieces' boxes and a square prime tower, but Bambu's tower can reach further (its
    # rib walls stand ~13 mm past the square's corners on a tall tower: a 3-colour Cyndaquil body's tower covered
    # 61 x 80 mm), and travels and wipes past the extrusion: each later piece is moved along the row until every move
    # of its slice keeps the extruder's clearance from what the pieces before it really printed (`splice.shortfall`,
    # the rule `splice.check_all` applies to the joined job), re-sliced at most SHIFT_TRIES times.
    done: list[tuple[tuple[float, float, float, float], float]] = []
    shift = 0.0
    for k in range(count):
        if maps is not None and st is not None:
            # The later pieces keep the first's nozzle per filament: the printer's nozzles hold what it left there.
            st = {**st, "filament_map_mode": "Manual", "filament_map": maps}
        for _ in range(SHIFT_TRIES):
            try:
                f = _write_print(session, params, final, scale, root / f"piece{k}.3mf", st, splice_piece=k,
                                 splice_shift=shift)
            except ValueError as exc:
                return {"ok": False, "error": f"piece {k + 1} of {count}: {exc}"}
            res = slice_3mf(f, work_dir=root / f"piece{k}", export_name=f"piece{k}.gcode.3mf")
            if not res.ok or not res.print_file:
                out = res.to_dict()
                out["error"] = f"piece {k + 1} of {count}: {res.error or 'no print file'}"
                return out
            gcode = seqprint.print_file_gcode(res.print_file)[1]
            short = splice.shortfall(splice.cut(gcode).body, done, radius)
            if short <= 0:
                break
            shift += math.ceil(short + 1.0)
        results.append(res)
        done.append((splice.extent(gcode), splice.top_z(splice.cut(gcode).body)))
        if maps is None:
            with zipfile.ZipFile(res.print_file) as z:
                info = z.read("Metadata/slice_info.config").decode("utf-8")
            m = re.search(r'<metadata key="filament_maps" value="([\d ]+)"', info)
            maps = m.group(1).split() if m else None
    files: list[str | Path] = []
    gcodes: list[str] = []
    for r in results:
        assert r.print_file
        files.append(r.print_file)
        gcodes.append(seqprint.print_file_gcode(r.print_file)[1])
    # Each piece's print labels one object per copy (`Params.copies`): later pieces' label ids and masks follow them.
    copies = max(1, int(params.copies))
    joined = splice.splice_all(gcodes, [r.seconds for r in results], [copies] * count)
    # Every piece but the last, with its supports and its prime tower, as it stands when the later ones print.
    finished = [(splice.extent(g), top) for g, top in zip(gcodes[:-1], joined.tops[:-1])]
    problems = splice.check_all(joined.gcode, finished, radius)
    dst = Path(results[0].print_file or "").with_name(Path(export_name).name)
    splice.rewrite_files(files, dst, joined.gcode, [copies] * count)
    out = results[0].to_dict()
    out["print_file"] = str(dst)
    out["seconds"] = sum(r.seconds for r in results)
    out["grams"] = sum(r.grams for r in results)
    if all(r.grams_per_filament for r in results):
        out["grams_per_filament"] = [sum(g) for g in zip(*(r.grams_per_filament or [] for r in results))]
    out["warnings"] = [w for r in results for w in r.warnings if UNPRIMED_WARNING not in w]
    if count > 2:
        # Two pieces printed cleanly (2026-12-20); more repeat the same hand-off, not yet seen on the printer.
        out["warnings"].append(f"Spliced print of {count} pieces: the hand-off between pieces was printed with two; "
                               "watch the later ones start.")
    if problems:
        out["ok"] = False
        out["error"] = "the joined print moves near a finished piece: " + "; ".join(problems[:3])
    out["splice"] = {"pieces": count, "copies": copies, "seconds": [r.seconds for r in results],
                     "layers": joined.layers, "safe_z": joined.safe_z, "problems": problems}
    return out


def _print_slots(session: Session, params: Params, used: Collection[int] | None = None
                 ) -> tuple[list[int] | None, list[int]]:
    """(the AMS slot each filament of the print file prints from, the filaments (1-based) whose slot is a guess),
    once the printer's AMS was read; (None, []) before. `Session.spool_plan` decides both this and the profile each
    filament is sliced with, so they cannot disagree. A filament no loaded spool is close to (often one the figure
    never prints: the Mew file lists red and gold it does not use) gets the nearest spool of the figure's main
    material; the panel says which were guessed (of those `used`: `printed_filaments`), and beambam's plan checks
    them."""
    plan = session.spool_plan(params, used)
    if plan is None:
        return None, []
    return [a.slot for a in plan.spools], plan.guessed


def _spool_notes(session: Session, params: Params, used: Collection[int] | None = None) -> list[str]:
    """`SpoolPlan.notes`: material swaps and mixes to show before Start print, for the filaments `used`."""
    plan = session.spool_plan(params, used)
    return plan.notes if plan else []


def printed_filaments(session: Session, params: Params, final: list[Part], scale: float) -> set[int]:
    """The filaments (1-based) the print file prints: the figure's, or the piece's printed apart (`apart_piece`),
    as `_write_print` writes them (cored: `_print_parts`)."""
    piece = apart_piece(session, params, final, scale)
    parts = piece[1] if piece is not None else final
    out: set[int] = set()
    for p in [list(parts)] + [q for _, q in fixed_pieces(parts)]:
        written, ext = _print_parts(session, params, p)
        _, states = tc.colour_soup(written, ext)
        out |= {int(s) for s in np.unique(states)}
    return out


def print_ams_slots(session: Session, params: Params) -> list[int] | None:
    """The AMS slot each filament of the print file prints from (`_print_slots`), else None."""
    return _print_slots(session, params)[0]


def print_project(session: Session, params: Params, out_dir: str | Path) -> dict[str, Any]:
    """The project a slicer elsewhere turns into the print file — the beambam daemon's `POST /slice` on the
    phone or computer beside the printer, for the site, which cannot slice. It is the local Slice's "auto
    supports" variant: Bambu adds supports only where the figure needs them, so when it needs none this is
    the "no supports" print. {"file": path, "ams_slots", "ams_guessed": `_print_slots`, "ams_notes"}."""
    session.use_simplify(params.simplify)
    rep, final = analyse(session, params)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    f = _write_print(session, params, final, float(rep.fit["scale"]), out / f"{export_stem(session, params)}.3mf",
                     _slice_settings(session, params, True))
    used = printed_filaments(session, params, final, float(rep.fit["scale"]))
    slots, guessed = _print_slots(session, params, used)
    return {"file": f, "ams_slots": slots, "ams_guessed": guessed, "ams_notes": _spool_notes(session, params, used)}


def _print_parts(session: Session, params: Params, final: list[Part]) -> tuple[list[Part], int]:
    """The parts a slice prints and the object's filament: the figure cored, plus, with "Print weak parts solid",
    the modifier volumes over its weak parts — the same for the export, the local Slice and the daemon's."""
    mods, _ = reinforced(final, export_settings(session, params)) if params.reinforce else ([], [])
    ext = session.extruder(params)
    core = params.core_filament if params.core_filament is not None else hidden_core(final, ext)
    return cored(final + mods, ext, core)


HIDDEN_CORE_SHARE = 0.01     # an inherited filament on under 1 % of the surface counts as not showing


def hidden_core(parts: list[Part], default_extruder: int) -> int | None:
    """The filament to print the inside of `parts` in when none is chosen (`Params.core_filament` None): None
    (each part's own, as before) unless a filament the parts inherit shows on under `HIDDEN_CORE_SHARE` of their
    surface; then the filament covering most of it. Bambu prints a part's own filament past the paint depth, so an
    inherited filament that is all painted over still printed inside, a colour change on every layer it fills: a
    Cyndaquil's body printed apart inherited the file's object filament 1, its flame's red/orange, and loaded it on
    every wide layer of its base (and put red under the white body's thin paint; 2026-12-20)."""
    corners, states = tc.colour_soup(parts, default_extruder)
    if len(states) == 0:
        return None
    e1 = corners[:, 1] - corners[:, 0]
    e2 = corners[:, 2] - corners[:, 0]
    area = 0.5 * np.linalg.norm(np.cross(e1, e2), axis=1)
    by = {int(s): float(area[states == s].sum()) for s in np.unique(states)}
    total = sum(by.values()) or 1.0
    inherited = {p.extruder or default_extruder for p in parts if p.subtype == "normal_part" and len(p.faces)}
    if all(by.get(k, 0.0) / total >= HIDDEN_CORE_SHARE for k in inherited):
        return None
    return max(by, key=lambda k: by[k])


def _slice_settings(session: Session, params: Params, supports: bool) -> dict | None:
    built = session.print_settings(params, supports)
    if built is not None:
        st = dict(with_paint_depth(built[0], params) or {})
    else:
        st = dict(export_settings(session, params) or {})
        if st:
            st["enable_support"] = "1" if supports else "0"
    # Sliced for the printer just read: say whether it has a track switch, as Bambu Studio does after syncing
    # with the printer. The slice is the same either way (NOTES: 7 colours, identical with 0 and 1); beambam
    # notes a mismatch with the printer before printing.
    if st and session.ams and "has_filament_switcher" in st:
        st["has_filament_switcher"] = "1" if session.track_switch else "0"
    return print_overrides(st, params) if st else None


def print_overrides(st: dict, params: Params) -> dict:
    """`st` with the user's print settings (`Params.supports` … `nozzles`), a copy. `supports` "off" and
    "plate" override the slice variant's own; "auto" keeps it (the local Slice tries both)."""
    out = dict(st)
    if params.supports == "off":
        out["enable_support"] = "0"
    elif params.supports == "plate":
        out["enable_support"] = "1"
        out["support_on_build_plate_only"] = "1"
        if not str(out.get("support_type", "")).endswith("(auto)"):
            out["support_type"] = "tree(auto)"
    if params.layer_height is not None:
        out["layer_height"] = f"{params.layer_height:g}"
        # Bambu refuses a line no wider than the layer ("Too small line width", Print.cpp validate: code -51), and
        # a project may print fine outer walls (0.2 mm): at a taller layer those lines widen just enough.
        for key, w in thin_lines(out, params.layer_height).items():
            out[key] = f"{w:g}"
    if params.wall_loops is not None:
        out["wall_loops"] = str(params.wall_loops)
    if params.infill is not None:
        out["sparse_infill_density"] = f"{params.infill}%"
    if params.brim is not None:
        out["brim_type"] = params.brim
    if params.bed_type is not None:
        out["curr_bed_type"] = params.bed_type
    if params.nozzles is not None:
        n = len(out.get("filament_settings_id") or []) or len(params.nozzles)
        # Bambu Studio's manual grouping: the CLI reads `filament_map` (1-based extruder per filament) when the
        # mode is "Manual" (BambuStudio.cpp, the non-auto branch) and writes the same map into the print file.
        # Filaments past the list (unused ones the print file does not show) print on the left, Bambu's default;
        # entries past the palette (a colour removed since) are dropped.
        out["filament_map_mode"] = "Manual"
        out["filament_map"] = ([str(x) for x in params.nozzles] + ["1"] * n)[:n]
    elif str(out.get("filament_map_mode", "")).startswith("Manual"):
        # No nozzle choice: Bambu's own split. A reference project saved with a manual map would otherwise pin
        # every slice to it, re-indexed by material slot (not the user's map) while the panel says "Bambu's
        # choice"; the plate map written from these settings (model3mf._plate_filament_map) follows.
        n = len(out.get("filament_settings_id") or []) or 1
        out["filament_map_mode"] = "Auto For Flush"
        out["filament_map"] = ["1"] * n
    return out

