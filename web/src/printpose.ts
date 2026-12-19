/**
 * "Lies on the bed" (Print card): how the print lies on the build plate, with its predicted time as it changes.
 *
 * - Presets (Automatic, Upright, Belly down, On its back, Left/Right side), three sliders (tip forward/back = rx,
 *   lean left/right = ry, spin on the bed = rz; pokefit/printpose.py `rotation`: Rz · Ry · Rx), "Lay a face down"
 *   (tap a face on the 3D view), and "Fastest…" (a stepped search of every direction, with Cancel and a shortlist).
 * - While a slider moves the engine answers a quick estimate (thinned triangles); on release an exact one. Only the
 *   newest request is in flight here (`PosePanel.ask`); the browser engine also drops stale ones (worker
 *   `LatestOnly`). Replies name their pose model (`model`): one from another model (paint, settings or spools
 *   changed) drops the Fastest shortlist, and a search whose model changed answers `stale`.
 * - "Ways to cut the time": what spool moves, a nozzle split, thicker layers, a merged colour or the fastest pose
 *   would save, each with its total (pipeline.pose_savings). Nothing is applied until the user taps "Use this".
 * - While the block is open the 3D view shows the figure on the bed in that pose (scene.ts `setPrintPose`).
 * `Params.print_turn` is null for Automatic, else [rx, ry, rz]; it is not remembered between figures (prefs.ts).
 */
import { formatDuration } from "./geometry";
import { poseText } from "./printsettings";
import type { FigureHit } from "./scene";
import type {
  Params, PlatePiece, PoseCandidate, PoseEstimate, PoseFace, PoseReply, PrintPose, PoseSearchProgress, SavingOption, SavingsReply,
  Turn,
} from "./types";

export interface PoseHost {
  params(): Params;
  /** False until a figure is open (no session). */
  ready(): boolean;
  /** `sliced`: the turn of the user's slice, whose estimate comes back as `at_slice`. */
  estimate(turn: Turn | null, quick: boolean, sliced: Turn | null): Promise<PoseReply | null>;
  searchStart(): Promise<{ search: string }>;
  searchStep(id: string): Promise<PoseSearchProgress>;
  savings(turn: Turn | null): Promise<SavingsReply>;
  /** The user's slice of this print (same figure and settings; any pose), or null: totals then come from it. */
  sliced(): SliceAnchor | null;
  /** The engine's turn for the flat area under a tap (`pose_for_face`); null when it cannot (no session). */
  face(hit: FigureHit): Promise<PoseFace | null>;
  /** Show the figure on the bed in `turn` (null: back in the ball); `supportAngle`: the project's, in degrees. */
  /** The bed view: `turn`, faces past `supportAngle` tinted, `plate` = pieces standing beside it (printed apart). */
  showPose(turn: Turn | null, supportAngle?: number, plate?: PlatePiece[]): void;
  /** Taps on the 3D view: `fn` gets the tapped face (null: taps orbit again). */
  setPicking(fn: ((hit: FigureHit) => void) | null): void;
  /** The pose (or a setting) changed: analyse again so the report, slice and export use it. */
  changed(): void;
  /** Print filament `k` in filament `j`'s colour (1-based; colorize's merge). */
  mergeColour(k: number, j: number): boolean;
  /** Print from these trays (file order; -1 = as chosen now). */
  useSpools(slots: number[]): void;
  toast(msg: string): void;
}

const $ = <T extends HTMLElement = HTMLElement>(id: string): T => document.getElementById(id) as T;

/** The slider axes: element id stem, turn index. */
const AXES = [["poseRx", 0], ["poseRy", 1], ["poseRz", 2]] as const;
/** A slider within this of a multiple of 45 degrees snaps to it. */
const SNAP = 3;
/** Quick estimates are asked at most this often while a slider moves (ms); the view follows every move. */
const QUICK_MS = 60;

/** An angle wrapped into (-180, 180] and rounded to 0.1 (pokefit/printpose.normal_turn). */
export function wrapAngle(a: number): number {
  if (!Number.isFinite(a)) return 0;
  const w = -((((-a + 180) % 360) + 360) % 360 - 180);
  const r = Math.round(w * 10) / 10;
  return r === 0 ? 0 : r;            // no -0
}

