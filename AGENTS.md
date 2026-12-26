# AGENTS.md — handoff guide for coding agents

Read this first, then `NOTES.md` (the working tracker: open items, measurements, decisions).
`README.md` is the user-facing description; `docs/superpowers/` holds the original spec and plan.

## What this is

**pokefit** (live at https://pokefit.party) fits any 3D-printable figure (3MF / STL / OBJ / GLB) inside a
printed Pokéball (MakerWorld "functional Pokéball - no glue"), scaled to the largest size that fits; cuts
1–3 pockets for 4 × 2 mm disc magnets so it snaps onto a thin steel disc (or a washer) glued in the ball; colours
single-colour models (tap-to-paint) and turns a GLB's texture into filament paint; checks printability;
exports Bambu Studio 3MFs and (locally) slices them with the Bambu Studio CLI.

One Python engine (`pokefit/`) runs two ways:
- **Locally**: `python -m pokefit serve` (HTTP server + the web UI), or the CLI `python -m pokefit fit …`.
- **In the browser**: the same package zipped into Pyodide in a Web Worker (`web/src/worker.ts`,
  `web/src/engine/boot.ts`); manifold-3d WASM does the booleans (`pokefit/geom.py` → `_manifold_js.py`).
  `web/src/api.ts` uses the local server when the page is served by it, else the worker. The site slices and
  prints only through a beambam daemon on the user's own device (`web/src/beambam.ts`, docs/integration.md); the
  site itself never slices.

## Hard rules (the user's, non-negotiable)

- **The repo is PUBLIC.** Commit as `tribixbite <381345+tribixbite@users.noreply.github.com>`. On a new
  clone set it locally first:
  `git config user.name tribixbite && git config user.email 381345+tribixbite@users.noreply.github.com`.
  No personal emails, names, home paths or private data in commits.
- **Never commit model files**: `*.3mf *.stl *.skp *.skb *.dae`, `original/`, `printed/` (third-party
  designs and personal models; all git-ignored). The ball ships only as measurements
  (`pokefit/profiles/ball_functional_pokeball.json`).
- **Every push to `main` redeploys the live site** (no tags/releases). Push only when the user asks or the
  round's work is done and verified; then watch CI: `gh run list -L 2` and `gh run watch <id> --exit-status`.
- Never `git reset/revert/rebase/force-push` or rewrite history without explicit permission. Never run a
  recursive delete (`rm -rf`, `Remove-Item -Recurse`); use a new directory name instead. Never create
  `foo_fixed.py`-style copies; edit the existing file.
- Never post on GitHub/anywhere (issues, comments) without per-instance approval.
- Conventional commits, signed with an em dash + model name (e.g. `— Opus 5.5`), no "Claude" mention,
  no co-author trailer. After each round: commit, and update `NOTES.md` (prune finished items — history
  lives in `git log`).
- Use **bun** (never npm/npx) for the web app; TypeScript over JS. Dark, mobile-friendly UI.
- Run the gates before committing (below). Report compromises and anything unverified honestly.
- Screenshots shared with the user: under 2000 px per side and under 4 MB.

## Setup on a fresh clone

```bash
pip install -e ".[dev]"            # Python ≥ 3.11; add ".[full]" for pymeshlab self-intersection checks
cd web && bun install && bun run build && cd ..
python -m pokefit serve --open     # http://127.0.0.1:8765/
```
Optional, for slicing: Bambu Studio installed (Windows default path, or set `POKEFIT_BAMBU` to the
executable). Without it, slice features report "not found" and the slicer tests skip.

Files NOT in the repo (tests needing them skip; get them from the user if needed):
- `pokeball.3mf` (repo root): the ball model, MakerWorld #2045372. Needed to export the bottom shell (flat floor for the steel)
  STL and for `tests/test_ball.py`.
- `pokeball60goodPrinted.3mf` (repo root): the user's real Bambu project (X2D, 0.4 nozzle, PETG, 0.16 mm,
  process "printed_ball_shells"). Without it the bundled copy `pokefit/profiles/x2d_petg_printed_ball_shells.json`
  is used. Don't use a figure file's own printer settings for time estimates (MakerWorld files carry
  someone else's printer).
- Real test figures from the original machine's `~/Downloads`: `dragonwithegg+eyes+multicolor.3mf`
  (painted multi-colour 3MF), `eevee+v3 (1).3mf` and `eevee+v3_stls.zip` (floating tail, colorize),
  a Manex3D AI Squirtle GLB (colour in the *emissive* texture), LEGO GLBs (`41714-1-dbix_conv_v3.glb`,
  600k triangles), `DamagedHelmet.glb` (non-manifold).

## Gates (run all before committing; CI runs the same in `.github/workflows/deploy.yml`)

Run Python gates in a venv with CI's (latest) dependency versions — CI installs `pip install -e ".[dev]"`
fresh, and newer numpy/Pillow stubs have twice failed CI on code a stale global Python passed:
`py -3.11 -m venv .venv && .venv/Scripts/python -m pip install -e ".[dev]"` (git-ignored).
```bash
.venv/Scripts/python -m mypy       # strict-ish, must be clean
.venv/Scripts/python -m pytest -q  # ~145 tests, ~100 s; real-file/Bambu tests skip without their files
cd web && bun run typecheck && bun test && bun run build
node scripts/engine-smoke.ts       # (from web/) the whole engine under Pyodide in Node 24 (~25 s): load, analyse,
                                   # magnets, colorize, export, GLB flat + textured colour
```
`node web/scripts/engine-split.ts FILE ['[[body],[piece]]'] ['{params}']` runs the site's engine (Pyodide) on a real
file's colour split: tell an engine difference from a page one. The site remembers settings (localStorage
`pokefit.prefs.v1`, e.g. `figure_height`): reproduce with those params, not the defaults.
End-to-end checks worth doing for engine changes (see `.claude/skills/pokefit-verify`):
open a real file in the local UI, export, and `python scripts/verify_export.py <export.3mf>` (paint
summary + Bambu slice: time, grams, colour changes, purge).

