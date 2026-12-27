/** Shapes of the pokefit JSON API (see pokefit/server.py and pokefit/pipeline.py). */

export type Status = "pass" | "warn" | "fail" | "info";

export interface Check {
  id: string;
  title: string;
  status: Status;
  message: string;
  value: number | string | null;
  /** Points in the figure frame (final mm, z = 0 on the bed). */
  highlight: number[][];
}

/** `Params.print_piece`: every piece of a figure printed apart on one plate, one print (pipeline.ALL_PIECES). */
export const ALL_PIECES = -1;

export interface Params {
  /** Print scale of the ball model (0.6 = the 60 % ball). */
  ball_scale: number;
  /** Inner diameter of the ball in mm; overrides ball_scale when set. */
  ball_diameter: number | null;
  steel: string;
  /** Flat floor printed into the bottom shell, mm: null = the best for the figure, 0 = the steel's own seat. */
  floor_diameter: number | null;
  /** Opening a figure of more than 300k triangles with `simplify` unset: load it simplified to 200k. */
  simplify_auto: boolean;
  /** Limbs resized or bent ("Reshape a part"), in order. */
  limbs?: LimbOp[] | null;
  clearance: number;
  figure_scale: number | null;
  /** Degrees, any angle; applied about X, then Y, then Z. */
  rotate_x: number;
  rotate_y: number;
  rotate_z: number;
  /** Number of magnet pockets, 0–3. */
  magnets: number;
  pockets: { x: number; y: number }[] | null;
  pocket_diameter: number;
  pocket_depth: number;
  pocket_wall: number;
  pocket_ceiling: number;
  /** Min. pocket height surrounded by wall (on a sloped underside the magnet may stand proud below it). */
  pocket_grip: number;
  /** Automatic placement: highest pocket opening above the steel. */
  pocket_max_seat: number;
  /** "steel": every opening on the steel; "raised": openings move up into parts above the bed. */
  pocket_seat: "steel" | "raised";
  /** Import file: figure filament -> project slot (1-based). */
  filament_map: Record<string, number> | null;
  /** Colorize: filament colours (index 0 = filament 1); null = the file's. */
  colours: string[] | null;
  /** Colorize paint operations, applied in order. */
  paint: PaintOp[] | null;
  /** Colours removed: the file's filament n prints as colour_map[n - 1] (before `paint`); null = as in the file. */
  colour_map?: number[] | null;
  /** GLB/glTF colour (texture, vertex colours): filaments to reduce it to; null = automatic. */
  texture_colours: number | null;
  /** GLB: extra filaments for small, high-contrast details (eyes), 0..3 (gltf.TextureColours._details). */
  texture_details: number;
  object_id: string | null;
  /** Pieces of the file plugged into the figure (a peg seated in its socket: pokefit/joinpieces.py), printed as one
   *  piece. null = every piece found to fit; [] = none; else these object ids. */
  join?: string[] | null;
  /** A joined figure printed as its pieces, by layer with the prime tower: each piece stands on its peg, the peg
   *  narrowed to plug in after printing (pipeline.pieces_apart). The fit and colours are the joined figure's. */
  join_apart?: boolean;
  /** Printed apart: `ALL_PIECES` (-1, default) = every piece on one plate in one print; else the one piece this
   *  print is (index into `object.pieces`). */
  print_piece?: number;
  /** One plate of pieces: "by object" (default: each piece finished before the next, primed on a pillar of its
   *  own; only where pokefit slices it locally), "spliced" (each piece in turn round its own prime tower, two
   *  slices joined: pokefit/splice.py, untested on a printer) or "by layer" (all pieces round one prime tower). */
  one_plate?: "by object" | "by layer" | "spliced";
  /** Copies of the figure on the plate (the print file only; analysis and estimates are for one). A plate of pieces
   *  "by object" cannot take copies (each would need the extruder's clearance). */
  copies?: number;
  /** How the print lies on the bed (pokefit/printpose.py): null = automatic, else [rx, ry, rz] degrees (an older
   *  [rx, ry] means rz 0). */
  print_turn?: Turn | [number, number] | null;
  slot: number | null;
  settings_source: "reference" | "original";
  /** An imported process preset's name; null = the project's own process. */
  process: string | null;
  /** Conform to the ball floor: bend strength (null = auto, 0 = off), flat base Ø (null = steel), press, fill (mm). */
  bend: number | null;
  flat_base: number | null;
  flat_depth: number;
  flat_fill: number;
  /** Fill the flat base over this circle instead of round the steel: figure frame at scale 1 (file mm). */
  fill_circle: { x: number; y: number; d: number } | null;
  /** Where gaps are filled: round the steel, under the whole figure, in `fill_circle`, or in `fill_shape`. */
  fill_area: FillArea;
  /** An outline drawn in the underside view, [[x, y], ...] at scale 1 like `fill_circle`. */
  fill_shape: number[][] | null;
  /** Print height in mm when figure_scale is null (capped at the largest that fits); null = the largest. */
  figure_height: number | null;
  /** Strengthen thin parts: minimum thickness (mm) at their joins, tapering to their tips; 0 = off. */
  strengthen: number;
  /** Single weak parts thickened (pipeline `strengthen_at`): from the weak-points list (`WeakPoint` part/face/root). */
  strengthen_at?: StrengthenAt[] | null;
  /** Print weak parts solid: Bambu modifier volumes over them in the export (joints.reinforcements). */
  reinforce?: boolean;
  /** How far paint reaches into the figure, mm (Bambu mmu_segmented_region_max_width); null = the project's, 0 = unlimited. */
  paint_depth: number | null;
  /** Supports in the print: "auto" (only where Bambu finds the figure needs them), "plate" (the same, standing on
   *  the build plate only), "off". */
  supports?: SupportMode;
  /** Print settings for the slice; null = the project's own. */
  layer_height?: number | null;
  wall_loops?: number | null;
  /** Sparse infill density, %. */
  infill?: number | null;
  brim?: BrimType | null;
  /** The build plate to slice for (Bambu curr_bed_type); null = the project's. */
  bed_type?: string | null;
  /** The nozzle each filament prints with (index 0 = filament 1; 1 = left, 2 = right); null = Bambu's choice. */
  nozzles?: number[] | null;
  /** Filament (palette number) the inside prints in past the paint depth; null = the object's own. */
  core_filament: number | null;
  /** Simplify the mesh when it loads (shape within 0.1 % of its size): a share of the file's triangles (0..1, the
   *  Low / Medium / High levels) or a triangle count (>= 1,000); null = as in the file. */
  simplify: number | null;
  /** Painted patches smaller than this (mm² at the print size) take the colour around them; 0 = keep all. */
  despeckle: number;
  /** Flexi figures: print-in-place joints opened to at least this at the print size, mm (0 = as scaled). */
  flexi_gap: number;
  /** Flexi figures: links thinner than this at the print size are thickened first, mm (0 = not). */
  flexi_wall: number;
}