/** A turn from 2 or 3 numbers (rz 0 when missing), each wrapped (`wrapAngle`). */
export function normalTurn(values: readonly number[]): Turn {
  return [wrapAngle(values[0] ?? 0), wrapAngle(values[1] ?? 0), wrapAngle(values[2] ?? 0)];
}

/** A slider value snapped to the nearest multiple of 45 degrees when within `SNAP`. */
export function snapAngle(a: number): number {
  const near = Math.round(a / 45) * 45;
  return Math.abs(a - near) <= SNAP ? near : a;
}

/** The turn that puts figure direction `up` (any length) straight up (printpose.turn_for_up); rz as given. */
export function turnForUp(up: readonly number[], rz = 0): Turn {
  const len = Math.hypot(up[0], up[1], up[2]);
  if (!(len > 0)) return [0, 0, wrapAngle(rz)];
  const [ux, uy, uz] = [up[0] / len, up[1] / len, up[2] / len];
  const ry = -Math.asin(Math.max(-1, Math.min(1, ux)));
  // Straight along ±X the tip angle is free: keep it 0.
  const rx = Math.abs(ux) > 1 - 1e-9 ? 0 : Math.atan2(uy, uz);
  const deg = (r: number): number => Math.round((r * 180) / Math.PI * 10) / 10;
  return normalTurn([deg(rx), deg(ry), rz]);
}

/** The turn lying face `normal` (figure frame) flat on the bed: that face's outward normal points down. */
export function turnForFace(normal: readonly number[]): Turn {
  return turnForUp([-normal[0], -normal[1], -normal[2]]);
}

/** "2h 11m" with a sign ("-2h 11m", "+5 min") for a difference in seconds. */
export function signedDuration(seconds: number): string {
  if (Math.abs(seconds) < 30) return "±0";
  return `${seconds < 0 ? "−" : "+"}${formatDuration(Math.abs(seconds))}`;
}

/** The readout's breakdown of one estimate, against upright's. */
/** A pose's total from the user's slice (spec 2.1): the slice's time, moved by the estimated difference between
 *  this pose and the sliced one. Bambu's time has no track-switch reloads, so they are added on top. */
export function anchoredSeconds(e: PoseEstimate, atSlice: PoseEstimate, sliceSeconds: number): number {
  return sliceSeconds + (e.seconds - e.reload_s) - (atSlice.seconds - atSlice.reload_s) + e.reload_s;
}

/** The slice a pose's totals start from: its Bambu time and the turn it was made in. */
export interface SliceAnchor {
  turn: Turn;
  seconds: number;
}

export function readoutText(e: PoseEstimate, upright: PoseEstimate | null,
  anchor: { slice: SliceAnchor; atSlice: PoseEstimate } | null = null): string {
  const bits = [`model ${formatDuration(e.model_s)}`];
  if ((e.tower_s ?? 0) >= 30) bits.push(`prime tower ${formatDuration(e.tower_s ?? 0)}`);
  if (e.changes) bits.push(`${e.changes} filament changes ${formatDuration(e.change_s)}`);
  if (e.switches) bits.push(`${e.switches} nozzle switches ${formatDuration(e.switch_s)}`);
  if (e.reloads) bits.push(`${e.reloads} reloads ${formatDuration(e.reload_s)} (spools as loaded)`);
  if (e.support_s >= 30) bits.push(`supports ${formatDuration(e.support_s)}`);
  const total = anchor ? anchoredSeconds(e, anchor.atSlice, anchor.slice.seconds) : e.seconds;
  const from = anchor
    ? sameTurn(e.turn, anchor.slice.turn) ? " (your slice)" : ` from your slice (${formatDuration(anchor.slice.seconds)} as sliced)`
    : "";
  let text = `About ${formatDuration(total)}${from}: ${bits.join(", ")}. ${e.height_mm.toFixed(0)} mm tall, ` +
    `${e.layers} layers, ${Math.round(e.support_mm2)} mm² over the support angle.`;
  const isUpright = e.turn[0] === 0 && e.turn[1] === 0;
  if (upright && !isUpright) {
    const up = anchor ? anchoredSeconds(upright, anchor.atSlice, anchor.slice.seconds) : upright.seconds;
    text += ` Upright: ${formatDuration(up)} (${signedDuration(total - up)}).`;
  }
  return text;
}

