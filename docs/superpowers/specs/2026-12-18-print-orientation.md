# Print orientation: fastest pose, free rotation, live time, savings

Spec, 2026-12-18. Scope: how a print lies on the bed (not how the figure stands in the ball). Request (user):
"add the orient-for-fastest-print capability to the web app ... robust ... user-controlled arbitrary rotations in
any axis with live update of print time estimates and calculation for what a filament swap/substitution would save
(in print time)."

## 0. Findings this spec is built on

Measured 2026-12-18 on `printed/cyndaquil/Cyndaquil.3mf` (joined "4+2", 21.6 mm, 5 colours, 479,846 painted
sub-triangles, default `Params`, native Python, read-only script; the user's session had other spools/paint state,
so its counts differ a little):

| turn | changes | switches | layers | over support angle mm2 | model's minutes | `choose` |
|---|---|---|---|---|---|---|
| (0, 0) upright | 185 | 97 | 108 | 117 | 366 | reference |
| (60, 0) | 79 | 108 | 147 | 125 | 190 | **picked by auto** |
| (90, 0) belly down | 112 | 144 | 166 | 167 | 261 | rejected: support 167 > limit 128 |
| (-90, 0) on its back | 112 | 144 | 166 | 163 | 261 | rejected: support |
| (0, 90) / (0, -90) sides | 170 / 167 | 86 / 85 | 98 | 288 / 289 | 335 / 330 | rejected: support |

1. **Why belly-down was not offered.** It is on the grid; the hard support filter
   (`SUPPORT_SLACK`: <= 1.05 x upright + 5 mm2) throws it out, and both sides, before cost is looked at. 21 of the 25 cheapest
   coarse turns are rejected that way on this figure. In this reproduction auto does turn the figure, to
   (60, 0); it was never sliced, so whether (60, 0) beats belly-down in Bambu is NOT known (step 1 measures it).