export interface Steel {
  key: string;
  label: string;
  od: number;
  /** Hole diameter; 0 = a solid disc. */
  id: number;
  thickness: number;
  solid: boolean;
}

export interface BallInfo {
  scale: number;
  inner_diameter: number;
  r_inner: number;
  r_outer: number;
  floor_z: number;
  seat_z: number;
  top_z: number;
  ring_span: number;
  ring_h: number[];
  ring_r: number[];
  aperture: number;
  profile_z: number[];
  profile_r: number[];
  steel: Steel;
  /** The flat floor's diameter the fit used (auto or asked for), and how far out the figure may reach on it. */
  floor_diameter: number;
  floor_radius: number;
  annulus: [number, number];
  clearance: number;
}

export interface FitInfo {
  max_scale: number;
  scale: number;
  offset: [number, number];
  height_mm: number;
  max_height_mm: number;
  unit_height: number;
  unit_extents: number[];
  margin?: number;
  limit_kind?: string;
  /** The conform step (pokefit/conform.py ConformInfo). */
  conform?: { bend: number; auto: boolean; lift_mm: number; flat_depth_mm: number; fill_mm2: number;
    scale_before: number; scale_after: number; note: string;
    /** Largest gap the flat base fills: the setting, or more when no magnet fitted with the default. */
    fill_mm: number };
  limit_point?: number[];
}