/** A savings row's one line ("Saves 41 min: 4h 12m"). */
export function savingText(o: SavingOption): string {
  return `saves ${formatDuration(o.saves_s)} → ${formatDuration(o.seconds)}`;
}

/** Same turn (to 0.1 degree), or both automatic. */
function sameTurn(a: readonly number[] | null | undefined, b: readonly number[] | null | undefined): boolean {
  if (!a || !b) return !a && !b;
  return normalTurn(a).every((v, i) => v === normalTurn(b)[i]);
}

/** Two colour dots "from -> to" for a merge row (the colour that goes, the one it becomes). */
function mergeSwatches(from: string, to: string): HTMLElement {
  const span = document.createElement("span");
  span.className = "pose-merge";
  span.setAttribute("aria-hidden", "true");
  const a = document.createElement("i");
  a.style.background = from;
  const b = document.createElement("i");
  b.style.background = to;
  span.append(a, document.createTextNode("→"), b);
  return span;
}

export class PosePanel {
  /** The last exact reply (the readout, the auto pose's turn). */
  private reply: PoseReply | null = null;
  /** Newest-wins request bookkeeping: one estimate in flight, the newest waiting one sent when it returns. */
  private inflight = false;
  private waiting: { turn: Turn | null; quick: boolean } | null = null;
  private seq = 0;
  private lastQuickAt = 0;
  private quickTimer = 0;
  private savingsSeq = 0;
  /** The running "Fastest" search (cancelled = true stops it after the current step). */
  private search: { cancelled: boolean } | null = null;
  private shortlist: PoseCandidate[] = [];
  /** The pose model the shortlist was found for (its replies' `model`). */
  private shortlistModel = 0;
  /** The model and turn the savings list is for: asked again only when either changes (or a search finished). */
  private savingsKey = "";
  private picking = false;
  private open = false;
  /** The Print card is collapsed: the bed view is left while it is (collapse.ts sets the card's class). */
  private hidden = false;

  constructor(private host: PoseHost) {
    const block = $<HTMLDetailsElement>("poseBlock");
    block.addEventListener("toggle", () => this.setOpen(block.open && !this.hidden));
    for (const b of $("posePresets").querySelectorAll<HTMLButtonElement>("button[data-turn]")) {
      b.addEventListener("click", () => {
        const v = b.dataset.turn ?? "auto";
        this.setTurn(v === "auto" ? null : normalTurn(v.split(",").map(Number)), true);
      });
    }
    $("poseFastest").addEventListener("click", () => void this.runSearch());
    $("poseCancel").addEventListener("click", () => { if (this.search) this.search.cancelled = true; });
    $("poseFace").addEventListener("click", () => this.togglePicking());
    for (const [id, i] of AXES) {
      const range = $<HTMLInputElement>(id);
      const num = $<HTMLInputElement>(`${id}N`);
      range.addEventListener("input", () => this.axisMoved(i, snapAngle(+range.value), false));
      range.addEventListener("change", () => this.axisMoved(i, snapAngle(+range.value), true));
      range.addEventListener("keydown", (ev) => {
        const step = { ArrowRight: 1, ArrowUp: 1, ArrowLeft: -1, ArrowDown: -1 }[ev.key];
        if (!ev.shiftKey || step === undefined) return;
        ev.preventDefault();                       // Shift: 1 degree, not the range's 5
        this.axisMoved(i, normalTurn(this.shownTurn())[i] + step, true);
      });
      num.addEventListener("change", () => this.axisMoved(i, +num.value, true));
      // Double-tap the label: that axis back to 0.
      $(`${id}L`).addEventListener("dblclick", () => this.axisMoved(i, 0, true));
    }
    // Collapsing the Print card hides the block: leave the bed view then, come back when it opens again.
    const card = block.closest(".card");
    if (card) {
      new MutationObserver(() => {
        const hidden = card.classList.contains("collapsed");
        if (hidden === this.hidden) return;
        this.hidden = hidden;
        this.setOpen(block.open && !hidden);
      }).observe(card, { attributes: true, attributeFilter: ["class"] });
    }
    this.render();
  }