On a machine where the native packages do not install (Termux on the user's phone: no manifold3d/trimesh wheels),
the engine still runs under Node: `node scripts/engine-smoke.ts` works there and covers the Python engine, and
`python -m mypy pokefit/<files> --ignore-missing-imports` checks types. `bun run build` then stops at
`config.json` (it imports pokefit natively); CI builds it. Run bun as `env -u BUN_BINARY_PATH bun …` inside a
Claude Code session (else `bun` re-runs Claude Code).

## Architecture map

| Python (`pokefit/`) | Role |
|---|---|
| `pipeline.py` | `Params` (every UI setting), `Session` (per-file caches: orientation frames, height fields, topology, paint), `analyse`, `export`, `preview_glb` (uncoloured mesh per part) + `preview_faces` (colour index per face: a paint edit recolours the shown glTF in place; its triangles are not the part's, split paint being drawn as sub-triangles: `PreviewMeshes.sources` / `view_faces` map them for Reshape's highlight), `pick`. Results that depend only on shape are cached per session (`shape_key`, `COLOUR_ONLY`), pocket cuts / overlap clips / face maps by geometry digest. `analyse(printing=False)` (the UI's first call: `quick` in webapi/server) leaves the printability checks for a second call (`Report.printing_pending`). `reopened` (in both loaders): an export's base settings and old pockets applied before that first analysis, so the UI's next call is a cache hit. Start here. |
| `model3mf.py` | 3MF read (lazy per object, regex fast path) / write (Bambu flavour, settings carried); STL/OBJ; `remesh_part` (carries per-triangle attributes after a boolean, incl. split paint via `paint.remap_tree`). |
| `conform.py` | Shape for the ball: bend limbs lying out past the floor up along the sphere (`lift_start`: 2.1 mm inside the floor's reach, the tuned start on a steel's own seat), press/fill a flat base over the steel disc, or over a region (`Params.fill_area`: steel / all / circle / drawn `fill_shape`; `base_fill(region)`: a cell is filled only when ALL its underside is within the fill height, so the base is never taller than the gap + `FILL_OVERLAP`). `conform_shape` (bend + press, cached per spec without its fill: `Session._shapes`) then `conform_fill`: a fill edit only re-fills. Vertex moves only (paint survives) + a separate "flat base" part. Magnet pads (`Session.pads`, `PocketSpec.pad`) are flat-base parts too. |
| `presets.py` | Bambu preset exports (.bbscfg / .bbsflmt / preset zips): read, resolve `inherits` against installed system profiles, merge into the reference settings; plate-compatibility check. |
| `printpose.py` | How a print lies on the bed (`Params.print_turn`: None = auto, else [rx, ry, rz] degrees, R = Rz·Ry·Rx, `normal_turn` wraps to (-180, 180]; rz spins it on the plate and changes no layer). `PoseModel` (one per geometry + paint + nozzle pins + spool inlets + settings: `pipeline.pose_model`) estimates any turn: layer use -> `toolchange.plan` + `simulate(inlet_of=)` (reloads) + prime-tower layers (`tower_layers` x `TOWER_S`) + volume (`VOLUME_S_PER_MM3`) + supports (`SUPPORT_S_PER_MM2` x area over the support angle), weights fitted on 22 Bambu slices of three prints (`scripts/pose_calibrate.py` slices, `scripts/pose_refit.py` fits on relative errors; its own CHANGE_S/SWITCH_S, the colour card keeps toolchange.py's); `fixed` pieces (one plate of pieces printed apart) add their layers unturned; `quick` scores a thinned soup (`COARSE_MAX`) with cached nozzle splits. Gaps (shell hulls) and floating pieces veto a pose. `search` = generator over Fibonacci up directions, refined, top re-scored exactly, shortlist of `SHORTLIST` poses `SEPARATION` apart (steps of `STEP_SECONDS`, or the caller's `budget_ms`: `pipeline.pose_search_start/step`, `StepBudget`); `choose` = the automatic pose (the best of the search's poses needing no more support than upright: `SearchProgress.calm`, saves `MIN_GAIN`); one colour and flexi stay upright; supports off: poses needing more are not shortlisted. Replies carry the model's `serial` (a search on a changed print answers `stale`). `pipeline.safe_pose` (analysis, export, plate of 10: upright if the pose fails) + `pose_check` (report "Print pose"). `pipeline.pose_estimate` (live readout; `sliced` -> `at_slice` for totals from the user's slice), `pose_for_face` (lay a face down), `pose_savings` (spools / nozzles / move via `_inlet_options`, merge two close colours, thicker layers, the found pose: offered, never applied). `_write_print`: the parts stay upright and the build item carries the turn (`PlateObject.turn`); `POKEFIT_META` `print_turn` makes `read_project` drop it, so a reopened export stands upright. |
| `toolchange.py` | Colour-change cost: per-layer filament use from paint, per-nozzle simulation, best X2D nozzle split, cost per palette size (report `toolchange`), `best_value_count` = a glTF's "auto" palette size (`Session.auto_texture_count`). Calibrated on Bambu slices. |
| `printer.py` | The printer via beambam: its CLI (a subprocess: beambam has its own venv and cannot run in Pyodide), or a running beambam daemon when `POKEFIT_BEAMBAM_URL` is set or `pokefit serve` finds one on this machine (`find_local_daemon`; serve also moves off a taken port: `server.bind_free`) (`POKEFIT_BEAMBAM_TOKEN` for its `--auth-token`; `/state`, `/print/plan`, `/print`, `/print/upload` for a daemon on another machine). Loaded AMS filaments, per-unit nozzle routing, track-switch detection, `print_progress`, `print_file_check` (`beambam analyze`, reads the file only), `print_plan` (beambam's spool check, reads the printer), `send_print` (the only call that changes the printer: on "Start print", `accept_warnings` only after `print_plan`'s warnings were shown), `CameraProxy` (live view child, tree-killed); colours matched with `remap.match_slots`. Credentials live in `~/.x2d/credentials`, never in the repo. |
| `imageto3d.py` | Photos (front/left/back[/right]) -> coloured GLB via a local ComfyUI running Pixal3D (`python -m pokefit photos`, UI "Make one from photos", `POST /api/photos`). |
| `photoclean.py` | Ordinary photos (stock, off-angle, in a ball) -> clean front/left/back views with Qwen-Image-Edit-2511 in ComfyUI (`photos --clean`, dialog "Or ordinary photos"), then `imageto3d`; `--pose` adds an OpenPose skeleton (`pose_skeleton`, arms down) as the last reference. Weights listed in its module doc. |
| `gltf.py` | GLB/glTF → one part with colour as split Bambu paint; `TextureColours` re-cuts the palette (`Params.texture_colours`, plus `texture_details` high-contrast detail filaments). Module doc explains the algorithm. |
| `paint.py` | Bambu `paint_color` (TriangleSelector) format: decode, remap states, split trees (`parse_tree`/`encode_tree`/`split_children`/`leaves`/`remap_tree`). |
| `colorize.py` | Tap-to-paint: magic wand (`Topology.wand`: loop + part candidates on a bend field, watershed-snapped edge, `PaintOp.level`), soft edges (`Field`: per-vertex signed distance, `Topology.soft`/`brush_field`/`stamp_field`, written by `PaintState.paint_field` via `paint.overlay` as split paint, exact field on a split lattice), stamp (`PaintOp.stamp`), `Topology.shape_map` (crease + relief bytes for the "Shape map" view), topology (convex/concave edges), regions by mode (wand/part/region/piece/fill/brush/face/stamp; part/region regions under `MIN_REGION` of the piece are crease noise, shared out by `Topology._absorb`), `PaintReplay` (Session `_replay`: a new paint step replays only itself), brush strokes (`PaintOp.path`, gaps joined), fills bounded by paint (`PaintState`, bucket fill), `PaintOp.mirror` (`mirror_plane`: distance field of the surface + Fibonacci scan + refine), `PaintOp.grow` (Dijkstra band + majority smoothing), `PaintOp.line` ("Cover line": `Topology.line_width` measures the engraved line round a region per stretch of its outline from the depth under a multi-scale grey closing of local relief; `soft(widen=)` paints to its far rim), `colour_pieces` ("Split by piece": a colour's connected patches,
seeds for "fill" steps; a fill also takes the slivers of its colour in split triangles round it), `Topology.specks` (`Params.despeckle` mm² at print size; a patch that is most of one paint step is kept: `PaintState.deliberate`), `apply_paint` / `op_faces`. |
| `repair.py` | Mesh repair like Bambu Studio's "Fix model" (`repair`, `repair_part`, `repaired`): run on load (`FigureObject.parts`, `read_gltf` with `TextureColours.reindexed`) and on every boolean result (pocket cut, overlap clip, flat base). Index-sound meshes keep their topology (only coincident vertices are nudged apart, `_unpinch`); broken ones are welded, folds dropped, edges on >2 faces paired by angle (`_pairs`), fans split (`_separate`), winding two-coloured (`_consistent`), holes fanned (`_fill`), inside-out shells turned. `RepairInfo` -> report `object.repaired` + "Mesh repaired" check. |
| `stlcolour.py` | Coloured STL export (`write_coloured_stl`, in `export()`): split paint as sub-triangles with T-junctions fanned (`coloured_triangles`), parts joined into one solid with colours carried by `face_map` (`united`), VisCAM/SolidView 15-bit colour per triangle. |
| `simplify.py` | Import-time simplification (`Params.simplify`: a triangle count, or a share of the file's 0..1 = the UI levels, `simplify.resolve`): meshoptimizer's WASM (`vendor/`, npm 1.3.0) via wasmtime locally and the worker's WebAssembly in Pyodide (identical output); `meshopt_SimplifyRegularizeLight`, 0.1 % error cap, fold cleanup; paint carried per nearest triangle, glTF colour sampled after (`read_gltf(path, simplify)`). `Session.use_simplify` reloads the file when the setting changes. |
| `strengthen.py` | Strengthen thin parts (`Params.strengthen` mm): voxel parity fill + EDT local thickness at print size, taper from the join (full target) to the tip (`TIP`), necks get the full target; pushed only across a feature (`ACROSS`: the inward ray must leave the solid nearby), so points and rims do not grow knobs (an incised line's gate is closed: `_fill_grooves`). The part gains a solid, not moved vertices (`thicken` -> `Thickening.shells`, `with_shells`): an offset of the surface by the push on a 0.1 mm grid (`_shell`: two passes, distance to dense samples + exact triangle distance, front-facing grown samples via a 4D power-distance KD query for concave joins, `_marching_tets`, `_tidy`), united with the part (manifold), paint carried by `remesh_part`. Single features (`Local`, from weak points) are instead stretched across their thin directions (`_stretch`: vertex moves only, `Thickening.moves`; same triangles, so paint and relief stay; a bent sheet thickens on its convex side and widens evenly, `_even_sheet`, so a panel painted on its concave face keeps its size). Paint and taps name `Session.base_parts` (before strengthen); `unit_parts`/`figure_parts` carry the shells (`Session.thickened`). Runs in `Session._conformed` after conform. |
| `joints.py` | Weak points: thin features (what a PROBE-mm ball does not fit in: opening of the voxel solid, `thin_parts`) graded by the push that snaps them at their weakest section (geodesic slabs from the root, area from the slab projected onto the section plane, section modulus about the weak axis, lever to the far piece, sigma lower when the section lies flat). `weak_points` -> `pipeline.weak_points` (`POST /api/weak_points`, worker `weak`); each names base triangles `face` (piece, at the end of its stretch under GOAL) and `root` (section) for `Params.strengthen_at` -> `strengthen.Local` (`feature_along`: only that feature, frame-independent). `reinforcements`: Bambu modifier volumes (`Part.settings`, `Params.reinforce`, export only; reopening drops them). |
| `flexi.py` | Flexi (print-in-place) figures: `find` (in `FigureObject.parts`, after the repair; `obj.flexi` = `FlexiInfo`) splits parts into bodies, joins bodies under TOUCH into pieces, and names a piece flexible when a chain of joints (gap TOUCH..JOINT_GAP + interpenetrating boxes) links it to the main piece; mixed parts are split. `Session.flexible` / `rigid`: the fit points, floor, conform (`_with_links` puts the links back), pads, the underside (`_underside_field`: links out, `keep_out` cells empty) and strengthen ignore them. `clear_joints` (in `analyse`, print mm, `Params.flexi_gap` 0.3 / `flexi_wall` 1.0, cached), per link on a grid over it (signed distances: EDT of surface-sample voxels + ray parity, `_signed`): links whose wall (`_piece_thickness`: 25th percentile of `_thickness`, twice the depth of an inward walk along the field's gradient, or the chord where that is far longer: a convex edge) is under `flexi_wall` (at most `WALL_MAX` 2 mm) grow by half the lack (MAX_GROW 0.3 a side, not below the bed); each link keeps `gap` from rigid parts and links already done (as cut), and keeps to its side of a per-point dividing line with links still to do (`_line_offset`: thickness + room on the far face, so both sides end equally thick); `_marching_tets`, simplified (`_lighter`), crumbs dropped. UI: Size card "Scale %" (unclamped `figure_scale`), "Joint clearance", "Thicken links to". |
| `joinpieces.py` | Pieces of a file that plug together (a flame's square peg into a socket on the back): `features` finds pegs/sockets (a flat face ringed by right-angle walls facing out = peg, in = socket; min-area rectangle, fill, depth), `find_joint` matches them by size, seats the peg (`_seat`: as deep as it goes, then `OVERLAP` 0.2 mm so the solids fuse) and picks the turn with the fewest piece points inside the base. `Params.join` (None = auto for files of <= `JOIN_AUTO_MAX` objects) -> `Session.joints` / `obj` returns a joined `FigureObject` ("4+2", the socket's piece is the base; `chosen` = the picked one). Joined, a multi-colour figure prints as one piece layer by layer WITH the prime tower ("by object" drops it). `Params.join_apart`: the same fit printed as its pieces (`pieces_apart`: found by part name, each moved piece stood on its peg, narrowed `peg_clearance` a side: `JOIN_PEG_CLEARANCE` 0.10 + `JOIN_PEG_TILT` 0.12 x sin(socket tilt in the base's print pose; auto pose = on its side), about the peg re-measured on the moved parts (`_refit_peg`: the pipeline's vertex moves shifted the Cyndaquil's peg 0.79 mm, and the narrowing about the file's peg missed a wall)). `Params.print_piece` `ALL_PIECES` (-1, default) = every piece side by side on ONE plate, one print by layer with the tower: `apart_piece` returns the base as `PrintParts` carrying the others (`fixed`: they stand as they are, the pose turns only the base); `PoseModel(fixed=)` and `_print_use` add their layers, `_write_print` -> `write_objects` (`_row_positions`, `PIECE_GAP`), the "Print pose" check says what one print per piece would take (`_one_plate_note`: the Cyndaquil on one plate Bambu 297 min vs 131 + 35 apart), `plate_layout` (pose reply `plate`, with the row `gap`) lets the bed view stand the pieces beside the base. 0.. = that piece alone (report `object.pieces`). `Params.one_plate` BY_OBJECT (default) prints the plate piece after piece with a prime pillar each (`seqprint.py`, below), only where `plate_by_object` (a local Bambu CLI); else by layer round the tower. |
| `seqprint.py` | A plate of pieces by object (Bambu drops the prime tower then): `_slice_by_object` slices once without pillars (`layer_tools` / `layer_orders`: filaments per object per layer, in order), then with a cell per filament in front of each piece (`pillar_bands`/`pillar_parts`, parts of that object in a `grid_shape` grid; `cell_size` = sqrt(prime volume / layer height), 15 mm at 0.2; a cell is solid only on layers where a change primes on it (`primed_into`, `PILLAR_SETTINGS`) and sparse between (`PILLAR_SPARSE` 2 walls 15 %), like Bambu's tower; a layer's unused filament's cell prints in one it uses, so no extra change; up to the piece's last changing layer; band edges at layer top + `BAND_LIFT`), then `reorder`s each change's pillar unit to right after the change (unretracts rebalanced), checks `primed` (on a pillar / flushed `M620.10 L>0` / bare) and `layer_orders` (same filament order as pass 1), and `rewrite`s G-code + md5 (Bambu's file kept as `.bambu.zip`). `_write_print(by_object=)`: gap = `extruder_clearance_max_radius` + 2 (`clearance`), plate order unless a non-last piece passes the rod height (`_sequence_order`). `PoseModel(sequential=)` stacks the pieces' layers and prices pillars by volume. Cyndaquil: 164 min (131 without pillars) vs 297 by layer, 157/158 changes on a pillar + 1 flushed. |
| `splice.py` | `Params.one_plate` SPLICED (2+ pieces, with `Params.copies` each): `_slice_spliced` slices each piece alone by layer with its own tower (`_write_print(splice_piece=)`: by-object row + `SPLICE_MARGIN`, tower behind the piece within its x span or past its far edge, `_splice_tower`; later slices pinned to the first's `filament_maps`; a piece is moved along the row (`splice_shift`) and re-sliced until `shortfall` = 0: every move below a finished piece's top keeps the extruder clearance from what it really printed (Bambu's rib-wall tower reaches ~13 mm past its square)), `splice_all` joins the pieces (each but the last without end G-code; per hand-off: lift to the tallest finished top + `SAFE_LIFT`, the next piece's flush settings, "switch again" load, nozzle load line at Y 0; later pieces without homing/probing/levelling, first travel at the safe height, labels, `M624`/`M639` masks, `M73 L` shifted, `M73 P R` rescaled), `check_all` (after each piece's done marker, every segment below its top vs its `extent`, 60 mm) and `rewrite_files` (md5, summed slice_info). PRINTED 2026-12-20: 4 Cyndaquils, bodies then flames, 234 min vs 524 joined. 3+ pieces: sliced, not printed. |
| `colorsplit.py` | "Print as pieces by colour": a one-object painted figure cut into a body and pieces by colour group. `surface` (all shells united, filament per face), `region` (a group's largest connected patch: the same colours elsewhere stay on the body), `candidates` (share window, `CONNECTED`, compactness = seam / sqrt(area)), `fit_plane` (PCA + Nelder-Mead on a smooth count, offset at the seam's weighted median, `misplaced`; faces in the plane count as on the cut: `ON_PLANE`), `changes` (colour changes estimated per 0.2 mm layer; pieces stand on their cut), `suggest` (clean cut, `seam_width` >= peg + walls, changes <= `SUGGEST_SAVING`; reasons in `Suggestion.skipped`), `split` (`_cut_once`: manifold plane trim, the piece = the side's components mostly the region, the rest = the other half-space + the side's others (NOT `body - piece`: shared surfaces leave a zero-thick skin); the cut sits `NUDGE` into the piece and slides `SLIDE` toward the body while no peg fits; `place_joint`: square peg at the pole of inaccessibility of the overlap of both sections, socket inside the body with `WALL`; `_as_part` drops crumbs, carries paint, `_paint_joints` paints cut/peg/socket/slivers like the surface round them). `best_cut`: the flat cut when it is clean (`FLAT_CLEAN`), else a cut along the seam (`fit_shell`) when cleaner, under `THROUGH_MAX` cut-through and with `peg_room`: a lift direction d (Fibonacci + refine, `_ShellScore`), the region's outline seen along d (`footprint`: raster, `OUTLINE_SMOOTH`), its underside eroded by a `SHELL` ball (`_under`); the piece = body ∩ prism(outline − `CLEAR`) ∩ `height_solid`(under + CLEAR), the body loses prism(outline) ∩ height_solid(under); peg on a landing flattened where the body under it is thickest (`_shell_peg`); `Joint.walls`/`surfaces` paint the recess and walls. `piece_faces` = the faces a cut really puts on the piece (the change estimate counts them, not the colour region). `pipeline.split_by_colour` writes `<stem>_split.3mf` with `SPLIT_MADE_KEYS` (reopens joined, apart, spliced). None of the user's 8 painted figures gets a suggestion (NOTES). |
| `reprint.py` | "Print again" (Printer card history): `build_plate` writes `CopySpec` copies (object, count, colour) of a source 3MF, each copy its own object in the order given (by object Bambu prints them so; every copy but the last under the gantry rod: `seqprint.clearance`), on the settings of the file the printer printed (`print_file_settings`, `used_filament`: its filament copied per colour); `slice_reprint`, `print_order` (objects and `T`s from the G-code), `printed_counts`, `source_objects`. A printer's print file is usually G-code only: meshes then come from the MakerWorld design (`printer.pull_design`). `printer.print_history`: cloud tasks (`beambam cloud-history`) + the printer's `cache/` files (`printer_file_name`: "/" becomes "2f"). |
| `flush.py` | Purge volumes from colours, a port of Bambu Studio's (`FlushVolCalc.cpp`, `FlushVolPredictor.cpp`: measured colour datasets from the installed slicer's `resources/flush`, CIEDE2000 within 5, else the HSV/luminance formula in 32-bit floats; nozzle minimum `get_min_flush_volumes`; dataset per nozzle VARIANT, "Bowden Standard" for the X2D's right nozzle). `matrix(settings, colours)` = `flush_volumes_matrix`; equals Bambu's own on 4 projects (1693 entries). `slicer._filaments_from` always rebuilds it from the colours given, and `Session.print_settings` gives the spools' colours once the printer is read (the CLI never recomputes it). |
| `filkeys.py` | Which Bambu settings are per-filament: by name (`profiles/filament_keys.json`, from `scripts/filament_keys.py`), never by array length (printer/process arrays of 2/4/6/12 were re-ordered as filaments). |
| `oldpockets.py` | Re-opening an export: `strip_pockets` (in `FigureObject.parts`, before the load repair) finds pokefit's pockets by shape, removes them (repair closes the holes) and drops "flat base" parts; `Session.old_pockets` -> report `object.old_pockets` -> UI `placeOldPockets` sets manual pockets. |
| `fit.py`, `ball.py`, `shell.py` | Cavity model of the ball (`Cavity.floor_diameter`: the flat floor filled into the bottom shell, `floor_radius`), max-scale fit (Nelder–Mead with restarts on an active set of the tightest hull points, checked against all), `best_floor` (the floor that fits the figure largest: `Session.floor`, auto unless `Params.floor_diameter`), the bottom shell with that floor. |
| `magnets.py` | Height field of the underside (first solid span + `LATER_SPANS` above it; `bridged`/`padded` fill air over a low paw up to its leg), pocket maps, auto/manual placement (`choose_pockets`: thinned search keeps every patch of room), seat modes `steel` (default; `washer` still accepted) / `raised`; a `Ring` with inner radius 0 is a solid disc. Pads and the pocket map use `Session.pocket_spec` (the fill actually used, after `_auto_fill`). |
| `checks.py`, `planar.py` | Printability checks (watertight, thickness, overhangs, islands, bed contact, supports verdict); section regions without rtree. |
| `slicer.py`, `remap.py`, `steel.py` | Bambu CLI slicing + settings adaptation; import-file slot matching; the steel catalogue (`Steel`: thin discs D20 = 0.8" × 0.01" default, D15; washers M5/M6/M8, US; `id` 0 = solid disc). `Params.from_dict` maps the old `washer` key and values. |
| `reshape.py` | "Reshape a part": `find_limb` (paint's part region from the tapped triangle, joint, geodesic weight), `apply_limbs` (scale/bend/swing about the joint, eased over `BLEND` of its length; base widening `thicken`/`reach`/`steep` about the limb's centre line `_centre_line` = centroids of rings of equal surface distance; vertices only), `Params.limbs`, `pipeline.limb_region` / `POST /api/limb`. Applied in `Session._shaped_parts` before the floor and conform. |
| `server.py`, `webapi.py`, `cli.py` | Local HTTP API; the Pyodide-facing API (same functions); CLI. |

| Web (`web/`) | Role |
|---|---|
| `src/main.ts` | UI state (`state.params` mirrors `Params`), cards, analyse/export flow. |
| `src/scene.ts` | three.js viewer, ball/figure/pockets, tap picking (`pickTargets`: hidden BVH copies of the figure meshes, `three-mesh-bvh`). |
| `src/colorize.ts` | Colours card: palette (each swatch shows the slot it prints from), paint modes, brush strokes (scene.ts `setStrokeHandler`), stamp drags (`setStampHandler`: box -> ellipse semi-axes at the hit depth), "Shape map" view (scene.ts `shapeMaterial`: per-vertex crease/relief shader), Mirror, Pick colour, Grow/Shrink last step, Undo/Redo, keyboard shortcuts, GLB "Filaments" slider; `prepare` builds tap structures (and the mirror plane) when painting starts. |
| `src/paintdock.ts` | While painting, the Colours card's painting controls move (same elements) onto the 3D view; foldable; `scene.setBottomInset` frames the figure above it; `scene.focusFigure` zooms to the figure while painting, `restoreView` after. |
| `src/printpose.ts`, `src/latest.ts` | "Lies on the bed" (Print card): presets, rx/ry/rz sliders (quick estimates while moving, exact on release; one request in flight, newest waiting), Fastest… (stepped search, Cancel, shortlist with Use this), Lay a face down (tap -> engine `pose_for_face`: the flat area round the tap, iterated on its mean normal), Ways to cut the time (`pose_savings`, folded under the best saving; Use this: spools -> `filament_map` + `nozzles`, layer height, merge -> colorize `mergeColour`; merge rows show both colours and the area that changes), totals "from your slice" (main.ts `sliceAnchor`, engine `at_slice`, `anchoredSeconds`). Open = scene bed view (`setPrintPose`: figure turned on a grid, overhangs tinted at the project's support angle, bed contact green, front arrow, camera framed). The worker answers `pose` latest-wins (`LatestOnly`). |
| `src/focusstack.ts` | Views that frame the figure (paint dock, bed view) save and restore the camera in any order (`FocusStack`, scene `enterFocus`/`leaveFocus`). |
| `src/reshape.ts` | "Reshape a part" (Figure card): pick a limb on the view (`scene.highlightFaces`), Size / Bend / Swing / Joint / Base width / Reach / Taper sliders -> `Params.limbs`. |
| `src/collapse.ts` | Collapsible cards: every panel card's `h2` becomes a toggle; collapsed keys in localStorage `pokefit.collapsed.v1`; `sectionToggle` for folds inside a card ("Prints from", the paint dock). |
| `src/simplify.ts` | Simplify control maths: levels (`LEVELS`, shares), log-scale slider <-> share, typed count -> budget. |
| `src/prefs.ts` | Remembered settings (localStorage `pokefit.prefs.v1`): only changed, whitelisted, type-checked params; defaults before a file is open. |
| `src/slotpicker.ts`, `src/colour.ts` | "Prints from" slot dropdown with swatches, closest first (ΔE = the engine's CIE76); colour helpers. |
| `src/api.ts`, `src/worker.ts`, `src/engine/boot.ts` | Local-server vs. Pyodide worker transport; boot fetches the wheels alongside Pyodide and unpacks them into site-packages (no micropip). |
| `build.ts`, `pack.ts`, `src/version.ts` | Bundles, `pokefit.zip`, build-hash `?v=` stamps on every asset URL. |
| `src/handoff.ts` | Models from other apps (craftmatic): `pokefit:load` postMessage from trusted origins, `?url=`. |
| `src/share.ts` | Share links `?url=<model>#fit=<token>`: settings that differ from the defaults, deflated with a preset dictionary (`sharedParams`, `encodeFit`/`decodeFit`, `applicableParams`; printer settings `NOT_SHARED`). |
| `src/projects.ts` | Saved projects ("Recent"): IndexedDB `pokefit` (stores `projects`, `files` by SHA-256), `Projects` over a `ProjectBackend` (`MemoryBackend` in tests): `opened` (new, or continue a reopened one), `save` (only changes; main.ts every 3 s + pagehide), `get`, `remove` (file dropped when unused), 24 kept. Reopened through `load(..., {shared, file, project})` like a share link. |
| `src/printer.ts` | Printer card: "Watch the printer" = camera + status every 15 s while visible; Pause/Resume and Stop (two-step, on-page confirm) while a print runs (`controlsFor`) -> `api.printerControl` -> daemon `POST /control/<verb>` or server `/api/printer/control` -> `printer.control_print`. |
| `src/colorsplit.ts` | Colours card "Print as pieces by colour": a piece selector per colour, prefilled from `api.splitGroups` (suggestion + estimated changes); Split -> `api.splitByColour` -> the new file opened through `load()` (its made_with params apply). |
| `src/history.ts` | Printer card "Print history · print again" (local only): history rows, the reprint form (copies and colours per object, by object or by layer), Slice, then the Send to printer panel in the row (`showPrintPlan` with `reprint: true`: no re-slice hooks). |
| `src/printconfirm.ts` | Send to printer: filament -> spool rows (slot pickers of the live spools), beambam's verdict, spools re-read while open and re-planned on change, the track-switch inlet question (`ConfirmSource.inlets` -> `pipeline.inlet_advice`: ways with print times, Start waits for a choice), "Start print". Local server or daemon (`ConfirmSource`). |
| `src/beambam.ts` | The site's link to a beambam daemon on the user's device: `/state`, `/slice`, `/print/plan`, `/print`; opt-in, remembered. |
| `public/` | Static files: CNAME, og.gif, icons, `llms.txt` (keep it in sync with features). |

## Gotchas that cost real time (keep them in mind)

- **Bambu `paint_color` split trees**: hex nibbles read from the END; children are serialised
  last-first; a 3-side split's children are (v0,m01,m20),(m01,v1,m12),(m12,v2,m20),centre, each with a
  different corner order — corner rotations/mirrors are remapped geometrically (`paint.remap_tree`), never
  by a fixed rule. Verified against BambuStudio `src/libslic3r/TriangleSelector.cpp`.
- **Bambu CLI nozzle map** (X2D/H2D): the CLI takes `filament_map_mode` / `filament_maps` from the PLATE's
  metadata in `Metadata/model_settings.config`, not from `project_settings.config` (a "Manual" map there
  is silently replaced by its auto choice).
- **Bambu CLI print file**: `--export-3mf NAME` writes the sliced `.gcode.3mf` (G-code, md5, plate
  thumbnails rendered by the CLI) and takes NAME relative to `--outputdir` (an absolute path writes nothing).
- **Bambu CLI**: a 3MF must carry `<metadata name="Application">BambuStudio-…` or embedded settings are
  ignored; it writes `result.json` into its cwd; it sometimes hangs after writing it (handled: poll + kill).
- **Bambu `filament_self_index`** (per-filament × nozzle-variant arrays, X2D/H2D): entry j names the filament
  (1-based) that value j belongs to, and the slicer looks up temperatures/flow/retraction through it. When filaments
  are re-ordered or copied from other slots it must be renumbered, not copied: a stale index printed PLA at a PETG's
  255 °C (a failed Cyndaquil). Check a print file's `M104 S… ; set nozzle temperature` per `T` before sending.
- **Bambu "by object"** drops the prime tower even with `enable_prime_tower` 1 (nozzle swaps restart on the part). A
  multi-filament figure needs the tower: on the X2D a nozzle switch between filaments on the same track-switch inlet
  is a full unload + reload (~55 s), then only a 2 mm prime before the part; a 22 mm Cyndaquil turned to spaghetti
  twice. A figure print is written by layer with the tower (`pipeline.with_tower`), except a plate of pieces by
  object, which primes each change on a pillar of its own piece (`seqprint.py`); `slicer.unprimed_changes` counts
  tool changes that go straight onto the part (a slice warning; 0 on every print that worked). A firmware flush is
  `M620.10 A<n> … L<mm>` before the `T`: L0 (a nozzle switch to a filament already in it) flushes nothing.
- **Bambu purges by the colours the project lists, not what is loaded** (`flush_volumes_matrix`, filled by the GUI
  from `filament_colour`; the CLI never recomputes it). A Cyndaquil sliced with its paint colours (body #887929) and
  printed with white and red spools flushed red to white 215 mm³ where Bambu gives 612: pink bands on the white
  (2026-12-19). Slices now carry `flush.matrix` of the colours that print (`Session.print_settings`: the spools').
- **A painted part prints its INSIDE in its own filament** (past `mmu_segmented_region_max_width`), even when
  paint hides it everywhere: a Cyndaquil body printed apart inherited the file's object filament 1 (the flame's)
  and loaded it on every wide base layer. `_print_parts` -> `hidden_core`: with no `core_filament`, a filament the
  parts inherit that shows on under 1 % of their surface is replaced inside by the largest surface colour.
- **Bambu prints one filament from both nozzles** ("Auto For Flush", X2D): a sliced file's `Metadata/slice_info.config`
  gives a filament `group_id="0,1"` when it prints from both nozzles in one print (every calibration slice of the
  Cyndaquil and the Charmander had 1-4 such filaments). `toolchange.plan` gives each filament ONE nozzle, so its
  changes/switches split differs from Bambu's even where the total tool-change count agrees (Charmander upright: 165
  `T` in the G-code vs the model's 169, but the time 18 % high); the fitted CHANGE_S absorbs most of it. Count a
  print file's filament `T` commands below 255 (T15-T18 are filaments in a 19-filament project; 65279/65535 are not).
- **X2D track switch has two inlets** (AMS unit `info` bits 24-27: A/C inlet 0, B/D inlet 1 on the user's printer;
  `AmsSlot.inlet`). Only one filament per inlet stays loaded: two colours on one inlet unload and reload at every
  nozzle switch even with one colour per nozzle (the flame, NOTES 31). `toolchange.simulate(inlet_of=)` counts
  those reloads (`RELOAD_S`); `pipeline.inlet_advice` gives the ways round them (keep / other loaded spools / other
  nozzles / move a spool by hand) with a time each, and the send panel ASKS (Start print waits): the user said
  never pick spools for them silently. Read `device.fila_switch.in` to see what sits in each inlet (slot number =
  unit x 256 + tray, -1 empty).
- **The bundled reference is a ball-shell process** (0.16 mm, 0.2 mm outer wall first): figures use the bundled
  "0.20mm Standard @BBL X2D" (`pipeline.figure_process`, `profiles/x2d_figure_process.json` from
  `scripts/figure_process.py`) unless `Params.process` is "project" or an imported preset.
- **Cloudflare** in front of GitHub Pages keeps .js/.wasm/.zip for 4 h while HTML is 600 s: every asset
  URL is stamped `?v=<build hash>` (build.ts). Keep new assets stamped (`versioned()` in `src/version.ts`).
- **Pyodide**: `np.intp` is int32 (cast repeat counts); no rtree/embree/manifold3d/pymeshlab; trimesh and
  networkx are vendored wheels installed with `deps=False`. Pillow and scipy are available.
- **Windows dev box quirks**: Python `ThreadingHTTPServer` can double-bind a port on Windows (server sets
  `allow_reuse_address` off there); `Path.read_text()` defaults to cp1252 — pass `encoding="utf-8"`;
  heredocs with apostrophes/backslashes break in the Bash tool — write scripts to files. The repo is LF
  (`.gitattributes`).
- **Dark Reader** in the user's Chrome re-tints pages; `index.html` has `<meta name="darkreader-lock">`.
- Check a paint job with `scripts/render_export.py` (exact z-buffer of the exported 3MF). A splat render (a few points
  per triangle) shows the far side through as speckles that are not in the file; one was sent to the user as a result.
- Relief for the shape map: Taubin (lambda|mu) smoothing deliberately keeps any bump wider than a few edges, so
  height over a Taubin-smoothed copy read features inverted; plain averaging plus subtracting the smoothed relief
  (the shrink offset) works (`Topology.shape_map`).
- manifold3d's output is sound by index but can hold distinct vertices at one position (surfaces a boolean leaves
  touching, e.g. two boxes meeting along an edge): welding it (trimesh `process=True`, as `from_manifold` did) made
  edges on four faces that Bambu Studio flagged as non-manifold. `from_manifold` keeps the topology; `repair` nudges
  such vertices apart. Test exports with `tests/conftest.edge_stats` (index AND welded).
- A soft edge's side test uses both triangles' normals on the outline; whether to turn the outside one round must come
  from the shared edge's winding, not from the normals being over 90 degrees apart (that misfired on every groove rim
  and painted the surface beyond it: `Topology.outline`).
- Soft paint edges read the field at split-lattice points (`colorize._lattice`), not linearly from the corners:
  an ellipse interpolated across a big low-poly triangle came out as a spike.
- Single-feature thickening must be bounded volumetrically (`joints.feature_along`): a surface "thinner than T" region
  ran from a tail lying on the bed to the legs (spikes became balls), and a plane through the section failed on a tail
  that curls back. The shell union on detailed thin sheets (a leaf ear) swelled rims and filled relief, so single
  features are stretched instead (`strengthen._stretch`). Its local thickness is a ratio of two smoothed sums: where
  the denominator is near zero it went negative and moved vertices by 1e9 (`STRETCH_KNOWN` guards it).
- A concave face pushed out along its normals shrinks (Leafeon's painted ear panels lost 11 % of their area): a bent
  sheet is thickened on its convex side (`strengthen._even_sheet`). Which side is convex must be judged for the sheet,
  not per face: smoothing reads both faces of a lens-shaped leaf tail as convex (each was pushed out double); the
  bend is the mean of a vertex's and the far face's.
- `_Graph.smooth` on a feature's sub-graph solves only over the vertices with edges: CG over all 300k vertices of a
  figure (most of them isolated) made the stretch twice as slow for identical moves.
- Smoothing that becomes a shape uses `_Graph.cot_lap` (cotangent Laplacian, area mass) in several heat steps:
  `plain_lap`'s 1/length² weights left a smoothed move uneven across single edges on a simplified sculpt (edges 0.02
  and 0.3 mm in one triangle: lumps), and one implicit step's kernel has a cusp. The measuring steps keep `plain_lap`
  (the stretch's strength was tuned on it). Overlapping features' moves are blended by length⁴, never "the longer
  one": the switch between two equal-length moves drew crack lines (Leafeon's forehead, ear vs forehead leaf). To find
  such lines, render the export's raw triangles (`scripts`-style z-buffer, no split paint) beside the moved part.
- A neck holding a thick piece (Charmander's flame on its tail) was invisible: the piece fits a PROBE ball, so it was
  "body" and the neck a short piece between two bodies (~1 mm lever, grade A; it snapped in print). `joints.thin_parts`
  keeps only the biggest thick piece of each solid as body; such features are also searched at NECK_PROBE (a 3 mm neck
  at 31 mm tall), and `strengthen._widen_neck` widens them (rings from voxel cuts across a centre line): `_stretch`'s
  chord average over a target of surface read a one-target-long neck as thick as the flame (+0.02 mm). The NECK_PROBE
  pass skips features mostly thin skin (NECK_THIN: at 4 mm Leafeon's surface joined into one 198k-voxel feature round
  its tail, 10 s to measure) or already measured at PROBE (NECK_SEEN), and stops at the thick piece. Setting PROBE
  itself to 4 failed the tuned ear/fin stretch tests.
- A geodesic slab's voxel count / thickness (coarea) misread some sections of a straight rod by 30 % (how many voxel
  layers a 26-neighbour Dijkstra slab holds varies): count the slab's cells projected onto the section plane.
- Bambu does honour per-part modifier settings written in model_settings.config (a 10 % infill box took 0.4 g off a
  Leafeon), but X2D 0.20 mm Standard already prints 100 % infill: reinforcement then adds nothing (`joints.stronger`).
- `FigureObject.old_pockets` is filled when its parts are first read (`strip_pockets`): asked before that it is empty
  (`Session.old_pockets` reads the parts first). Thicken thin parts runs inside the preview call, before the analysis:
  the UI shows its busy pill as soon as the shape changes (`runAnalyse`).
- Flexi distances: a KD-tree over surface samples with many exact duplicates (shared triangle edges) built for minutes (dedupe on one int64 cell key: `np.unique(axis=0)` sorts rows lexically and cost 25 s); measure coarse to fine and only where it can matter (`flexi._gap`, `_joint_boxes`); build a distance field with scipy's EDT on voxels, not a KD query per grid node (minutes for 3M nodes against 1M samples). The marching-tets cutter copies its 0.04 mm grid into the cut link (1.8k -> 160k triangles): it is simplified first, and the simplify can pinch edges onto four faces (`repaired` fixes them). Opening a shrunk flexi's joints by cutting whichever link came first took a whole joint's clearance off one thin crossbar (0.51 -> 0.21 mm; the user's Mew tail broke): the split must be per point and count whether the far face has room (a bar inside the other link's hook has none); a single offset per joint cut a 0.6 mm bar beside a thick hook to 0.3. A per-point dividing line is not 1-Lipschitz, so it cannot hold the gap by itself: the link cut second keeps `gap` from the first as cut. Measure link strength by the medial ridge of a voxelised link (2 x EDT at local maxima: runs of thin ridge = thin bars); per-contact ray thickness was too noisy to judge.
- Real figures are messy (non-manifold, floating parts). Checks report, they don't block; `planar._xor`
  repairs section loops GEOS rejects.

## Photos to 3D (local only, needs an NVIDIA GPU with 16 GB)

`pokefit/imageto3d.py` drives a **ComfyUI** server running **Pixal3D multi-view** (Tencent ARC, MIT, Sep 2026;
ComfyUI's native nodes in `comfy_extras/nodes_trellis2.py`, pure PyTorch, so no custom CUDA builds on Windows /
Blackwell). Chosen 2026-10-19 over Hunyuan3D-2mv (non-commercial in EU/UK/KR, custom rasteriser builds) and
TRELLIS.2 (24 GB, Linux). A web page cannot run it (~9 GB of weights, sparse 3D convolutions).

Setup (verified on the original machine: RTX 5080 Laptop 16 GB, driver CUDA 13.3, Python 3.11):
```bash
git clone --depth 1 --branch v0.42.1 https://github.com/Comfy-Org/ComfyUI.git ../comfyui-3d
cd ../comfyui-3d && py -3.11 -m venv .venv
.venv/Scripts/python -m pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu130
.venv/Scripts/python -m pip install -r requirements.txt
# weights (8.8 GB + 0.44 GB), from https://huggingface.co/Comfy-Org/Pixal3D and .../Comfy-Org/BiRefNet:
#   models/diffusion_models/pixal3d_multiview_int8_convrot.safetensors
#   models/clip_vision/dino_v3_L_naf_fp32.safetensors
#   models/vae/trellis_2_shape_vae_bf16.safetensors, models/vae/trellis_2_texture_vae_bf16.safetensors
#   models/background_removal/birefnet.safetensors
.venv/Scripts/python main.py --listen 127.0.0.1 --port 8188 --disable-auto-launch
```
For ordinary photos (`--clean`), add the Qwen-Image-Edit-2511 files listed at the top of `pokefit/photoclean.py`
(~30 GB: int8 model, Qwen2.5-VL fp8 text encoder, VAE, Lightning and Multiple-Angles LoRAs).
Then `python -m pokefit photos --front f.png --left l.png --back b.png --out fig.glb` (or the UI button, which
appears when the local server reaches ComfyUI at `POKEFIT_COMFY`, default http://127.0.0.1:8188).
- Views: the figure's own left (camera at +X when it faces -Y = it faces the image's left). Photos are framed
  by pokefit, not ComfyUI: one scale for all views (same height), largest extent at 1024/1.1 px, centred, on
  black (`frame_views`). Without a right photo the left one mirrored is the right view (default since
  2026-10-19: 3 views gave the Squirtle a boxy, flat-topped head, 4 a round one, same GPU time;
  `--no-mirror-right` / untick in the dialog for lopsided figures).
- Colours: by default the photos' own colours are projected back onto the mesh (`photo_colours`: the mesh
  sits in the rig frame, silhouette IoU 0.94–0.98; z-buffered, masks eroded 4 px, cos² weights); vertices no
  view sees keep the model colour, gain-corrected. Fixes the model's dark albedo and blurred eyes. Gloss: per view a
  sample much lighter AND paler than the model's (lighting-free) colour mapped into that photo is a reflection and
  takes that prediction (`gloss_free`, `GLOSS_*`); dark model colours (pupils) never count as gloss.
  `--model-colours` keeps the model's own (also saved as `<name>_model_colours.glb`).
- One photo from any angle: `--photo P` (or the dialog's "Or one photo, any angle"): BiRefNet crop, MoGe-2
  FOV, single-view Pixal3D (`pixal3d_int8_convrot` + `models/geometry_estimation/moge_2_vitl_normal_fp16`).
  The mesh comes posed as the photo shows it; `facing_front` then turns it to face front (mirror-symmetry
  plane = left-right axis; head forward / tail behind = front; unsure -> only off its side). Its camera is the rig's
  front view with MoGe's FOV and no padding (`Camera(fov, pad=1)`), so the photographed side gets the
  photo's colours too (the graph returns the crop, its mask and the FOV via `PreviewAny`).
- Settings: `GenOptions` (seed, faces, detail 1024-1536, remesh grid, smoothing 0-20, steps x, texture, model
  pixal3d/trellis2 for one photo, guidance 7.5 / tex_guidance 1 / shift 5 (upstream's), sampler, min_piece =
  RemeshMesh drop_small_components); CLI `photos --detail/--remesh/--smooth/--steps/--seed/--faces/--texture/--model/
  --guidance/--tex-guidance/--shift/--sampler/--min-piece`, dialog "Generation options" (+ "paint the photos' own
  colours" = `photo_colour` in `POST /api/photos`, CLI `--model-colours`). Detail stops at 1536 and the structure grid stays 32: ComfyUI lacks upstream's
  49,152-token cap on the upsample stage, and "64" is the non-cascade pipeline. Shape stage 12 steps (upstream;
  the template has 20). `Comfy.free()` after every job (multi-view keeps ~3 GiB RAM per view, ComfyUI #16620).
  Structure 64 needs most of the 16 GB free (its texture stage stalled with another app holding 12 GB).
- RemeshMesh must use `sign_mode: "solid"`: the template's `udf` gives a double-walled skin (92 % of the surface
  "under 0.4 mm thick", not manifold). Colour comes back as `COLOR_0` (linear) under a white PBR material.
- Measured: ~3.4 min for 3 views (int8 weights, 200k faces) while another app held 12 GB of the VRAM
  (ComfyUI streams weights). Squirtle photos -> watertight solid, 8 colours, slices in Bambu.

## Ecosystem: beambam and craftmatic

Plan and boundaries: `docs/integration.md`. beambam (printer control; AGPL-3.0-or-later like
pokefit) is used as a subprocess (`POKEFIT_BEAMBAM`, default `beambam` on PATH; a venv is at `C:/git/beambam/.venv`
on the original machine), or as a running daemon over HTTP: from the local server with `POKEFIT_BEAMBAM_URL`, and
from the site's page itself once the user connects (`web/src/beambam.ts`; needs beambam ≥ 1.6.2 started with
`--cors-origin https://pokefit.party`). craftmatic (TS) hands models over as files (`web/src/handoff.ts`; its side is
`web/src/viewer/pokefit-handoff.ts`, "Fit in a Pokéball").

## Testing the UI with a browser agent

Serve locally (`python -m pokefit serve`), open the URL it prints (http://127.0.0.1:8765/, or 8767 when a beambam daemon holds 8765), upload with the browser tool's
file-upload on the `Open figure` input (don't click it — it opens a native dialog). The "Cut" view hides
the ball shell for checking colours. Phone layout: emulate ~390 × 844 (a same-origin iframe works when
the window can't be resized). Avoid browser alert dialogs. Check the console for errors after each flow.
Files over the upload tool's 10 MB: fetch them from a server you run and set `fileInput.files` with a DataTransfer.
The browser engine (Pyodide, like the live site): serve a copy of `web/dist` with any static server (the page uses
the worker when `/api/config` is missing). Brush strokes: dispatch `pointerdown`/`pointermove`/`pointerup`
PointerEvents on the canvas from JS (the tool's drags do not stroke; a stroke that misses the figure reaches
OrbitControls, whose `setPointerCapture` then throws for the fake pointer id). Time engine calls by wrapping
`Worker.prototype.postMessage` and matching reply ids. Long scripts: start them without awaiting and read results
from `window` later (the JS tool times out at 45 s).

Chrome splits Local Network Access: `local-network` can be granted while `loopback-network` (127.0.0.1) is still
"prompt", and the site's fetch to the daemon then hangs ("not reachable … (no answer)"): the user clicks Allow
(check with `navigator.permissions.query({name: "loopback-network"})`).
The site's print flow against a beambam daemon (no browser tool needed): serve `web/dist` on 127.0.0.1:8770, start
`beambam daemon --http 127.0.0.1:8765 --cors-origin http://127.0.0.1:8770`, open the page in Chrome on the phone and
drive it over DevTools (`adb forward tcp:9222 localabstract:chrome_devtools_remote`, then `Runtime.evaluate` on the
page's websocket). Android freezes a backgrounded browser's renderer: `cmd activity unfreeze --sticky <pid>`. Never
press Start print without the user's OK. Before Start print, check the plate is clear: one JPEG from the daemon's
`GET /camera.mjpeg` (read until the first `FFD8`..`FFD9`), and the print file itself (per-filament type and
`M104` temperatures, `slicer.unprimed_changes` = 0): the send panel's spool rows show what the slice assumed.
From a shell, `scripts/send_print.py FILE --slots a,b` runs all of these checks (printer idle, file, camera frame,
beambam's plan) and sends only with `--send` (needs `POKEFIT_BEAMBAM_URL`; module doc). AMS slot = unit x 4 + tray
(A1 = 0, B4 = 7, D2 = 13). Slots the user names are binding, even when another slot reports the same colour.

## Where things stand

See `NOTES.md` → "To do" for prioritised open work and "Open" for known limits and measurements.