export interface ObjectInfo {
  id: string;
  name: string;
  faces: number;
  /** Triangles before / after the import's simplify step and the largest surface change (file mm); null = not simplified. */
  simplified: { faces_before: number; faces_after: number; error: number } | null;
  /** Triangles in the file itself (before any simplifying): what the Simplify levels are shares of. */
  file_faces: number;
  /** What loading repaired (pokefit/repair.py, like Bambu Studio's Fix model); null = the mesh was sound. */
  repaired: { removed: number; split: number; flipped: number; filled: number; open_edges: number; pinched: number } | null;
  /** Magnet pockets of an earlier pokefit export, filled as it loaded (pokefit/oldpockets.py): centres in the figure
   * frame at scale 1 (times `fit.scale` = print mm), their diameter. Empty when there were none. */
  old_pockets?: { x: number; y: number; diameter: number }[];
  /** A pokefit export's recorded base settings (flat_base, flat_depth, flat_fill, fill_area); null for other files. */
  made_with?: Partial<Params> | null;
  /** A flexi's moving links (pokefit/flexi.py): left out of the fit, the conform step and the pockets. reach_mm is
   *  in file mm (times `fit.scale` = print mm). null when there are none. */
  flexi?: { parts: number[]; pieces: number; joints: number; reach_mm: number; split: number } | null;
  parts: { name: string; extruder: number; faces: number; painted: number }[];
  colours: string[];
  /** The file's own colours (before colorize changes). */
  file_colours: string[];
  /** GLB/glTF colour: the automatic filament count, the count in use and the most allowed. */
  texture_colours: { auto: number; count: number; max: number; details: number; max_details: number } | null;
  objects: { id: string; name: string; faces: number }[];
  /** The object picked (before pieces are joined to it: `id` is then the joined figure's, e.g. "4+2"). */
  chosen?: string;
  /** The file's pieces found to plug into the picked object, and whether each is joined. size: the socket (file mm). */
  joins?: { id: string; name: string; joined: boolean; size: number[] }[];
  /** Printed apart: the pieces, one print each (`params.print_piece` indexes them); empty otherwise. */
  pieces?: string[];
  /** A plate of pieces prints by object here: `one_plate` asked for it and this engine slices it so (locally). */
  plate_by_object?: boolean;
}

/** part: up to concave valleys; region: up to any crease; piece: connected shell; brush: a disc; face: one triangle. */
export type FillArea = "steel" | "all" | "circle" | "shape";

export type PaintMode = "wand" | "part" | "region" | "piece" | "fill" | "brush" | "face" | "stamp";

/** Paint the region (by `mode`, crease `angle` in degrees) of one source triangle with a filament (0 = erase). */
export interface PaintOp {
  part: number;
  face: number;
  filament: number;
  mode: PaintMode;
  angle: number;
  /** Brush radius in the file's mm (print mm ÷ figure scale). */
  radius: number;
  /** Brush stroke: more triangles of the same part along the drag. */
  path?: number[];
  /** Also paint the mirror image across the figure's symmetry plane. */
  mirror?: boolean;
  /** Widen (> 0) or narrow (< 0) the painted area, file mm. */
  grow?: number;
  /** Wand: 0 its best answer, -1 / +1 the next smaller / larger region. */
  level?: number;
  /** Also cover the engraved line round the region (wand, part, region, fill; colorize `Topology.line_width`). */
  line?: boolean;
  /** Stamp: the ellipse (centre, semi-axis u, semi-axis v; 9 numbers in the file's frame), from `PickResult.stamp`. */
  stamp?: number[];
  /** Brush stroke: where the drag went (3 numbers per sample, the tap first; file frame), from `PickResult.points`. */
  points?: number[];
  /** UI only (the engine ignores it): steps made together ("Split by piece") share it and undo as one. */
  group?: number;
}

/** One connected patch of a colour (`pipeline.pieces_of_colour`): a "fill" step at (part, face) covers it. */
export interface ColourPiece {
  part: number;
  face: number;
  /** Area at the print size, mm². */
  area_mm2: number;
  faces: number;
}

/** One filament of the figure for "Split by colour" (pokefit/pipeline.py `colour_split_groups`). */
export interface SplitColour {
  filament: number;
  colour: string;
  /** Share of the surface, 0..1. */
  share: number;
}

/** The figure's colours and the suggested pieces: filament groups, the body's first ([] when none cuts cleanly). */
export interface SplitGroups {
  colours: SplitColour[];
  groups: number[][];
  note: string;
  /** Estimated colour changes printed whole and as the suggested pieces (colorsplit.py `changes`). */
  changes?: { whole: number; split: number };
}

/** A split's result (`split_by_colour`): the new file of pieces and what was made. */
export interface SplitResult {
  name: string;
  /** `cut`: "flat" (a plane) or "shell" (along the colour seam: a shell `pocket_mm` thick in a recess of the body). */
  pieces: { name: string; filaments: number[]; peg_mm: number; depth_mm: number; misplaced: number;
    cut: "flat" | "shell"; pocket_mm: number }[];
  notes: string[];
  params: Partial<Params>;
  /** Estimated colour changes printed whole and as these pieces. */
  changes?: { whole: number; split: number };
  /** Local server: where to fetch the file. */
  url?: string;
}

/** Colour the preview by what a tap would paint. */
export interface RegionView {
  /** A paint mode: colour by what a tap would fill; "shape": the shape map (creases and relief). */
  mode: PaintMode | "shape";
  angle: number;
}