  /** Another tool (painting, reshape) took the taps on the view: "Lay a face down" is off, its handler gone. */
  released(): void {
    if (!this.picking) return;
    this.picking = false;
    $("poseFace").setAttribute("aria-pressed", "false");
  }

  /** A new analysis (the figure or a setting the pose depends on changed). Open: estimate again. Closed: the summary
   *  from the report's pose (`pose`: Report.toolchange.pose), so a closed block costs no engine call. */
  refresh(pose?: PrintPose): void {
    if (!this.host.ready()) {
      this.reply = null;
      this.render();
      return;
    }
    // A figure is open now: the "Open a figure" placeholder from before its analysis would be wrong.
    if (!this.reply) $("poseReadout").textContent = this.waitingText();
    if (this.open) {
      void this.ask(this.chosenTurn(), false);
      return;
    }
    this.renderControls();
    const e = pose?.estimate;
    if (e) $("poseSum").textContent = `${pose.auto ? `automatic: ${poseText(e.turn)}` : poseText(e.turn)} · ${formatDuration(e.seconds)}`;
  }

  /** The readout before the first estimate: what is missing (a figure) or that it is being worked out. */
  private waitingText(): string {
    return this.host.ready() ? "Working out how long each way takes…" : "Open a figure to see how long each way takes.";
  }

  /** The chosen turn, or null for Automatic. */
  private chosenTurn(): Turn | null {
    const t = this.host.params().print_turn;
    return t ? normalTurn(t) : null;
  }

  /** A new figure: forget the shortlist and any search. */
  reset(): void {
    if (this.search) this.search.cancelled = true;
    this.shortlist = [];
    this.savingsKey = "";
    this.reply = null;
    this.stopPicking();
    this.renderShortlist();
    this.render();
  }

  private setOpen(open: boolean): void {
    this.open = open;
    if (!open) {
      this.stopPicking();
      this.host.showPose(null);
      return;
    }
    this.host.showPose(this.shownTurn(), this.supportAngle(), this.plate());
    if (this.host.ready()) void this.ask(this.chosenTurn(), false);
  }

  /** Printed apart on one plate: the pieces beside the base (the last reply's), else none. */
  private plate(): PlatePiece[] {
    return this.reply?.plate ?? [];
  }

  /** The project's support threshold (the last exact reply's), else Bambu's default. */
  private supportAngle(): number {
    return this.reply?.support_angle ?? 30;
  }

  /** The turn on show: the chosen one, else the automatic pose's (once known), else upright. */
  private shownTurn(): Turn {
    return this.chosenTurn() ?? this.reply?.estimate.turn ?? [0, 0, 0];
  }

  /** Choose `turn` (null = Automatic); `final`: analyse again and ask the exact estimate. */
  private setTurn(turn: Turn | null, final: boolean): void {
    const p = this.host.params();
    p.print_turn = turn;
    if (this.open) this.host.showPose(this.shownTurn(), this.supportAngle(), this.plate());
    this.renderControls();
    if (final) {
      void this.ask(turn, false);
      this.host.changed();
    } else {
      this.quick(turn);
    }
  }

  private axisMoved(i: number, value: number, final: boolean): void {
    const t = normalTurn(this.shownTurn());
    t[i] = wrapAngle(value);
    this.setTurn(t, final);
  }

  /** A quick estimate for a moving slider, at most every QUICK_MS (the last move always gets one). */
  private quick(turn: Turn | null): void {
    window.clearTimeout(this.quickTimer);
    const wait = QUICK_MS - (performance.now() - this.lastQuickAt);
    if (wait <= 0) {
      this.lastQuickAt = performance.now();
      void this.ask(turn, true);
    } else {
      this.quickTimer = window.setTimeout(() => this.quick(turn), wait);
    }
  }

