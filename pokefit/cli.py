"""Command line: `python -m pokefit fit|serve|ball`.

  python -m pokefit fit figure.3mf [--ball 0.6 | --diameter 44] [--steel D20] [--scale 85%] [--magnets 2] [--out DIR] [--slice] [--x10]
  python -m pokefit serve [--port 8765] [--open]
  python -m pokefit ball [--ball 0.6] [--steel D20]
  python -m pokefit photos --front F.png [--left L.png] [--back B.png] [--right R.png | --no-mirror-right] --out fig.glb
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .steel import CATALOGUE, DEFAULT_STEEL
from .flexi import CLEARANCE as FLEXI_CLEARANCE, WALL as FLEXI_WALL

ICON = {"pass": "ok  ", "warn": "WARN", "fail": "FAIL", "info": "info"}


def _scale(s: str) -> float | None:
    """'max', '85%', or a factor like 0.85."""
    if s in ("max", ""):
        return None
    return float(s[:-1]) / 100 if s.endswith("%") else float(s)


def _fmt_time(sec: float) -> str:
    h, m = divmod(int(round(sec / 60)), 60)
    return f"{h}h {m:02d}m" if h else f"{m} min"


def _bend(s: str) -> float | None:
    """'auto', 'off' or a strength 0..1."""
    return None if s == "auto" else 0.0 if s == "off" else float(s)


def cmd_photos(a: argparse.Namespace) -> int:
    """Photos -> coloured GLB with Pixal3D in a local ComfyUI (pokefit/imageto3d.py)."""
    from .imageto3d import GenOptions, photo_to_glb, photos_to_glb

    import time
    photos = {v: getattr(a, v) for v in ("front", "left", "back", "right") if getattr(a, v)}
    last_stage, last_t = [""], [0.0]

    def log(text: str) -> None:
        """Each stage once, then its elapsed time every 30 s (the client reports every poll)."""
        stage = text.split(":", 1)[0]
        if stage != last_stage[0] or time.time() - last_t[0] > 30:
            print(text, flush=True)
            last_stage[0], last_t[0] = stage, time.time()

    if sum(map(bool, (a.photo, photos, a.clean))) > 1:
        raise SystemExit("give one of: --photo (one photo, any angle), --front/--left/--back/--right, --clean")
    try:
        opts = GenOptions.from_dict({k: getattr(a, k) for k in ("seed", "faces", "detail", "remesh",
                                                                 "smooth", "steps", "texture", "model",
                                                                 "guidance", "tex_guidance", "shift", "sampler",
                                                                 "min_piece")})
    except ValueError as exc:
        raise SystemExit(f"photos: {exc}") from exc
    if a.clean:
        # Noisy photos -> clean front / left / back views (Qwen-Image-Edit, photoclean.py), then as usual.
        from .photoclean import CleanOptions, clean_photos, report
        try:
            copts = CleanOptions(seed=a.seed or 0, pose=a.pose,
                                 views=("left", "back", "right") if a.no_mirror_right else ("left", "back"))
        except ValueError as exc:
            raise SystemExit(f"photos: {exc}") from exc
        photos = clean_photos(a.clean, a.out.with_suffix(""), url=a.comfy, opts=copts, log=log)
        # The model's own colours unless --photo-colours: redrawn views do not register pixel-exactly with the
        # mesh (projected, they doubled the Charmander's eyes and added highlight specks).
        rep = photos_to_glb(photos, a.out, url=a.comfy, opts=opts,
                            mirror_right=not a.no_mirror_right, log=log, photo_colour=a.photo_colours)
        rep["clean"] = report(copts, photos)
    elif a.photo:
        rep = photo_to_glb(a.photo, a.out, url=a.comfy, opts=opts, log=log, photo_colour=not a.model_colours)
    else:
        rep = photos_to_glb(photos, a.out, url=a.comfy, opts=opts,
                            mirror_right=not a.no_mirror_right, log=log, photo_colour=not a.model_colours)
    print(json.dumps(rep, indent=1))
    print(f"next: python -m pokefit fit {a.out} --out <folder>")
    return 0


def cmd_fit(a: argparse.Namespace) -> int:
    from .pipeline import Params, analyse, export, open_session, slice_variants

    params = Params(ball_scale=a.ball, ball_diameter=a.diameter, steel=a.steel, clearance=a.clearance,
                    figure_scale=_scale(a.scale), magnets=0 if a.no_magnets else a.magnets, object_id=a.object,
                    rotate_x=a.rotate_x, rotate_y=a.rotate_y, rotate_z=a.rotate_z, pocket_seat=a.magnet_seat,
                    texture_colours=a.texture_colours, texture_details=a.details, bend=_bend(a.bend), flat_base=a.flat_base,
                    flat_depth=a.press, flat_fill=a.fill, paint_depth=a.paint_depth, core_filament=a.core,
                    flexi_gap=a.flexi_gap, flexi_wall=a.flexi_wall, floor_diameter=None if a.floor in (None, "auto") else float(a.floor))
    s = open_session(a.input)
    rep, _ = analyse(s, params, recommend=a.steels)
    f = rep.fit
    print(f"{rep.object['name']}  ({rep.object['faces']} faces, {len(rep.object['parts'])} parts)")
    print(f"ball {rep.ball['scale']:.0%} (inner Ø {rep.ball['inner_diameter']:.1f} mm): floor z "
          f"{rep.ball['floor_z']:.1f}, steel {rep.ball['steel']['label']}")
    if f["scale"] > 0:
        print(f"scale {f['scale']:.1%} -> {f['height_mm']:.1f} mm tall (max {f['max_scale']:.1%} = "
              f"{f['max_height_mm']:.1f} mm), offset ({f['offset'][0]:.1f}, {f['offset'][1]:.1f}) mm")
    for p in rep.pockets:
        print(f"pocket at ({p['x']:.2f}, {p['y']:.2f}) mm, figure frame, opening {p['z']:.2f} mm above the bed")
    for c in rep.checks:
        print(f"  [{ICON[c['status']]}] {c['title']}: {c['message']}")
    if rep.steels:
        print("steel options (largest figure first):")
        for w in rep.steels:
            print(f"  {w['key']:9s} {w['height_mm']:5.1f} mm  {'on steel' if w['pockets_on_steel'] else 'pockets OFF steel'}"
                  f"  {w['label']}")
    print(f"overall: {rep.status.upper()}  ({rep.timings['total']:.1f} s)")
    if a.out:
        out = export(s, params, a.out)
        print(json.dumps(out, indent=1))
    if a.slice:
        res = slice_variants(s, params, x10=a.x10)
        for k in ("off", "auto", "x10"):
            r = res.get(k)
            if not r:
                continue
            if r["ok"]:
                print(f"slice {k:4s}: {_fmt_time(r['seconds'])}, {r['grams']:.1f} g"
                      + (f", supports {_fmt_time(r['support_seconds'])}" if r["support_seconds"] else ""))
            else:
                print(f"slice {k:4s}: unavailable — {r['error']}")
        if res.get("supports_needed") is not None:
            print(f"supports needed (Bambu auto): {'YES' if res['supports_needed'] else 'no'}")
    return 0 if rep.status != "fail" else 2


def cmd_ball(a: argparse.Namespace) -> int:
    from .ball import Cavity, load_ball
    from .pipeline import CACHE_DIR, DEFAULT_BALL
    from .steel import get_steel

    b = load_ball(DEFAULT_BALL, CACHE_DIR)
    s = a.diameter / (2 * b.r_inner) if a.diameter else a.ball
    c = Cavity(b, s, get_steel(a.steel), a.clearance)
    print(f"inner R {b.r_inner:.3f} (x{s:.3f} = {c.r_inner:.2f}, inner Ø {2 * c.r_inner:.2f}), "
          f"ring span {b.ring_span:.2f}, aperture {b.aperture:.2f}")
    print(f"floor z {c.floor_z:.2f}, top z {c.top_z:.2f}, room {c.top_z - c.floor_z:.2f} mm")
    z, r = c.profile(12)
    for zi, ri in zip(z, r):
        print(f"  z {zi:7.2f}  r {ri:6.2f}")
    return 0


def cmd_serve(a: argparse.Namespace) -> int:
    from .server import serve

    serve(a.host, a.port, open_browser=a.open)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pokefit", description="Fit a figure inside a scaled Pokéball.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--ball", type=float, default=0.6, help="ball print scale (0.6 = the 60%% ball)")
        p.add_argument("--diameter", type=float, help="ball inner diameter in mm (overrides --ball)")
        p.add_argument("--steel", "--washer", dest="steel", default=DEFAULT_STEEL,
                       help=f"steel disc or washer glued in the ball: {', '.join(CATALOGUE)} or 'OD,ID,T' mm (ID 0 = a solid disc)")
        p.add_argument("--clearance", type=float, default=1.0, help="gap to the ball walls, mm")

    f = sub.add_parser("fit", help="analyse a figure, optionally export and slice")
    f.add_argument("input", type=Path)
    common(f)
    f.add_argument("--scale", default="max", help="'max', '85%%' or 0.85 (of the file's size)")
    f.add_argument("--object", help="object id when the 3MF holds several (default: largest)")
    f.add_argument("--rotate-x", type=float, default=0.0, help="degrees, any angle (applied X, Y, then Z)")
    f.add_argument("--rotate-y", type=float, default=0.0)
    f.add_argument("--rotate-z", type=float, default=0.0)
    f.add_argument("--magnets", type=int, default=2, choices=[0, 1, 2, 3], help="number of magnet pockets")
    f.add_argument("--no-magnets", action="store_true", help="same as --magnets 0")
    f.add_argument("--magnet-seat", choices=["steel", "washer", "raised"], default="steel",
                   help="steel: magnets rest on the steel disc (default; 'washer' is the old name); raised: pockets move up into parts "
                        "that float above the bed")
    f.add_argument("--colours", type=int, metavar="N", dest="texture_colours",
                   help="GLB/glTF: reduce the file's colours (texture, vertex colours) to N filaments "
                        "(default: the best value, the count before an added colour costs many more filament "
                             "changes; else as many as are clearly distinct, up to 8)")
    f.add_argument("--details", type=int, default=0, choices=[0, 1, 2, 3],
                   help="GLB/glTF: keep up to N small, high-contrast features (eyes, a mouth) as their own "
                        "filaments on top of --colours, instead of merging them into a big colour")
    f.add_argument("--bend", default="off", help="bend legs/tail lying out past the steel up along the sphere: "
                                                  "auto, off (default), or a strength 0..1")
    f.add_argument("--floor", default="auto", help="flat floor printed into the bottom shell, mm (auto = the one "
                   "that fits this figure largest; 0 = the steel's own seat)")
    f.add_argument("--flat-base", type=float, help="diameter of the flat base, mm (default: the steel's; 0 = off)")
    f.add_argument("--press", type=float, default=0.0, help="press the base flat by up to this, mm (0 = off, the default; 1.2 suggested)")
    f.add_argument("--fill", type=float, default=0.0, help="fill gaps up to this under the base, mm (0 = off, the default; 2.5 suggested)")
    f.add_argument("--paint-depth", type=float, metavar="MM",
                   help="how far paint reaches into the figure (0 = unlimited; default: the project's setting)")
    f.add_argument("--core", type=int, metavar="N",
                   help="filament N prints the inside, past the paint depth (default: the object's own)")
    f.add_argument("--flexi-gap", type=float, default=FLEXI_CLEARANCE, metavar="MM",
                   help="flexi (print-in-place) figures: open every joint to at least this at the print size "
                        f"(0 = as scaled; default {FLEXI_CLEARANCE})")
    f.add_argument("--flexi-wall", type=float, default=FLEXI_WALL, metavar="MM",
                   help="flexi figures: thicken links thinner than this at the print size before opening the joints "
                        f"(0 = off; at most 2; default {FLEXI_WALL})")
    f.add_argument("--steels", "--washers", dest="steels", action="store_true",
                   help="compare every catalogue steel disc and washer (slower)")
    f.add_argument("--out", type=Path, help="write <name>_pokefit_<ball%%>.3mf, shell STL and report here")
    f.add_argument("--slice", action="store_true", help="Bambu Studio time/filament, supports off vs auto")
    f.add_argument("--x10", action="store_true", help="also slice a plate of 10")
    f.set_defaults(fn=cmd_fit)

    b = sub.add_parser("ball", help="print the cavity profile")
    common(b)
    b.set_defaults(fn=cmd_ball)

    ph = sub.add_parser("photos", help="photos of a figure -> coloured GLB (needs a local ComfyUI, see AGENTS.md)")
    for view in ("front", "left", "back", "right"):
        ph.add_argument(f"--{view}", type=Path, help=f"photo of the figure's {view} side"
                        + (" (required; the pose the figure gets)" if view == "front" else ""))
    ph.add_argument("--photo", type=Path, help="instead of the views: ONE photo from any angle (single-view model; "
                                                "turn the result upright with --rotate-* when fitting)")
    ph.add_argument("--clean", type=Path, nargs="+", metavar="PHOTO",
                    help="instead: 1-3 ordinary photos (stock, off-angle, in a ball or on a stand); Qwen-Image-Edit "
                         "redraws them as clean front / left / back views first (pokefit/photoclean.py)")
    ph.add_argument("--photo-colours", action="store_true",
                    help="with --clean: project the redrawn views' colours onto the model (default: the model's own)")
    ph.add_argument("--pose", action="store_true",
                    help="with --clean: also re-pose it with its arms down at its sides (an OpenPose skeleton reference; "
                         "fits a ball better, check the result)")
    ph.add_argument("--no-mirror-right", action="store_true",
                    help="without a right photo, do NOT use the left one mirrored as the right view (default: mirror; "
                         "turn it off for clearly asymmetric figures)")
    ph.add_argument("--model-colours", action="store_true",
                    help="keep the model's own colours (default: the photos' colours projected onto it)")
    ph.add_argument("--out", type=Path, required=True, help="the .glb to write")
    ph.add_argument("--comfy", default="http://127.0.0.1:8188", help="ComfyUI server URL")
    from .imageto3d import SAMPLERS
    g = ph.add_argument_group("generation options (Pixal3D; defaults = the template's, see imageto3d.GenOptions)")
    g.add_argument("--seed", type=int, help="another seed gives another plausible shape (default 0)")
    g.add_argument("--faces", type=int, help="triangles kept; more keep finer colour detail (default 200000)")
    g.add_argument("--detail", type=int, help="shape resolution 1024-1536, step 128 (default 1536)")
    g.add_argument("--remesh", type=int, help="watertight remesh grid 256-2048 (default 768)")
    g.add_argument("--smooth", type=int, help="smoothing passes after the remesh 0-20 (default 20)")
    g.add_argument("--steps", type=float, help="sampler steps x this, 0.5-3 (default 1)")
    g.add_argument("--model", choices=("pixal3d", "trellis2"),
                   help="one photo: Pixal3D (default; takes the photo's colours) or TRELLIS.2")
    g.add_argument("--texture", type=int, help="bake colour into a texture of this size (e.g. 2048; finer detail "
                                                "such as eyes) instead of per-vertex colour (default 0 = vertex)")
    g.add_argument("--guidance", type=float, help="shape guidance (CFG) 1-15 (default 7.5): higher follows the photos "
                                                  "more literally")
    g.add_argument("--tex-guidance", type=float, help="colour guidance (CFG) 1-10 (default 1 = off)")
    g.add_argument("--shift", type=float, help="structure sampler shift 1-10 (default 5)")
    g.add_argument("--sampler", choices=SAMPLERS, help="sampler of every stage (default euler)")
    g.add_argument("--min-piece", type=float, help="drop loose pieces under this share of the largest, 0-0.2 "
                                                   "(default 0.01; 0 keeps every piece)")
    ph.set_defaults(fn=cmd_photos)

    s = sub.add_parser("serve", help="web UI")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--open", action="store_true", help="open the browser")
    s.set_defaults(fn=cmd_serve)

    a = ap.parse_args(argv)
    if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    return int(a.fn(a))