/** Colours of the preview glTF's faces (engine `preview_faces`). */
export interface PreviewFaces {
  /** Names the preview geometry: equal to the loaded glTF's = recolour it in place. */
  signature: string;
  /** "#rrggbb" per colour index. */
  colours: string[];
  /** Per mesh `p<i>`: base64, one colour index byte per face. */
  parts: string[];
  /** Which slot each used figure colour prints from (absent for the regions view). */
  import_map?: SlotMatch[];
  /** Shape map view: per mesh, base64 of two bytes per vertex (crease 0..255, relief with 128 = level). */
  shape?: string[];
}

export interface PickRequest {
  point: number[];
  normal: number[] | null;
  mode: PaintMode;
  angle: number;
  radius: number;
  /** Brush stroke: the rest of the drag after `point` (figure frame, scale 1). */
  stroke?: { point: number[]; normal: number[] | null }[];
  mirror?: boolean;
  grow?: number;
  /** Stamp: the ellipse's semi-axes u then v (6 numbers, figure frame, scale 1), seen along u × v. */
  stamp_axes?: number[];
}

/** `prepare_paint`: with `mirror` asked, whether the figure has a mirror plane to paint across. */
export interface PrepareResult {
  parts: number;
  mirror?: { ok: boolean; error: number; normal: number[] };
}

/** One weak part thickened to its own minimum (strengthen.Local): its triangles from `WeakPoint`. */
export interface StrengthenAt {
  part: number;
  face: number;
  root: number;
  mm: number;
  /** The ball (mm) the weak point was found with (`WeakPoint.probe_mm`): a neck under a thick piece is found wider. */
  probe?: number;
}

/** A thin feature graded by the push at its far end that would snap it (pokefit/joints.py WeakPoint). */
export interface WeakPoint {
  part: number;
  grade: "A" | "B" | "C" | "D" | "F";
  force_n: number;
  width_mm: number;
  depth_mm: number;
  area_mm2: number;
  lever_mm: number;
  length_mm: number;
  volume_mm3: number;
  /** 0 = the section is upright (stress along the layers) .. 1 = flat (pulls the layers apart). */
  flat: number;
  centre: number[];
  normal: number[];
  /** Triangles of `base_parts` naming it for `strengthen_at`: on the piece, and on its weak section. */
  face: number;
  root: number;
  /** How far past the section it is still under grade C (mm). */
  weak_mm: number;
  /** The ball (mm at print size) it was found with: joints PROBE, or NECK_PROBE for a neck under a thick piece. */
  probe_mm: number;
  /** Preview triangles showing the piece that would break off. */
  view_faces: number[];
}

/** pipeline.weak_points. */
export interface WeakReport {
  scale: number;
  height_mm: number;
  points: WeakPoint[];
  /** Grade -> the push (N) it holds at least. */
  grades: Record<string, number>;
  probe_mm: number;
  seconds: number;
}

/** A resized or bent limb (reshape.py `LimbOp`): the tapped triangle names it, as for paint. */
export interface LimbOp {
  part: number;
  face: number;
  /** Joint angle: the limb ends at a valley sharper than this (degrees). */
  angle: number;
  /** Size about the joint (1 = as is). */
  scale: number;
  /** Degrees: tip up (+) / down; an upright limb tips to the front. */
  bend: number;
  /** Degrees: tip sideways. */
  swing: number;
  /** Base width factor at the joint (1 = as is), fading over `reach` of the limb's length. */
  thicken?: number;
  /** Share of the limb's length the base widening fades over (0.05..1). */
  reach?: number;
  /** The fade's exponent: < 1 stays wide longer, > 1 falls off near the joint (0.25..4). */
  steep?: number;
}

/** The limb under a tap (`pipeline.limb_region`). */
export interface LimbRegion {
  part: number;
  face: number;
  angle: number;
  faces: number[];
  /** The preview mesh's triangles showing `faces` (split paint is drawn as sub-triangles: its own numbering). */
  view_faces: number[];
  share: number;
  length_mm: number;
  joined: boolean;
}

export interface PickResult {
  part: number;
  face: number;
  /** Brush stroke: the triangles under the rest of the drag. */
  path: number[];
  distance: number;
  faces: number;
  share: number;
  area_mm2: number;
  /** With mirror: a matching spot on the other side was painted too. */
  mirrored: boolean;
  /** The filament shown under the tap (the colour picker). */
  filament: number;
  /** Stamp: the ellipse in the paint operation's frame. */
  stamp?: number[];
  /** Brush stroke: the drag's points in the paint operation's frame. */
  points?: number[];
}

export interface Underside {
  feet: number[][][];
  /** The flat base the gap fill added (absent from older reports). */
  fill?: number[][][];
  valid: number[][][];
  ring: { x: number; y: number; inner: number; outer: number; steel_od: number; steel_id: number };
  pocket_d: number;
  /** Underside heights as an image (dark = on the bed), drawn over `extent` [x0, y0, x1, y1]. */
  height_png: string;
  extent: [number, number, number, number];
  /** Height (mm) shown as the lightest shade. */
  height_span: number;
}

