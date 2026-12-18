/** "Lies on the bed" helpers (printpose.ts), the bed view's turn matrix (scene.ts) and the latest-wins queue. */
import { describe, expect, test } from "bun:test";
import { LatestOnly } from "./latest";
import { anchoredSeconds, normalTurn, readoutText, savingText, signedDuration, snapAngle, turnForFace, turnForUp, wrapAngle } from "./printpose";
import { turnMatrix } from "./scene";
import type { PoseEstimate, SavingOption } from "./types";

/** The figure direction a turn puts straight up: row 2 of Rz·Ry·Rx (printpose.up_of). */
function upOf(turn: number[]): number[] {
  const e = turnMatrix(turn).elements;            // column-major
  return [e[2], e[6], e[10]];
}

const angle = (a: number[], b: number[]): number => {
  const dot = a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  return (Math.acos(Math.max(-1, Math.min(1, dot / (Math.hypot(...a) * Math.hypot(...b))))) * 180) / Math.PI;
};

describe("turn maths", () => {
  test("angles wrap into (-180, 180] like the engine's normal_turn", () => {
    expect(wrapAngle(200)).toBe(-160);
    expect(wrapAngle(-180)).toBe(180);
    expect(wrapAngle(540)).toBe(180);
    expect(wrapAngle(-0.01)).toBe(0);
    expect(Object.is(wrapAngle(-0.01), -0)).toBe(false);
    expect(wrapAngle(10.06)).toBe(10.1);
    expect(wrapAngle(Number.NaN)).toBe(0);
    expect(normalTurn([60, 0])).toEqual([60, 0, 0]);
  });

  test("sliders snap to 45 degrees within 3", () => {
    expect(snapAngle(88)).toBe(90);
    expect(snapAngle(-47)).toBe(-45);
    expect(snapAngle(80)).toBe(80);
  });

  test("the matrix is Rz . Ry . Rx: + about X puts the back up, + about Y the left side", () => {
    const m = turnMatrix([90, 0, 0]).elements;
    // R @ (0, 1, 0) = column 1.
    expect([m[4], m[5], m[6]].map((v) => Math.round(v * 1e9) / 1e9 + 0)).toEqual([0, 0, 1]);
    const y = turnMatrix([0, 90, 0]).elements;
    expect([-y[0], -y[1], -y[2]].map((v) => Math.round(v * 1e9) / 1e9 + 0)).toEqual([0, 0, 1]);
    // rz spins on the bed: up does not move.
    expect(angle(upOf([30, 40, 50]), upOf([30, 40, 0]))).toBeLessThan(1e-6);
  });

  test("turnForUp round-trips through the matrix", () => {
    let seed = 7;
    const rnd = (): number => { seed = (seed * 16807) % 2147483647; return seed / 2147483647 * 2 - 1; };
    const ups = [[1, 0, 0], [-1, 0, 0], [0, 0, -1], [0, 1e-9, -1]];
    for (let i = 0; i < 200; i++) ups.push([rnd(), rnd(), rnd()]);
    for (const u of ups) {
      if (Math.hypot(u[0], u[1], u[2]) < 1e-6) continue;
      const t = turnForUp(u, 25);
      expect(t[2]).toBe(25);
      expect(angle(upOf(t), u)).toBeLessThan(0.15);
    }
    expect(turnForUp([0, 0, 1])).toEqual([0, 0, 0]);
  });

  test("a face laid down points its normal at the bed", () => {
    const n = [0.3, -0.5, 0.8];
    expect(angle(upOf(turnForFace(n)), n.map((v) => -v))).toBeLessThan(0.15);
    expect(turnForFace([0, 0, -1])).toEqual([0, 0, 0]);          // the underside: upright
  });
});

const est = (o: Partial<PoseEstimate>): PoseEstimate => ({
  turn: [0, 0, 0], seconds: 0, model_s: 0, change_s: 0, switch_s: 0, reload_s: 0, support_s: 0, changes: 0,
  switches: 0, reloads: 0, layers: 0, purge_g: 0, height_mm: 0, support_mm2: 0, support_mm3: 0, bed_mm2: 0,
  floating: 0, gaps: false, nozzle_of: [], exact: true, warnings: [], ...o,
});

describe("readout", () => {
  test("breaks the time down and compares with upright", () => {
    const e = est({ turn: [90, 0, 0], seconds: 15780, model_s: 3960, changes: 90, change_s: 9420, switches: 144,
      switch_s: 2580, reloads: 117, reload_s: 4320, layers: 166, height_mm: 33.2, support_mm2: 12 });
    const up = est({ seconds: 23640 });
    const t = readoutText(e, up);
    expect(t).toStartWith("About 4h 23m: model 1h 06m, 90 filament changes 2h 37m, 144 nozzle switches 43 min, ");
    expect(t).toContain("117 reloads 1h 12m (spools as loaded)");
    expect(t).toContain("33 mm tall, 166 layers");
    expect(t).toEndWith("Upright: 6h 34m (−2h 11m).");
    expect(readoutText(up, up)).not.toContain("Upright:");
  });

  test("totals from the user's slice: the slice's time moved by the estimated difference, reloads on top", () => {
    const sliced = est({ turn: [60, 0, 0], seconds: 15500, reload_s: 0 });           // the model said 4h 18m
    const belly = est({ turn: [90, 0, 0], seconds: 20000, reload_s: 4000 });
    // Bambu said 4h 24m (15840 s) for the sliced pose: belly down = 15840 + (16000 - 15500) + 4000.
    expect(anchoredSeconds(belly, sliced, 15840)).toBe(20340);
    expect(anchoredSeconds(sliced, sliced, 15840)).toBe(15840);
    const anchor = { slice: { turn: [60, 0, 0] as [number, number, number], seconds: 15840 }, atSlice: sliced };
    expect(readoutText(sliced, null, anchor)).toStartWith("About 4h 24m (your slice):");
    expect(readoutText(belly, est({ seconds: 25000 }), anchor))
      .toStartWith("About 5h 39m from your slice (4h 24m as sliced):");
    expect(readoutText(belly, est({ seconds: 25000 }), anchor)).toContain("Upright: 7h 02m (−1h 23m)");
  });

  test("signed durations and saving rows", () => {
    expect(signedDuration(-7860)).toBe("−2h 11m");
    expect(signedDuration(300)).toBe("+5 min");
    expect(signedDuration(10)).toBe("±0");
    const o = { saves_s: 2460, seconds: 15120 } as SavingOption;
    expect(savingText(o)).toBe("saves 41 min → 4h 12m");
  });
});

describe("LatestOnly", () => {
  test("a burst runs only its last item; the replaced ones are dropped", () => {
    const ran: number[] = [];
    const dropped: number[] = [];
    let tick: (() => void) | null = null;
    const q = new LatestOnly<number>((n) => ran.push(n), (n) => dropped.push(n), (fn) => { tick = fn; });
    q.push(1);
    q.push(2);
    q.push(3);
    expect(q.pending).toBe(true);
    (tick as unknown as () => void)();
    expect(ran).toEqual([3]);
    expect(dropped).toEqual([1, 2]);
    expect(q.pending).toBe(false);
    q.push(4);
    (tick as unknown as () => void)();
    expect(ran).toEqual([3, 4]);
  });
});