  /** Ask an estimate; while one is in flight only the newest request waits (stale ones are never sent). */
  private async ask(turn: Turn | null, quick: boolean): Promise<void> {
    if (!this.host.ready()) return;
    if (!quick) window.clearTimeout(this.quickTimer);
    if (this.inflight) {
      // An exact request is never replaced by a quick one sent before it.
      if (!(quick && this.waiting && !this.waiting.quick)) this.waiting = { turn, quick };
      $("poseReadout").classList.add("pending");
      return;
    }
    this.inflight = true;
    const seq = ++this.seq;
    $("poseReadout").classList.add("pending");
    try {
      const r = await this.host.estimate(turn, quick, this.host.sliced()?.turn ?? null);
      if (r && seq === this.seq && r.estimate) {
        if (!quick) {
          this.reply = r;
          if (this.open) this.host.showPose(this.shownTurn(), this.supportAngle(), this.plate());
        }
        if (this.shortlist.length && r.model !== undefined && r.model !== this.shortlistModel) {
          this.shortlist = [];                      // found for another print (paint, settings or spools changed)
          this.renderShortlist();
        }
        this.renderReadout(r);
        if (!quick) void this.loadSavings(turn, `${r.model ?? ""}|${JSON.stringify(turn)}`);
      }
    } catch (e) {
      $("poseReadout").textContent = `No estimate: ${e instanceof Error ? e.message : String(e)}`;
    } finally {
      this.inflight = false;
      const next = this.waiting;
      this.waiting = null;
      if (next) void this.ask(next.turn, next.quick);
      else $("poseReadout").classList.remove("pending");
    }
  }

  /** The savings list for `turn`; `key` (model and turn) skips asking again for the same print (an analysis after a
   *  change asks the estimate again, and the savings are the costly part). No key: always ask. */
  private async loadSavings(turn: Turn | null, key = ""): Promise<void> {
    if (key && key === this.savingsKey) return;
    this.savingsKey = key;
    const seq = ++this.savingsSeq;
    const list = $("poseSavings");
    list.setAttribute("aria-busy", "true");
    try {
      const r = await this.host.savings(turn);
      if (seq !== this.savingsSeq) return;
      this.renderSavings(r.options, r.spools_unread === true);
    } catch (e) {
      if (key === this.savingsKey) this.savingsKey = "";      // ask again next time
      if (seq === this.savingsSeq) {
        list.replaceChildren(row(`No savings estimate: ${e instanceof Error ? e.message : String(e)}`));
      }
    } finally {
      if (seq === this.savingsSeq) list.removeAttribute("aria-busy");
    }
  }