/** A magnet pocket: figure-frame XY and the height of its opening above the bed (mm). */
export interface PocketPos {
  x: number;
  y: number;
  /** Seat above the bed; null when no figure is under the pocket (placed off the underside: not cut). */
  z: number | null;
}

export interface SteelRow {
  key: string;
  label: string;
  max_scale: number;
  height_mm: number;
  pockets_on_steel: boolean;
  /** full = magnets wholly on steel, partial = centres on steel, off = not on steel. */
  steel: "full" | "partial" | "off";
  floor_z: number;
  /** The floor every row is fitted on: this figure's. */
  floor_diameter: number;
}

export interface Report {
  params: Params;
  object: ObjectInfo;
  ball: BallInfo;
  fit: FitInfo;
  pockets: PocketPos[];
  import_map: SlotMatch[];
  checks: Check[];
  status: Status;
  steels: SteelRow[];
  timings: Record<string, number>;
  underside: Underside;
  /** Estimated colour changes (pokefit/toolchange.py); empty for a one-colour figure. */
  toolchange: Partial<ToolchangeInfo>;
  /** The printability checks were left out (a quick analysis): `analyse` again without `quick` for them. */
  printing_pending?: boolean;
}

export interface ToolchangeCost { changes: number; purge_g: number; minutes: number }

export interface ToolchangeInfo extends ToolchangeCost {
  filaments: number;
  nozzles: number;
  switches: number;
  /** 1-based nozzle per filament in the best split (Bambu's Auto For Flush finds the same or better). */
  nozzle_of: number[];
  one_nozzle: ToolchangeCost;
  /** glTF colour: the cost of each palette size. */
  by_count?: (ToolchangeCost & { count: number })[];
  /** Best-value palette size (before the biggest jump in changes; pokefit/toolchange.best_value_count). */
  best_count?: number | null;
  /** How the print lies on the bed and what that saves (pokefit/printpose.PrintPose). */
  pose?: PrintPose;
  /** Track switch: the spools pokefit would print from share an inlet across the nozzles (`_inlet_summary`):
   *  reloads on the estimated split, the minutes they add, and the filaments ("2 (C4)"). The send panel asks. */
  inlets?: { reloads: number; minutes: number; shared: string[] };
}

/** A print turn: [rx, ry, rz] degrees about the figure's X (+ = front down, back up), then Y, then the bed's
 *  vertical (spins it on the plate; changes no layer). */
export type Turn = [number, number, number];

/** pokefit/printpose.PoseEstimate: the predicted time of one pose (seconds; `seconds` is the sum of the parts). */
export interface PoseEstimate {
  turn: Turn;
  seconds: number;
  /** Layers x a time per layer (+ the model's volume). */
  model_s: number;
  /** The prime tower: layers it rises through x the fitted time a layer (printpose.TOWER_S). */
  tower_s?: number;
  change_s: number;
  switch_s: number;
  /** Track-switch reloads for the spools as loaded (Bambu's estimate leaves them out). */
  reload_s: number;
  support_s: number;
  changes: number;
  switches: number;
  reloads: number;
  layers: number;
  purge_g: number;
  height_mm: number;
  support_mm2: number;
  support_mm3: number;
  bed_mm2: number;
  floating: number;
  gaps: boolean;
  nozzle_of: number[];
  /** False: scored on the thinned soup (a quick estimate while a slider moves). */
  exact: boolean;
  warnings: string[];
}

/** `pipeline.pose_estimate`: a pose's estimate with upright's; {} when the figure does not fit. */
export interface PoseReply {
  estimate: PoseEstimate;
  upright: PoseEstimate;
  /** The automatic pose (no turn chosen). */
  auto: boolean;
  /** Needs more support than upright (printpose.SUPPORT_SLACK). */
  more_support: boolean;
  layer_height: number;
  flexi: boolean;
  /** The pose model's serial: another one (paint, settings or spools changed) makes a found shortlist stale. */
  model?: number;
  /** The project's support threshold angle (degrees): the bed view tints faces past it. */
  support_angle?: number;
  /** The exact estimate of the pose the user's slice was made in (asked with `sliced`): totals from the slice. */
  at_slice?: PoseEstimate;
  /** Printed apart on one plate: the pieces standing beside the turned base (pipeline.plate_layout). */
  plate?: PlatePiece[];
}

/** A piece printed beside the base on one plate: its preview meshes (`p<i>`) and the row-major 4x4 taking them
 *  (preview frame, scale 1) to its own place on the bed (print mm, XY centred, z = 0). */
