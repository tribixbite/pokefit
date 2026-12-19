/**
 * The "Lies on the bed" panel in a DOM (happy-dom), on index.html's own markup: presets and sliders set the turn,
 * only the newest estimate is asked while one is in flight, Fastest… steps to a shortlist (and Cancel stops it),
 * and savings are applied only when picked.
 */
import { afterAll, beforeAll, beforeEach, describe, expect, test } from "bun:test";
import { GlobalRegistrator } from "@happy-dom/global-registrator";
import { readFileSync } from "node:fs";
import { formatDuration } from "./geometry";
import type { PoseHost, PosePanel as Panel, SliceAnchor } from "./printpose";
import type { Params, PoseEstimate, PoseFace, PoseReply, PoseSearchProgress, SavingOption, SavingsReply, Turn } from "./types";

beforeAll(() => GlobalRegistrator.register());
afterAll(() => GlobalRegistrator.unregister());

const html = readFileSync(new URL("../index.html", import.meta.url), "utf-8");
const start = html.indexOf('<details id="poseBlock"');
const block = html.slice(start, html.indexOf("</details>", start) + "</details>".length);

const est = (turn: Turn, seconds: number, exact = true): PoseEstimate => ({
  turn, seconds, model_s: 600, change_s: seconds - 600, switch_s: 0, reload_s: 0, support_s: 0, changes: 10,
  switches: 0, reloads: 0, layers: 100, purge_g: 1, height_mm: 20, support_mm2: 0, support_mm3: 0, bed_mm2: 50,
  floating: 0, gaps: false, nozzle_of: [1, 2], exact, warnings: [],
});

function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => { resolve = r; });
  return { promise, resolve };
}

/** A host that records calls; estimates wait until the test answers them. */
class FakeHost implements PoseHost {
  p: Params = { print_turn: null } as Params;
  asked: { turn: Turn | null; quick: boolean; answer: (r: PoseReply | null) => void }[] = [];
  shown: (Turn | null)[] = [];
  changes = 0;
  merged: [number, number][] = [];
  spools: number[][] = [];
  steps: PoseSearchProgress[] = [];
  savingsReply: SavingsReply = { now: null, options: [] };
  picking: ((hit: { point: number[]; normal: number[] }) => void) | null = null;
  params(): Params { return this.p; }
  ready(): boolean { return true; }
  slice: SliceAnchor | null = null;
  sliced(): SliceAnchor | null { return this.slice; }
  slicedAsked: (Turn | null)[] = [];
  estimate(turn: Turn | null, quick: boolean, sliced: Turn | null = null): Promise<PoseReply | null> {
    const d = deferred<PoseReply | null>();
    this.slicedAsked.push(sliced);
    this.asked.push({ turn, quick, answer: d.resolve });
    return d.promise;
  }
  async searchStart(): Promise<{ search: string }> { return { search: "s1" }; }
  async searchStep(): Promise<PoseSearchProgress> {
    await new Promise((r) => setTimeout(r, 0));          // an engine step takes a turn of the event loop
    return this.steps.shift() ?? { done: 1, total: 1, finished: true, best: null, shortlist: [] };
  }
  savingsCalls = 0;
  /** The engine's face answer (null: the fallback, the tapped triangle's normal); `fail` makes it throw. */
  faceReply: PoseFace | null = null;
  faceFails = false;
  async face(): Promise<PoseFace | null> {
    if (this.faceFails) throw new Error("no triangle near that point");
    return this.faceReply;
  }
  async savings(): Promise<SavingsReply> { this.savingsCalls++; return this.savingsReply; }
  angles: (number | undefined)[] = [];
  showPose(turn: Turn | null, supportAngle?: number): void {
    this.shown.push(turn);
    this.angles.push(supportAngle);
  }
  setPicking(fn: ((hit: { point: number[]; normal: number[] }) => void) | null): void { this.picking = fn; }
  changed(): void { this.changes++; }
  mergeColour(k: number, j: number): boolean { this.merged.push([k, j]); return true; }
  useSpools(slots: number[]): void { this.spools.push(slots); }
  toasts: string[] = [];
  toast(text: string): void { this.toasts.push(text); }
}