2. **The cost is not a print time.** `_Score.seconds` = changes x 104.6 + switches x 18 + layers x 8: no reloads
   (`choose` never passes `inlet_of`, although the user's 117 reloads were +1 h 12 on belly-down), no model time,
   and 8 s a layer is too low. Fit to the five Bambu slices (upright 6h34, belly 4h23, side 5h58, side at 0.24 mm
   4h58, at 0.28 mm 4h15), with the slicer's time as `changes x C + switches x 18 + layers x L`:
   C = 101.5 s, L = 24.4 s reproduces all five within 1.5 % (353 vs 358, 295 vs 298, 252 vs 255 min; the first two
   are the fit). So `CHANGE_S` 104.6 stands and **`LAYER_SECONDS` 8 should be about 24** on this figure. Caveats:
   one figure; change counts for upright/belly are the session's (189/101, 90/144), the side's are this
   reproduction's (170/86; the G-code had 247 tool changes); L folds model, tower and support time per layer
   together, so it must scale with the figure (section 2).
3. **Side slices scale with the layer count** (358/98 = 298/82 = 255/70 = 3.65 min a layer): every layer holds
   every colour, so layer height is as strong a lever as the pose and belongs in the savings list.
4. **Speed.** One turn costs 134 ms native (layer use 64 ms, `tc.plan` 9 ms, the rest support/gap/piece tests); the
   49 + 8 turn search 6.6 s native inside `analyse`, several times that in Pyodide. Too slow for live dragging and
   for a denser search; section 2 fixes both.
5. Slicer times leave inlet reloads out (firmware does them); pokefit adds them (`RELOAD_S` 37 s, still open in
   NOTES 31: prints 4/5 suggest 40-50 s per two-colour layer).

## 1. Rotation model

- `Params.print_turn: list[float] | None` becomes **`[rx, ry, rz]` degrees**; `None` = automatic. A stored
  `[rx, ry]` (old prefs, old exports, old clients) is read as `[rx, ry, 0]`. Validation: 2 or 3 finite numbers,
  each wrapped into (-180, 180] (no longer rejected past 180), rounded to 0.1.
- Matrix: `R = Rz(rz) @ Ry(ry) @ Rx(rx)` (about the figure's X, then the bed's Y, then the bed's vertical);
  identical to today's `ry @ rx` when rz = 0. `printpose.rotation(turn)` takes 2 or 3 values.
- **rz is carried and written** (build item transform) but never changes layers, changes, supports or height:
  the estimate ignores it and its cache key drops it. It matters for the plate footprint (`_plate_fit`, pipeline
  ~3318), plates of copies, and where the prime tower ends up. The search returns rz = 0.
- The up direction (figure frame) is `rotation(turn)[2] = (-sin ry, cos ry sin rx, cos ry cos rx)`. New
  `printpose.turn_for_up(up, rz=0.0) -> (rx, ry, rz)`: `ry = -asin(up.x)`, `rx = atan2(up.y, up.z)` (at
  |up.x| > 0.9999: rx = 0). Used by the search and "lay this face down".
- Gimbal: at ry = +-90 every rx gives the same pose. Not hidden; the readout shows the pose name, and tests cover it.
- UI snapping: sliders step 5 degrees, snap to multiples of 45 within 3 degrees; number fields take 0.1.
- 3MF: `POKEFIT_META["print_turn"]` holds the 3 values. Reading stays "any truthy value: flatten the build item"
  (`model3mf.py` ~355), so old and new builds open each other's exports upright. A reopened export does not take
  the stored turn back as `Params.print_turn` (as today).
- `PrintPose.turn` / `types.ts` `PrintPose.turn` become 3-tuples; `poseText` names rz only when non-zero
  ("..., spun 45 degrees").

## 2. Cost model and the "fastest" search

### 2.1 Time of a pose (`printpose.PoseEstimate`)

```python
@dataclass
class PoseEstimate:
    turn: tuple[float, float, float]
    seconds: float            # total, the sum of the parts below
    model_s: float            # layers and model (MODEL_LAYER_S per layer, scaled: below)
    change_s: float           # changes x CHANGE_S (load, unload, flush, tower share)
    switch_s: float           # switches x SWITCH_S
    reload_s: float           # reloads x RELOAD_S for the spools as loaded (0 without a track switch / spools)
    support_s: float          # support volume x SUPPORT_S_PER_MM3 (0 when Params.supports == "off")
    changes: int; switches: int; reloads: int; layers: int
    purge_g: float
    height_mm: float
    support_mm2: float        # surface over the support angle, off the bed (as today)
    support_mm3: float        # that surface x its height over the bed (upper bound: columns to the bed)
    bed_mm2: float            # area within ON_BED of the bed (stability)
    floating: int; gaps: bool
    nozzle_of: list[int]
    exact: bool               # False: scored on the coarse soup (2.3)
    warnings: list[str]       # "leaves empty layers", "a piece hangs off the bed", "stands on 3 mm2", ...
```

Constants (in `printpose.py`, fitted by `scripts/pose_calibrate.py`, section 7):
- `MODEL_LAYER_S = 24.0` per layer for the reference figure; scaled by `(plan area / REF_AREA) ** 0.5` clamped to
  0.5..3, where plan area = mean cross-section = volume / height (the Cyndaquil's defines `REF_AREA`). Step 1
  replaces this guess with a fit over three figures; until then the UI calls totals "about".
- `SUPPORT_S_PER_MM3`: fitted in step 1 from supports-on vs supports-off slices of the same pose (0.0 until then:
  supports then only filter and warn).
- `CHANGE_S`, `SWITCH_S`, `RELOAD_S` stay in `toolchange.py`. `LAYER_SECONDS` is deleted.
- Reloads: `PoseEstimate` simulates with `inlet_of` from `Session.spool_plan(params, printed)` (as
  `_inlet_summary` does) and the nozzle split from `tc.plan(use, flush, allowed, inlet_of)`.

Anchoring to a slice: when the UI holds a slice of this session (`sliced = {turn, seconds, layer_height}`), a pose's
shown total is `sliced.seconds + est(pose).seconds - est(sliced.turn).seconds` (+ reloads, which the slice omits),
labelled "from your slice"; otherwise "estimated".

### 2.2 Constraints: supports stop being a silent veto

Every candidate is scored; none is dropped for support alone. Hard rejections (never offered by the search; a
hand-set turn still exports, with the warning): `gaps` (Bambu refuses the file), `floating > upright.floating`,
`bed_mm2 < MIN_BED_MM2` (4.0) unless supports are on.
Candidates are tagged `more_support = support_mm2 > upright x 1.05 + 5` (today's rule).
- **Automatic (`print_turn` null)** keeps today's promise: best of the candidates without `more_support`, taken
  only if it saves `MIN_GAIN` (0.1) of upright's total. With `Params.supports == "off"` the same.
- **"Fastest" (the button)** shows up to `SHORTLIST = 5` distinct poses (>= 25 degrees apart), fastest first,
  each with total, saving vs now, height, and "needs more support (167 vs 117 mm2)" where tagged. The user picks;
  nothing is applied unasked. This is how belly-down gets offered.

### 2.3 Search

`printpose.PoseModel` (built once per `_paint_digest` + filament count, kept on `Session._pose_models`, max 2):
- indexed soup: unique vertices float32 `V`, `F` int32, `state`, `area`, `normal` (projection = one matmul over
  V, then a gather: no 1.44 M-point matmul per turn);
- `coarse`: every k-th triangle per filament, at least `COARSE_MIN = 3000` per filament, `COARSE_MAX = 60000`
  in all (coverage per layer is a union of z-intervals of 0.1 mm triangles, so thinning barely moves it);
- per piece (`_pieces`) its convex hull vertices (`scipy.spatial.ConvexHull`; fallback: all points when
  degenerate) for the bottom / floating / bed tests.

`printpose.search(model, cfg) -> Iterator[SearchProgress]` (a generator, so callers can stop between steps):
1. `N_COARSE = 162` up directions: icosphere, 2 subdivisions, whole sphere, plus the 6 axis directions and the
   current pose; scored on `coarse` with `tc.plan` (exhaustive split is 2^(n-1) simulations: for n > 7 filaments
   the coarse pass uses the greedy branch, `EXHAUSTIVE` passed as a parameter).
2. The best `N_REFINE = 8` distinct directions: 6 neighbours at 10 degrees, then at 5, still coarse.
3. The best 5 distinct: re-scored exactly (full soup, exhaustive plan). Ties (< 60 s) go to less support, then
   to the turn nearest upright.
Yields after each ~150 ms of work: `{done, total, best: PoseEstimate}`; the last yield carries `shortlist`.
Budget: <= 3 s native and <= 10 s in Pyodide on the 480k Cyndaquil (target per coarse score <= 15 ms native);
if step 1 measures worse, lower `COARSE_MAX`, not the direction count.

Auto inside `analyse` uses the same search to completion (cached in `Session._poses` by digest, settings and
spool inlets), so the export and the report agree. The inlets of the loaded spools join the cache key.

## 3. Live estimates

Engine (pipeline.py), all reading the cached analysis (`analyse` is a cache hit; they never re-fit):
```python
def pose_estimate(session, params, turn: list[float] | None, quick: bool = False) -> dict
    # PoseEstimate.to_dict() for `turn` (None: params.print_turn or the automatic pose) + "upright": the same for
    # [0,0,0] + "auto": bool. quick=True: coarse soup, greedy plan (while dragging).
def pose_search_start(session, params) -> dict     # {"search": id, "total": n}
def pose_search_step(session, search_id: str, budget_ms: int = 200) -> dict
    # {"done", "total", "finished": bool, "best": {...}, "shortlist": [...] when finished}; unknown id -> finished
def pose_savings(session, params, turn, slots: list[int] | None, nozzles: list[int] | None) -> dict   # section 4
```
Printed apart (`print_piece`) they act on that piece (`apart_piece`), as `toolchange_info` does.
Transport: `webapi.pose/pose_search_start/pose_search_step/pose_savings` (JSON strings), worker `fn` `pose`,
`poseSearchStart`, `poseSearchStep`, `poseSavings`; server `POST /api/pose`, `/api/pose/search`,
`/api/pose/search/step`, `/api/pose/savings`; `api.ts` `poseEstimate`, `poseSearch(onProgress, signal)`,
`poseSavings`. Report: `toolchange.pose` gains the `PoseEstimate` fields (old ones kept for one release so a
cached page works: the `?v=` stamps make this short).

Staleness and cancellation (Pyodide calls are synchronous and cannot be interrupted; the site has no
cross-origin isolation for an interrupt buffer):
- UI: slider `input` -> `quick` estimate, debounced 80 ms; `change` (release) -> exact estimate, then savings.
- `api.ts` numbers pose calls and ignores any answer that is not the newest of its kind.
- `worker.ts`: `pose` calls are latest-wins: a new one replaces a queued one, which is answered
  `{id, ok: true, result: null}`; the queue is drained by a zero-delay timer so messages that arrived during a
  long Python call collapse to one.
- The search runs as repeated `poseSearchStep` calls from the page (each <= ~200 ms), so pose estimates and
  everything else interleave, the bar moves, and Cancel just stops calling. A search dies with its session and
  when the pose model's digest changes (answer `finished` with the best so far and `stale: true`).
- Targets (Pyodide, 480k triangles): quick <= 60 ms, exact <= 250 ms, model build <= 1.5 s (shown as
  "measuring..." once per paint/shape change).

## 4. What a filament swap or substitution would save

`pose_savings` returns `{"now": PoseEstimate, "options": [SavingOption]}`, sorted by saving, only those saving at
least `INLET_SAVE_S` (60 s):
```python
SavingOption = {"kind", "title", "detail", "seconds" (total with it), "saves_s", "apply": {...} | None,
                "needs_slice": bool, "moves": [...]}
```
| kind | what | how computed | apply |
|---|---|---|---|
| `spools` | another loaded spool for a filament: same material, deltaE <= `NEW_SLOT_DELTA_E` (25), other inlet | as `inlet_advice` | `filament_map` |
| `move` | move / swap a spool between AMS units by hand | as `inlet_advice` (`_inlet_moves`) | none (instructions; re-read spools) |
| `nozzles` | other nozzle split for the inlets as loaded | as `inlet_advice` | `nozzles` |
| `merge` | print filament f from filament g's spool (two close colours become one) | `use` with column f OR-ed into g, re-planned; only pairs with deltaE <= `MERGE_DELTA_E` = 25, same material | `colour_map` |
| `layer` | 0.24 / 0.28 mm layers | `layer_use` at that height, re-planned | `layer_height` |
| `pose` | the fastest pose, when a finished search knows one | the shortlist's first | `print_turn` |

- `inlet_advice` is split: `_inlet_options(session, params, use, st, slots, nozzles)` holds today's body from
  `use` on; `inlet_advice` (send panel) and `pose_savings` both call it. Its options keep their fields and gain
  `saves_s`. Without spools read, `spools`/`move`/`nozzles` are absent and `detail` of `now` says "connect the
  printer to see spool options".
- **Never applied silently** (user rule): every option is a row with a time and a "Use this" button; `merge`
  rows show both swatches, deltaE and the painted area that changes colour, and are listed last under
  "Changes how it looks"; none is preselected; automatic pose and spool choice never use `merge`.
- Shown: Print card, under the pose control ("Ways to cut the time", collapsed, summary = the best saving); and
  the send panel's existing inlet box (unchanged shape, now for the chosen pose; `merge`/`layer`/`pose` are not
  repeated there: they need a new slice and belong before it).

## 5. UI

Print card, replacing `#poseSelect` with a "Lies on the bed" block (`web/src/printpose.ts`, new; `printsettings.ts`
keeps `poseText`, drops `parseTurn`):
- Row 1, presets (chips, wrap on phones, >= 44 px tall): Automatic, Upright, Belly down (90,0,0), On its back
  (-90,0,0), Left side (0,90,0), Right side (0,-90,0), **Fastest...**, Lay a face down.
- Row 2, three sliders with number fields: Tip forward/back (rx), Lean left/right (ry), Spin on the bed (rz);
  -180..180; double-tap a label resets that axis; "Reset" = Automatic. Touching a slider leaves Automatic.
- Readout (aria-live polite; wording example, the numbers are not a measurement): "About 4 h 23 min: model 1 h 06, 90 filament changes 2 h 37, 144 nozzle switches
  43 min, 117 reloads 1 h 12 (spools as loaded), supports 8 min. 33 mm tall, 166 layers. Upright: 6 h 34
  (-2 h 11)." Greyed while a newer estimate is pending; "estimated" / "from your slice" tag; warnings below in the
  card's warn style.
- Fastest...: progress bar + Cancel, then the shortlist as rows (name, total, saving, support note, "Use this",
  and hover/tap previews it in the view).
- Lay a face down: next tap on the figure (`scene.setPickHandler`) sets `turn_for_up(-normal)` at the hit face
  (averaged over coplanar neighbours within 5 degrees, done in the engine: `pose_for_face(part, face)`).
- `#tcInfo` keeps one short sentence and points to the block; `poseLine` moves there.

3D view (`scene.ts`), a third view state beside ball / cut, "Bed" (a view chip; entered automatically while the
pose block is being used, left on blur / card collapse, like `paintdock` does with `focusFigure`/`restoreView`):
- `setPrintPose(turn | null)`: the figure group gets the turn's quaternion and is dropped onto a bed plane
  (grid, 1 mm lines, sized to the figure x 3; ball, floor, magnets and markers hidden). Three.js is Y-up; the
  conversion from the engine's Z-up turn lives in one function with a unit test against `rotation()`.
- Faces over the support angle tinted (per-vertex attribute computed in JS from normals: no engine call), bed
  contact tinted green; a faint arrow marks the figure's front.
- Dragging in Bed view orbits the camera as usual (no free-rotate gizmo in this round: sliders, presets and
  face-down cover it; a trackball gizmo fights OrbitControls on touch).
- Leaving Bed view restores the upright figure in the ball exactly (`restoreView`).

Dark, mobile first: one column under 480 px, sliders full width, no hover-only affordance; keyboard: arrows 5
degrees, Shift 1 degree.

## 6. Robustness

- Degenerate input: non-finite / wrong length -> `ValueError` (400 locally, toast on the site); empty soup or one
  filament -> estimate still returned (changes 0), search returns upright only.
- `gaps`, `floating`, `bed_mm2`: 2.2; text of the warnings in the readout and in the export report check
  "Print pose" (new, warn level, never blocks).
- Flexi: automatic stays upright (`upright_only`); the search button is offered with the note "print-in-place
  joints are made for upright printing"; a hand turn is honoured, with that warning.
- Printed apart: estimates, search and savings are per piece; `print_turn` is one value for all pieces today.
  This round keeps that and resets `print_turn` to null when `print_piece` changes (TODO: a turn per piece).
- Export: `_write_print` passes the 3-angle matrix; `PlateObject.item_transform` already recentres and drops it on
  the bed. Check `_plate_fit` uses the turned box with rz. Plate of 10 uses the same turn.
- Reopen: unchanged (upright; turn not restored).
- Prefs: `print_turn` stays out of `REMEMBERED` (it is per figure); a test pins that. Opening a file resets it
  to null (already in `main.ts` defaults).
- Supports setting: with `Params.supports == "off"`, poses tagged `more_support` are excluded from the shortlist
  unless none else saves `MIN_GAIN`, then shown with the warning.
- Errors in pose calls never break the analyse flow: the readout shows the message, the export falls back to
  upright only if `print_pose` raises (logged in the report check).
- Old clients sending `[rx, ry]`: accepted. Old engine with new UI cannot happen (one build hash).

## 7. Tests and verification

Python (`tests/test_printpose.py`, extended; all synthetic, no model files):
- `rotation` with rz; 2-value input == 3-value with rz 0; `turn_for_up(rotation(t)[2])` round-trips the up
  vector for random turns and at the poles; wrap of 190 -> -170.
- Striped column: search returns a side pose; `PoseEstimate` parts sum to `seconds`; rz does not change any field
  but `turn`.
- A box with an overhanging shelf: fastest pose needs more support -> automatic keeps the supported-free pose, the
  shortlist contains the faster one tagged `more_support` (the belly-down case).
- Stacked boxes: `gaps` poses never in the shortlist; a hand turn there returns the warning.
- Reloads: two colours on one inlet, one per nozzle -> `reload_s > 0`, and a pose that separates them in height
  ranks first only when reloads are counted.
- Coarse vs exact: changes within 5 % and the same ranking of the top 3 on the column, the shelf box and a
  subdivided 200k-triangle sphere painted in bands; coarse score timing asserted loosely (< 50 ms native).
- `pose_search_step`: resumable, finishes, unknown id -> finished; a paint change mid-search -> `stale`.
- `pose_savings`: `merge` only for deltaE <= 25 pairs and lowers changes; `layer` rows; inlet rows equal
  `inlet_advice`'s (`tests/test_printer.py` cases reused); nothing has `apply` preselected.
- 3MF: 3-angle turn written, slicer view turned, reopened upright; a file with a 2-value `print_turn` reopens.
- Real-file test (skips without `printed/cyndaquil/Cyndaquil.3mf`): the table in section 0 within 2 changes;
  belly-down is in the shortlist; search <= 3 s.

Web (`bun test`): `printpose.test.ts` (slider <-> turn, snapping, preset values, readout text, Z-up -> Y-up
quaternion against known matrices), `printpose.dom.test.ts` (debounce: 5 inputs -> 1 quick call, release -> exact;
stale answers ignored; Fastest progress, cancel, "Use this"; savings rows never auto-applied), `prefs.test.ts`
(turn not remembered), worker latest-wins as a pure function (`poseQueue`) with its own test.

Engine smoke (`web/scripts/engine-smoke.ts`): on the painted test figure call `pose` (quick and exact),
run a search to the end, `poseSavings`; log their times; fail if exact > 1 s or the search > 20 s under Node.

Against real slices (`scripts/pose_calibrate.py`, new; local only, needs Bambu Studio CLI and the file; never the
printer): for upright, (60,0), belly down, on its back, left side, and the search's top 3, export with
`print_turn`, slice supports off and auto, read time / grams / tool changes (`verify_export.py` helpers), print a
table of slicer vs `PoseEstimate` and least-squares `MODEL_LAYER_S`, `SUPPORT_S_PER_MM3` (and report what
`CHANGE_S` would fit to). Repeat on two more painted figures (dragon, Squirtle GLB) for the area scaling.
Accept: every pose within 12 % of the slicer, and the ranking of the slicer's top 3 preserved. Record the table in
NOTES.md.

Browser (pokefit-verify skill): local server and a static copy of `web/dist` (Pyodide); Cyndaquil; drag each
slider, time the calls (wrap `Worker.prototype.postMessage`), phone width 390 x 844, console clean, export a
turned print and `verify_export.py` it.

## 8. Steps (each ends with its gate)

1. `scripts/pose_calibrate.py` + the slices above; fix the constants, record the table. Gate: accept rule of
   section 7, or the spec's constants are revised before anything else is built.
2. `rotation` with rz, `turn_for_up`, `Params.print_turn` 3 values, `PrintPose` 3-tuple, 3MF meta, `types.ts`.
   Gate: existing tests + new rotation tests, mypy.
3. `PoseModel` (indexed, coarse, hulls), `PoseEstimate`, reloads in the cost, `_Scorer` removed; `choose` on top
   of it with the old grid still (behaviour change limited to the cost). Gate: tests, timings logged.
4. `search` generator, constraints of 2.2, automatic = search; `toolchange.pose` fields. Gate: tests, real-file
   test, analyse time on the Cyndaquil not above today's.
5. `pose_estimate`, `pose_search_*`, `pose_for_face`; webapi, server routes, worker (latest-wins), `api.ts`.
   Gate: engine smoke with timings.
6. `_inlet_options` refactor, `pose_savings` (`merge`, `layer`, `pose`). Gate: `test_printer.py` unchanged
   results, new tests.
7. UI block (`printpose.ts`), readout, Fastest shortlist, savings list. Gate: bun tests, typecheck, build.
8. Bed view in `scene.ts`, face-down pick. Gate: browser check, both engines, phone width, screenshots.
9. `llms.txt`, AGENTS.md map rows, NOTES.md; full gates; real Cyndaquil export sliced via `verify_export.py`.

## 9. Risks and open points

- **The time model rests on one figure.** `MODEL_LAYER_S` 24 and its area scaling are a guess until step 1; the
  slice anchor (2.1) is what makes shown totals trustworthy after a slice.
- (60, 0), today's automatic choice on the Cyndaquil, has never been sliced; the model says 79 changes vs 112
  belly-down. If Bambu disagrees, the change model (its nozzle split vs Bambu's "Auto For Flush") is the suspect.
- Support cost is unknown (`SUPPORT_S_PER_MM3` 0 until fitted) and `support_mm3` over-counts columns that land on
  the figure; supports also scar surfaces, which no time shows: hence the tag and the user's pick.
- Coarse-soup thinning could miss a colour that is a few large triangles: the per-filament minimum guards it;
  the exact re-score of the top 5 bounds the damage.
- Pyodide timings are targets, not measurements; no interruption is possible inside one Python call.
- `RELOAD_S` is still open (NOTES 31), and reloads dominate some poses' ranking.
- One `print_turn` for all pieces printed apart is a known gap (TODO above).
- `merge` touches the user's "never drop painted details" rule: it is offered only, with what changes, last.