export interface PlatePiece {
  name: string;
  parts: number[];
  matrix: number[];
  /** mm between pieces in the print file: 8 by layer, the extruder's clearance (~62) printed by object. */
  gap?: number;
}

/** A pose the "Fastest" search offers. */
export type PoseCandidate = PoseEstimate & { more_support: boolean };

/** `pipeline.pose_search_step`. */
export interface PoseSearchProgress {
  done: number;
  total: number;
  finished: boolean;
  best: PoseCandidate | null;
  /** Set when finished: up to 5 distinct poses, fastest first. */
  shortlist: PoseCandidate[] | null;
  unknown?: boolean;
  /** The print changed since the search started (its times are for another one): finished with no result. */
  stale?: boolean;
  model?: number;
}

/** One way to cut the print time (`pipeline.pose_savings`). Nothing is applied until the user picks it. */
export interface SavingOption {
  kind: "spools" | "nozzles" | "move" | "merge" | "layer" | "pose";
  title: string;
  detail: string;
  /** The predicted total with it (s). */
  seconds: number;
  saves_s: number;
  /** Params fields to set; merge = [filament, into]; slots/nozzles for spools; null: done by hand (move). */
  apply: { slots?: number[] | null; nozzles?: number[] | null; merge?: [number, number]; layer_height?: number;
    print_turn?: Turn } | null;
  moves: InletOption["moves"];
  slots: number[] | null;
  nozzles: number[] | null;
  delta_e?: number;
  colour_from?: string;
  colour_to?: string;
  /** merge: the surface that changes colour (mm², print size) and its share of the whole. */
  area_mm2?: number;
  area_share?: number;
}

/** pokefit/pipeline.pose_for_face: the turn laying a tapped flat area on the bed. */
export interface PoseFace {
  turn: Turn;
  /** The flat area's outward normal (figure frame), its triangle count and area (file mm²). */
  normal: number[];
  faces: number;
  area_mm2: number;
}

export interface SavingsReply {
  now: PoseEstimate | null;
  options: SavingOption[];
  /** A two-nozzle printer whose spools were never read: the spool / nozzle ways are unknown, not absent. */
  spools_unread?: boolean;
}

/** pokefit/printpose.PrintPose: the print's turn, and its cost against printing upright. */
export interface PrintPose {
  turn: Turn;
  auto: boolean;
  estimate?: PoseEstimate;
  upright?: PoseEstimate;
  changes: number;
  minutes: number;
  support_mm2: number;
  height_mm: number;
  upright_changes: number;
  upright_minutes: number;
  upright_support_mm2: number;
  upright_height_mm: number;
}

export interface LoadResponse {
  session: string;
  file: string;
  report: Report;
  /** Photos -> 3D only (pokefit/imageto3d.py report): a one-photo model's turn to face front. */
  photos?: { facing?: { turn_deg: number; front_sure: boolean; note: string } | null };
}

export interface Slot {
  slot: string;
  name: string;
  type: string;
  colour: string;
  /** A filament preset the user imported (not one of the project's AMS slots). */
  imported?: boolean;
  /** Why an imported preset cannot print with the project as set up (e.g. its plate). */
  warning?: string;
}

/** The project's own values of the Print settings (pipeline.print_defaults): the "project's (…)" choice. */
export interface PrintDefaults {
  layer_height: number | null;
  wall_loops: number | null;
  infill: number | null;
  brim: string | null;
  bed_type?: string | null;
  /** The project's narrowest line (mm): a layer this tall or taller prints those lines a little wider. */
  min_line_width?: number | null;
}

/** A filament loaded in the printer (pokefit/printer.py). */
export interface AmsSlot {
  slot: number;
  label: string;
  colour: string;
  type: string;
  name: string;
  /** Nozzle the AMS unit feeds (firmware id: 0 right, 1 left); null = either (track switch) or unknown. */
  extruder?: number | null;
  /** Bambu filament id of the spool (tray_info_idx, e.g. GFL99 = Generic PLA); "" when unknown. */
  filament_id?: string;
  /** The Filament Track Switch inlet the unit feeds (0 / 1; units A and C share one, B and D the other on the
   *  user's X2D); null without a switch. One filament per inlet stays loaded. */
  inlet?: number | null;
}

/** One way to print when spools share a track-switch inlet (`pipeline.inlet_advice`). */
export interface InletOption {
  kind: "keep" | "spools" | "nozzles" | "move";
  title: string;
  detail: string;
  /** Estimated colour-change time of this way (s): the print takes the sliced time + advice.reload_s
   *  - advice.seconds + this. */
  seconds: number;
  reloads: number;
  /** The tray each filament prints from this way (file order), or null: as now. */
  slots: number[] | null;
  /** Pin these nozzles (1 left, 2 right; a new slice), or null: as sliced. */
  nozzles: number[] | null;
  /** Spools to move by hand first (kind "move"). */
  moves: { filament: number; spool: string; colour: string; to: string; swap_with: string | null }[];
}