const reply = (turn: Turn, seconds: number, exact = true): PoseReply => ({
  estimate: est(turn, seconds, exact), upright: est([0, 0, 0], 20000), auto: false, more_support: false,
  layer_height: 0.2, flexi: false,
});

const flush = (): Promise<void> => new Promise((r) => setTimeout(r, 0));
const $ = <T extends HTMLElement = HTMLElement>(id: string): T => document.getElementById(id) as T;

let PosePanel: typeof Panel;
let host: FakeHost;
let panel: Panel;

beforeEach(async () => {
  document.body.innerHTML = block;
  ({ PosePanel } = await import("./printpose"));
  host = new FakeHost();
  panel = new PosePanel(host);                          // binds to the markup; driven through the DOM
});

describe("PosePanel", () => {
  test("before its first estimate the readout says it is working, not to open a figure", () => {
    $("poseReadout").textContent = "Open a figure to see how long each way takes.";
    panel.refresh(undefined);
    expect($("poseReadout").textContent).toBe("Working out how long each way takes…");
  });

  test("a preset sets the turn, asks an exact estimate and analyses again", async () => {
    const belly = $("posePresets").querySelector<HTMLButtonElement>('button[data-turn="90,0,0"]');
    belly?.click();
    expect(host.p.print_turn).toEqual([90, 0, 0]);
    expect(host.changes).toBe(1);
    expect(host.asked).toHaveLength(1);
    expect(host.asked[0]).toMatchObject({ turn: [90, 0, 0], quick: false });
    expect(belly?.getAttribute("aria-checked")).toBe("true");
    host.asked[0].answer(reply([90, 0, 0], 15780));
    await flush();
    expect($("poseReadout").textContent).toStartWith("About 4h 23m");
    expect($("poseReadout").textContent).toContain("Upright: 5h 33m (−1h 10m)");
    expect($("poseSum").textContent).toContain("on its front");
  });

  test("while one estimate is in flight only the newest waits; an exact one is never displaced by a quick one", async () => {
    const rx = $("poseRx") as HTMLInputElement;
    rx.value = "30";
    rx.dispatchEvent(new Event("change"));                 // exact for 30
    for (const v of ["35", "40", "45"]) {
      rx.value = v;
      rx.dispatchEvent(new Event("change"));               // exact asks while the first is in flight
    }
    expect(host.asked).toHaveLength(1);
    host.asked[0].answer(reply([30, 0, 0], 18000));
    await flush();
    expect(host.asked).toHaveLength(2);
    expect(host.asked[1]).toMatchObject({ turn: [45, 0, 0], quick: false });
    // A stale answer (an older request) does not overwrite a newer one's readout.
    host.asked[1].answer(reply([45, 0, 0], 16000));
    await flush();
    expect($("poseReadout").textContent).toStartWith("About 4h 27m");
    expect($("poseReadout").classList.contains("pending")).toBe(false);
  });

  test("Fastest… steps to a shortlist; Use this chooses it", async () => {
    host.steps = [
      { done: 3, total: 10, finished: false, best: { ...est([60, 0, 0], 14000), more_support: false }, shortlist: null },
      { done: 10, total: 10, finished: true, best: null,
        shortlist: [{ ...est([60, 0, 0], 14000), more_support: false }, { ...est([-120, 0, 0], 14100), more_support: true }] },
    ];
    $("poseFastest").click();
    for (let i = 0; i < 6; i++) await flush();
    const rows = $("poseShortlist").querySelectorAll("li");
    expect(rows).toHaveLength(2);
    expect(rows[1].textContent).toContain("needs more support");
    expect($("poseSearch").hidden).toBe(true);
    // Pointing at a row previews it on the bed; leaving shows the chosen pose again (nothing is chosen).
    const text = rows[1].querySelector<HTMLElement>("span, div") ?? rows[1];
    const block = $<HTMLDetailsElement>("poseBlock");
    block.open = true;
    block.dispatchEvent(new Event("toggle"));
    const shownBefore = host.shown.length;
    text.dispatchEvent(Object.assign(new Event("pointerenter"), { pointerType: "mouse" }));
    expect(host.shown[shownBefore]).toEqual([-120, 0, 0]);
    text.dispatchEvent(Object.assign(new Event("pointerleave"), { pointerType: "mouse" }));
    expect(host.shown.at(-1)).not.toEqual([-120, 0, 0]);
    expect(host.p.print_turn ?? null).toBeNull();
    rows[0].querySelector("button")?.click();
    expect(host.p.print_turn).toEqual([60, 0, 0]);
  });

  test("Cancel stops the search", async () => {
    host.steps = Array.from({ length: 50 }, (_, i) => ({ done: i, total: 50, finished: false, best: null, shortlist: null }));
    $("poseFastest").click();
    await flush();
    $("poseCancel").click();
    for (let i = 0; i < 6; i++) await flush();
    expect(host.steps.length).toBeGreaterThan(40);
    expect($("poseSearch").hidden).toBe(true);
  });

  test("savings are listed, merges last, and applied only when picked", async () => {
    const opt = (kind: SavingOption["kind"], apply: SavingOption["apply"], saves: number): SavingOption => ({
      kind, title: kind, detail: "", seconds: 20000 - saves, saves_s: saves, apply, moves: [], slots: null, nozzles: null,
    });
    host.savingsReply = { now: est([0, 0, 0], 20000), options: [
      opt("layer", { layer_height: 0.28 }, 3600), opt("spools", { slots: [4, 7], nozzles: [1, 2] }, 1200),
      opt("merge", { merge: [3, 1] }, 900)] };
    $("posePresets").querySelector<HTMLButtonElement>('button[data-turn="0,0,0"]')?.click();
    host.asked[0].answer(reply([0, 0, 0], 20000));
    for (let i = 0; i < 4; i++) await flush();
    const items = [...$("poseSavings").querySelectorAll("li")];
    expect(items.map((li) => li.className)).toEqual(["pose-row", "pose-row", "pose-looks", "pose-row"]);
    expect(host.p.layer_height).toBeUndefined();
    items[0].querySelector("button")?.click();
    expect(host.p.layer_height).toBe(0.28);
    items[1].querySelector("button")?.click();
    expect(host.spools).toEqual([[4, 7]]);
    expect(host.p.nozzles).toEqual([1, 2]);
    items[3].querySelector("button")?.click();
    expect(host.merged).toEqual([[3, 1]]);
  });

  test("a stale search drops the shortlist; a reply from another model clears an old one", async () => {
    host.steps = [{ done: 0, total: 0, finished: true, best: null, shortlist: null, stale: true }];
    $("poseFastest").click();
    for (let i = 0; i < 6; i++) await flush();
    expect($("poseShortlist").hidden).toBe(true);
    expect($<HTMLButtonElement>("poseFastest").disabled).toBe(false);
    host.steps = [{ done: 1, total: 1, finished: true, best: null, model: 7,
      shortlist: [{ ...est([60, 0, 0], 14000), more_support: false }] }];
    $("poseFastest").click();
    for (let i = 0; i < 6; i++) await flush();
    expect($("poseShortlist").querySelectorAll("li")).toHaveLength(1);
    $("posePresets").querySelector<HTMLButtonElement>('button[data-turn="0,0,0"]')?.click();
    host.asked.at(-1)?.answer({ ...reply([0, 0, 0], 20000), model: 7 });
    await flush();
    expect($("poseShortlist").hidden).toBe(false);                         // same print: kept
    $("posePresets").querySelector<HTMLButtonElement>('button[data-turn="90,0,0"]')?.click();
    host.asked.at(-1)?.answer({ ...reply([90, 0, 0], 16000), model: 8 });
    await flush();
    expect($("poseShortlist").hidden).toBe(true);                          // another print: dropped
  });

  test("savings are asked once per model and turn", async () => {
    const up = $("posePresets").querySelector<HTMLButtonElement>('button[data-turn="0,0,0"]');
    up?.click();
    host.asked.at(-1)?.answer({ ...reply([0, 0, 0], 20000), model: 3 });
    for (let i = 0; i < 3; i++) await flush();
    expect(host.savingsCalls).toBe(1);
    up?.click();                                                           // e.g. the analysis asks again
    host.asked.at(-1)?.answer({ ...reply([0, 0, 0], 20000), model: 3 });
    for (let i = 0; i < 3; i++) await flush();
    expect(host.savingsCalls).toBe(1);
    up?.click();
    host.asked.at(-1)?.answer({ ...reply([0, 0, 0], 20000), model: 4 });  // paint changed: another model
    for (let i = 0; i < 3; i++) await flush();
    expect(host.savingsCalls).toBe(2);
  });

  test("another tool taking the taps turns Lay a face down off without clearing its handler", () => {
    $("poseFace").click();
    const mine = host.picking;
    host.picking = () => undefined;                                        // painting took the view's taps
    panel.released();
    expect($("poseFace").getAttribute("aria-pressed")).toBe("false");
    ($<HTMLDetailsElement>("poseBlock")).open = false;
    $("poseBlock").dispatchEvent(new Event("toggle"));
    expect(host.picking).not.toBe(mine);
    expect(host.picking).not.toBeNull();                                   // painting keeps its taps
  });

  test("Shift + arrow turns one degree; the bed view gets the project's support angle", async () => {
    const block = $<HTMLDetailsElement>("poseBlock");
    block.open = true;
    block.dispatchEvent(new Event("toggle"));
    host.asked.at(-1)?.answer({ ...reply([60, 0, 0], 14000), support_angle: 40 });
    await flush();
    expect(host.angles.at(-1)).toBe(40);
    const rx = $<HTMLInputElement>("poseRx");
    host.p.print_turn = [60, 0, 0];
    rx.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", shiftKey: true, bubbles: true }));
    expect(host.p.print_turn).toEqual([61, 0, 0]);
    rx.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowLeft", shiftKey: true, bubbles: true }));
    rx.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowLeft", shiftKey: true, bubbles: true }));
    expect(host.p.print_turn).toEqual([59, 0, 0]);
    rx.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowLeft", bubbles: true }));   // no Shift: the range's own
    expect(host.p.print_turn).toEqual([59, 0, 0]);
    expect(host.angles.at(-1)).toBe(40);
  });

  test("with a slice of this print, totals come from it", async () => {
    host.slice = { turn: [60, 0, 0], seconds: 15840 };
    $("posePresets").querySelector<HTMLButtonElement>('button[data-turn="90,0,0"]')?.click();
    expect(host.slicedAsked.at(-1)).toEqual([60, 0, 0]);
    host.asked.at(-1)?.answer({ ...reply([90, 0, 0], 20000), at_slice: est([60, 0, 0], 15500) });
    await flush();
    expect($("poseReadout").textContent).toContain("from your slice (4h 24m as sliced)");
    expect($("poseSum").textContent).toEndWith(formatDuration(15840 + 20000 - 15500));
  });

  test("Lay a face down turns that face to the bed", async () => {
    $("poseFace").click();
    expect($("poseFace").getAttribute("aria-pressed")).toBe("true");
    host.picking?.({ point: [0, 0, 0], normal: [0, 1, 0] });            // the back face; the engine has no answer
    expect(host.picking).toBeNull();
    await flush();
    expect(host.p.print_turn).toEqual([-90, 0, 0]);                        // the back on the bed: on its back
  });

  test("Lay a face down takes the engine's flat-area turn, and the tap's normal when it fails", async () => {
    host.faceReply = { turn: [-88.2, 1.5, 0], normal: [0, 0.99, 0.03], faces: 40, area_mm2: 12 };
    $("poseFace").click();
    host.picking?.({ point: [0, 0, 0], normal: [0, 1, 0] });
    await flush();
    expect(host.p.print_turn).toEqual([-88.2, 1.5, 0]);
    host.faceFails = true;
    $("poseFace").click();
    host.picking?.({ point: [0, 0, 0], normal: [0, 0, 1] });             // the top down: upside down
    await flush();
    expect(host.p.print_turn).toEqual([180, 0, 0]);
    expect(host.toasts.at(-1)).toContain("using the tapped triangle");
  });
});