  /** "Fastest…": step the engine's search to the end (or Cancel), showing progress, then the shortlist. */
  private async runSearch(): Promise<void> {
    if (this.search || !this.host.ready()) return;
    const run = { cancelled: false };
    this.search = run;
    const bar = $<HTMLProgressElement>("poseProgress");
    $("poseSearch").hidden = false;
    $<HTMLButtonElement>("poseFastest").disabled = true;
    bar.removeAttribute("value");
    $("poseSearchText").textContent = "Trying every way it could lie…";
    try {
      const { search } = await this.host.searchStart();
      for (;;) {
        if (run.cancelled) {
          $("poseSearchText").textContent = "";
          break;
        }
        const p = await this.host.searchStep(search);
        if (run.cancelled) {                         // Cancel (or a new figure) during the step: drop its answer
          $("poseSearchText").textContent = "";
          break;
        }
        if (p.stale) {
          this.shortlist = [];
          this.renderShortlist();
          throw new Error("the figure or a setting changed during the search: run Fastest… again");
        }
        if (p.total > 0) {
          bar.max = p.total;
          bar.value = p.done;
        }
        if (p.best) $("poseSearchText").textContent = `Best so far: ${poseText(p.best.turn)}, ${formatDuration(p.best.seconds)}`;
        if (p.unknown) throw new Error("the search was dropped (a newer one started)");
        if (p.finished) {
          this.shortlist = p.shortlist ?? [];
          this.shortlistModel = p.model ?? 0;
          this.renderShortlist();
          void this.loadSavings(this.chosenTurn());          // the found pose joins the ways to cut the time
          break;
        }
      }
    } catch (e) {
      this.host.toast(`Fastest pose: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      this.search = null;
      $("poseSearch").hidden = true;
      $<HTMLButtonElement>("poseFastest").disabled = false;
    }
  }

  private togglePicking(): void {
    if (this.picking) {
      this.stopPicking();
      return;
    }
    this.picking = true;
    $("poseFace").setAttribute("aria-pressed", "true");
    this.host.toast("Tap the face that should lie on the bed.");
    this.host.setPicking((hit) => {
      this.stopPicking();
      void this.layFace(hit);
    });
  }

  /** The tapped flat area down: the engine averages the area round the tap (one triangle's normal tilts a facetted
   *  face); the tapped triangle's own normal when the engine cannot answer. */
  private async layFace(hit: FigureHit): Promise<void> {
    let turn = turnForFace(hit.normal);
    try {
      const r = await this.host.face(hit);
      if (r) turn = normalTurn(r.turn);
    } catch (e) {
      this.host.toast(`Lay a face down: ${e instanceof Error ? e.message : String(e)}; using the tapped triangle.`);
    }
    this.setTurn(turn, true);
  }

  private stopPicking(): void {
    if (!this.picking) return;
    this.picking = false;
    $("poseFace").setAttribute("aria-pressed", "false");
    this.host.setPicking(null);
  }

  private apply(o: SavingOption): void {
    const a = o.apply;
    if (!a) return;
    const p = this.host.params();
    if (a.merge) {
      if (!this.host.mergeColour(a.merge[0], a.merge[1])) {
        this.host.toast("Could not merge those colours now (painting is busy?).");
        return;
      }
      return;                                      // colorize analyses again itself
    }
    if (a.slots) this.host.useSpools(a.slots);
    if (a.nozzles !== undefined) p.nozzles = a.nozzles;
    if (a.layer_height !== undefined) p.layer_height = a.layer_height;
    if (a.print_turn) {
      this.setTurn(normalTurn(a.print_turn), true);
      return;
    }
    this.host.changed();
    void this.ask(this.chosenTurn(), false);
  }

  // ---------------------------------------------------------------- rendering

  private render(): void {
    this.renderControls();
    if (!this.reply) {
      $("poseReadout").textContent = this.waitingText();
      $("poseWarn").replaceChildren();
      $("poseSum").textContent = "";
      $("poseSavings").replaceChildren();
      $("poseSavingsSum").textContent = "";
    }
  }

  private renderControls(): void {
    const chosen = this.host.params().print_turn;
    const t = this.shownTurn();
    for (const [id, i] of AXES) {
      const range = $<HTMLInputElement>(id);
      // -180 and 180 are the same turn: a thumb held at the left end is not thrown to the right one.
      if (Math.abs(wrapAngle(+range.value) - t[i]) > 0.05) range.value = String(t[i]);
      $<HTMLInputElement>(`${id}N`).value = String(t[i]);
    }
    for (const b of $("posePresets").querySelectorAll<HTMLButtonElement>("button[data-turn]")) {
      const v = b.dataset.turn ?? "auto";
      const on = v === "auto" ? !chosen : !!chosen && sameTurn(v.split(",").map(Number), chosen);
      b.setAttribute("aria-checked", String(on));
    }
    $("poseSum").textContent = chosen ? poseText(normalTurn(chosen)) : "automatic";
  }

  private renderReadout(r: PoseReply): void {
    const e = r.estimate;
    const slice = this.host.sliced();
    const anchor = slice && r.at_slice ? { slice, atSlice: r.at_slice } : null;
    $("poseReadout").textContent = readoutText(e, r.upright, anchor) + (e.exact ? "" : " (quick estimate)");
    const notes = [...e.warnings];
    if (r.more_support) notes.push("Needs more support than upright.");
    if (r.flexi) notes.push("Flexi figures print upright: links printed lying down can fuse.");
    $("poseWarn").replaceChildren(...notes.map((w) => row(w)));
    const chosen = this.host.params().print_turn;
    if (!chosen) {
      if (this.open) this.host.showPose(e.turn, this.supportAngle(), this.plate());
      this.renderControls();                  // the sliders show the automatic pose
    }
    $("poseSum").textContent = `${chosen ? poseText(normalTurn(chosen)) : `automatic: ${poseText(e.turn)}`} · ` +
      formatDuration(anchor ? anchoredSeconds(e, anchor.atSlice, anchor.slice.seconds) : e.seconds);
  }

  private renderShortlist(): void {
    const list = $("poseShortlist");
    list.hidden = !this.shortlist.length;
    const upright = this.reply?.upright ?? null;
    list.replaceChildren(...this.shortlist.map((c) => {
      const li = document.createElement("li");
      li.className = "pose-row";
      const text = document.createElement("span");
      text.className = "pose-row-text";
      const saved = upright ? ` (${signedDuration(c.seconds - upright.seconds)} vs upright)` : "";
      text.textContent = `${poseText(c.turn)}: ${formatDuration(c.seconds)}${saved}, ${c.changes} filament changes` +
        (c.more_support ? " · needs more support" : "");
      // Tap the row: preview it on the bed; "Use this": print it that way.
      text.addEventListener("click", () => { if (this.open) this.host.showPose(c.turn, this.supportAngle(), this.plate()); });
      // Pointing at a row previews it too (a tap does the same: no hover-only affordance); leaving shows the chosen.
      text.addEventListener("pointerenter", (e) => {
        if (this.open && e.pointerType === "mouse") this.host.showPose(c.turn, this.supportAngle(), this.plate());
      });
      text.addEventListener("pointerleave", (e) => {
        if (this.open && e.pointerType === "mouse") this.host.showPose(this.shownTurn(), this.supportAngle(), this.plate());
      });
      const use = document.createElement("button");
      use.type = "button";
      use.className = "btn";
      use.textContent = "Use this";
      use.addEventListener("click", () => this.setTurn(normalTurn(c.turn), true));
      li.append(text, use);
      return li;
    }));
  }

  private renderSavings(options: SavingOption[], spoolsUnread = false): void {
    const list = $("poseSavings");
    // The folded list's summary: the best saving (the list is sorted, looks-changing merges last).
    const best = options.reduce<SavingOption | null>((b, o) => (!b || o.saves_s > b.saves_s ? o : b), null);
    $("poseSavingsSum").textContent = best ? `· up to ${formatDuration(best.saves_s)} (${best.title})` : "";
    const unread = spoolsUnread
      ? [row("Read your printer's spools (Use my printer's AMS) to see which spools and nozzles would be faster.")]
      : [];
    if (!options.length) {
      list.replaceChildren(row("Nothing found that saves a minute or more."), ...unread);
      return;
    }
    const rows: HTMLElement[] = [];
    let looks = false;
    for (const o of options) {
      if (o.kind === "merge" && !looks) {
        looks = true;
        const h = document.createElement("li");
        h.className = "pose-looks";
        h.textContent = "Changes how it looks:";
        rows.push(h);
      }
      const li = document.createElement("li");
      li.className = "pose-row";
      const text = document.createElement("span");
      text.className = "pose-row-text";
      const title = document.createElement("strong");
      title.textContent = o.title;
      if (o.kind === "merge" && o.colour_from && o.colour_to) text.append(mergeSwatches(o.colour_from, o.colour_to));
      const detail = document.createElement("span");
      detail.className = "muted";
      const moves = o.moves.length
        ? ` Move by hand: ${o.moves.map((m) => `${m.spool} to ${m.to}${m.swap_with ? ` (swap with ${m.swap_with})` : ""}`).join("; ")}.`
        : "";
      detail.textContent = ` ${savingText(o)}. ${o.detail}${moves}`;
      text.append(title, detail);
      li.append(text);
      if (o.apply) {
        const use = document.createElement("button");
        use.type = "button";
        use.className = "btn";
        use.textContent = "Use this";
        use.addEventListener("click", () => this.apply(o));
        li.append(use);
      }
      rows.push(li);
    }
    list.replaceChildren(...rows, ...unread);
  }
}

function row(text: string): HTMLLIElement {
  const li = document.createElement("li");
  li.textContent = text;
  return li;
}