/** `pipeline.inlet_advice`: {} (no switch / not known), {reloads: 0}, or the reloads now with the ways round them. */
export interface InletAdvice {
  reloads?: number;
  /** Estimated colour-change time of the print as it is (s). */
  seconds?: number;
  /** The reloads' time (s), which the slicer's estimate leaves out (the firmware reloads, not the G-code). */
  reload_s?: number;
  /** The spools sharing an inlet across the nozzles. */
  shared?: string[];
  options?: InletOption[];
}

/** What the printer is doing (pokefit/printer.py PrintProgress). */
export interface PrintProgress {
  state: string;
  job: string;
  percent: number;
  layer: number;
  layers: number;
  remaining_min: number;
  /** Firmware extruder ids: 0 right, 1 left. */
  nozzles: { id: number; temp: number; target: number }[];
  bed: number;
  bed_target: number;
  error: number;
}

/** What a print file will print (POST /api/printer/print preview). */
export interface PrintPlan {
  plate: string;
  name: string;
  file: string;
  filaments: { filament: number; preset: string; type: string; colour: string; bed_temp: string; slot: number;
    spool: AmsSlot | null;
    /** The nozzle the file was sliced for (slice_info group_id: 1 left, 2 right); null when not one nozzle or unknown. */
    nozzle?: number | null }[];
  /** beambam's reading of the G-code (`beambam analyze`, file only); null with `check_error` when it failed. */
  check: PrintCheck | null;
  check_error: string;
  /** beambam's filament -> tray check against the live AMS (reads the printer); null with `mapping_error`. */
  mapping: PrintMapping | null;
  mapping_error: string;
}

/** `printer.print_plan` (beambam `ams map --json` / daemon `/print/plan`). Errors refuse the print; warnings need
 * the user's OK, which "Start print" gives (`accept_warnings`). */
export type SupportMode = "auto" | "plate" | "off";

/** Project slot i against the i-th loaded AMS tray (pokefit projectsync.compare). */
export interface ProjectSync {
  differs: boolean;
  /** Slots that already match (material and colour) among those the printer has a spool for. */
  same: number;
  project: number;
  printer: number;
  /** The project's plate (curr_bed_type). */
  plate: string | null;
  rows: { index: number; same: boolean;
    project: { type: string; colour: string; name: string } | null;
    spool: { label: string; type: string; colour: string; name: string } | null }[];
}
export type BrimType = "auto_brim" | "outer_only" | "no_brim";

export interface PrintMapping {
  /** beambam's hash of this plan: POST /print with it starts only this plan (beambam ≥ 1.9). */
  digest?: string;
  filaments: { filament: number; type: string; colour: string; nozzle: string;
    tray: { tray_id: number; label: string; type: string; colour: string } | null;
    errors: string[]; warnings: string[] }[];
  errors: string[];
  warnings: string[];
  notes: string[];
  /** The daemon's verdict (`/print/plan`): no errors, and whether warnings need the user's OK. */
  ok?: boolean;
  needs_confirmation?: boolean;
}

/** `printer.print_file_check`: what the sliced G-code does, as beambam reads it. */
export interface PrintCheck {
  seconds: number | null;
  grams: number | null;
  /** Filament thrown away: purge + prime tower (beambam `waste_g`). */
  waste_g: number | null;
  /** Commanded purge alone; 0 when a prime tower takes the purges. */
  purge_g: number | null;
  tower_g: number | null;
  nozzle_swaps: number | null;
  tool_changes: number | null;
  /** Filament id -> nozzle index (0 / 1). */
  nozzles: Record<string, number | null>;
  warnings: string[];
  hints: string[];
}

/** What became of one imported Bambu preset. */
export interface PresetNote {
  kind: "filament" | "process" | "printer";
  name: string;
  status: "used" | "approximate" | "skipped" | "available";
  note: string;
}

export interface Config {
  steels: Steel[];
  default_steel: string;
  ball_scales: number[];
  params: Params;
  slots: Slot[];
  default_slot: number;
  /** The project's own process first, then imported process presets for the same printer. */
  processes: string[];
  /** The first of `processes` is the bundled figure process (`params.process` null) and the second the project's
   * own (`params.process` "project"); false: the first is the project's own. */
  figure_process?: boolean;
  presets: PresetNote[];
  reference: string;
  printer: string;
  process: string;
  slicer: string | null;
  /** "local": the Python server with Bambu slicing; "browser": the in-page engine. */
  engine: "local" | "browser";
  /** Native inner radius of the ball model (mm): inner diameter = 2 · this · ball scale. */
  ball_r_inner: number;
  /** Local engine with a reachable ComfyUI: "From photos" can make a figure. */
  photos?: boolean;
  /** Local engine with beambam installed: the printer's loaded filaments can be read. */
  printer_link?: boolean;
  /** The beambam daemon the site is connected to (browser engine): it slices and prints. */
  beambam?: string;
  /** The project's own layer height, walls, infill % and brim (the Print settings' "project's" choice). */
  print_defaults?: PrintDefaults;
  /** The same with each imported process preset applied (by name, `Params.process`): what "project's" means then. */
  process_defaults?: Record<string, PrintDefaults>;
  /** The project's filament list against the loaded spools (pokefit projectsync.compare); null without both. */
  project_sync?: ProjectSync | null;
  /** The build plate marker the printer read (X2D device.plate.cur_id), not decoded into a type. */
  printer_plate?: string | null;
  /** The plate on the printer by Bambu's name, when its marker is a known one (printer.PLATE_MARKERS). */
  printer_plate_name?: string | null;
  /** The printer has a Filament Track Switch: any AMS spool can feed either nozzle. */
  track_switch?: boolean;
  /** The printer's loaded AMS filaments (once read): the slots colours are matched to. */
  ams: AmsSlot[];
}

export interface SliceResult {
  ok: boolean;
  seconds: number;
  grams: number;
  warnings: string[];
  error: string;
  copies: number;
  wall_time: number;
  support_seconds: number;
  grams_per_filament: number[];
  features: Record<string, number>;
}

export interface SliceVariants {
  off: SliceResult;
  auto: SliceResult;
  x10?: SliceResult;
  supports_needed: boolean | null;
  /** The sliced print file (.gcode.3mf) of the recommended variant, ready for the printer. */
  print_file?: { name: string; path: string; url: string; file: string } | null;
  /** AMS slot each filament of the print file is sliced for (once the printer's AMS was read). */
  ams_slots?: number[] | null;
  /** Filaments (1-based) whose AMS slot is a guess: no loaded spool was close to their colour. */
  ams_guessed?: number[];
  /** Material swaps and mixes to know of before Start print. */
  ams_notes?: string[];
}

export interface Job<T> {
  state: "running" | "done" | "error";
  result?: T;
  error?: string;
  /** What a long job is doing now (photos -> 3D). */
  progress?: string;
}

export interface ExportResponse {
  files: { name: string; path: string; url: string }[];
  status: Status;
  note: string;
  import_3mf: string | null;
}

/** How one figure filament maps onto a slot of the user's project (for the import file). */
export interface SlotMatch {
  source: number;
  colour: string;
  target: number;
  target_colour: string;
  delta_e: number;
  /** Beyond the project's slots: Bambu adds a filament on import; set its colour there. */
  new: boolean;
  /** The figure prints with it (false: a palette colour not painted yet). */
  used?: boolean;
  manual: boolean;
}

/** One past print (`printer.history_entry`): the Bambu Cloud's record, or a print file still on the printer. */
export interface HistoryTask {
  id: string;
  title: string;
  design: string;
  design_id: number;
  instance_id: number;
  profile: string;
  plate: number;
  /** finished / failed / cancelled / printing, or "on the printer" for a file the cloud does not list. */
  status: string;
  /** cloud_slice (MakerWorld / Handy), lan_file (Bambu Studio over the network), auto_repeat, file. */
  mode: string;
  start: string;
  seconds: number;
  grams: number;
  colours: string[];
  cover: string;
  snapshot: string;
  /** The print file in the printer's cache/ folder ("" when gone): the settings a reprint uses. */
  printer_file: string;
}

export interface PrintHistory {
  tasks: HistoryTask[];
  cloud: boolean;
  note: string;
  errors: string[];
}

/** An object of a reprint's source; identical ones listed once (`objects`: all their ids). */
export interface ReprintObject {
  id: string;
  name: string;
  faces: number;
  size: [number, number, number];
  /** Copies the last print made (0 when unknown). */
  count: number;
  objects: string[];
}

export interface ReprintSource {
  source: string;
  source_name: string;
  print_file: string;
  objects: ReprintObject[];
  colours: string[];
  title: string;
}

export interface ReprintCopy {
  object: string;
  count: number;
  colour: string;
}

export interface ReprintResult {
  file: string;
  seconds: number;
  grams: number;
  grams_per_filament: number[];
  colours: string[];
  order: { object: string; filaments: number[] }[];
  warnings: string[];
  by_object: boolean;
  url: string;
}
