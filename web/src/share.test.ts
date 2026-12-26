import { describe, expect, test } from "bun:test";
import { deflateSync, strToU8 } from "fflate";
import {
  applicableParams, decodeFit, encodeFit, hashToken, SHARE_FORMAT, sharedParams, shareUrl,
} from "./share";
import type { Params } from "./types";

/** A Params-shaped object with the fields these tests touch (the rest are irrelevant to the encoder). */
const defaults = {
  ball_scale: 0.6, steel: "D20", magnets: 2, pockets: null, pocket_diameter: 4.18, paint: null, simplify: null,
  limbs: null, strengthen_at: null, rotate_z: 0, slot: null, filament_map: null, nozzles: null, process: null,
  settings_source: "reference", colours: null,
} as unknown as Params;

describe("share links", () => {
  test("only changed, shareable settings go in", () => {
    const p = { ...defaults, magnets: 3, rotate_z: 90, slot: 4, filament_map: { "1": 2 }, settings_source: "project" } as unknown as Params;
    expect(sharedParams(p, defaults)).toEqual({ magnets: 3, rotate_z: 90, pockets: null });
  });

  test("paint carries the Simplify it was made on, numbers rounded", () => {
    const paint = [{ part: 0, face: 12, filament: 2, mode: "wand", angle: 30, radius: 0.1234567 }];
    const p = { ...defaults, paint } as unknown as Params;
    const out = sharedParams(p, defaults);
    expect(out.simplify).toBeNull();
    expect("simplify" in out).toBe(true);
    expect(out.paint?.[0].radius).toBe(0.1235);
  });

  test("round trip through a URL", () => {
    const params = {
      magnets: 3, pocket_diameter: 6.35, rotate_z: 45,
      paint: [{ part: 0, face: 7, filament: 3, mode: "brush", angle: 30, radius: 0.8, path: [8, 9, 10] }],
      simplify: 120000,
    } as unknown as Partial<Params>;
    const model = "https://raw.githubusercontent.com/someone/figures/main/Pikachu.3mf";
    const url = shareUrl("https://pokefit.party/", { url: model, params });
    const u = new URL(url);
    expect(u.searchParams.get("url")).toBe(model);
    const token = hashToken(u.hash);
    expect(token).not.toBeNull();
    expect(decodeFit(token!)).toEqual({ url: null, params });
  });

  test("a token alone can carry the model URL", () => {
    const fit = { url: "https://example.com/a.stl", params: { magnets: 1 } as Partial<Params> };
    expect(decodeFit(encodeFit(fit))).toEqual(fit);
    // Only http(s) model URLs are believed.
    const bad = encodeFit({ url: "javascript:alert(1)", params: {} });
    expect(decodeFit(bad).url).toBeNull();
  });

  test("the dictionary keeps a short fit short", () => {
    const token = encodeFit({ url: null, params: { magnets: 3, ball_scale: 0.5, steel: "D15" } as Partial<Params> });
    expect(token.length).toBeLessThan(60);
  });

  test("bad tokens fail with a message, never throw garbage", () => {
    expect(() => decodeFit("!!!")).toThrow();
    expect(() => decodeFit("")).toThrow();
    const future = new Uint8Array([SHARE_FORMAT + 1, 1, 2, 3]);
    expect(() => decodeFit(btoa(String.fromCharCode(...future)).replace(/=+$/, ""))).toThrow(/newer or unknown/);
    // Valid deflate of something that is not a fit.
    const raw = deflateSync(strToU8("[1,2]"));
    const wrong = new Uint8Array([SHARE_FORMAT, ...raw]);
    const t = btoa(String.fromCharCode(...wrong)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    expect(() => decodeFit(t)).toThrow(/holds no fit/);
    // Cut short while copying.
    const good = encodeFit({ url: null, params: { magnets: 3 } as Partial<Params> });
    expect(() => decodeFit(good.slice(0, good.length - 6))).toThrow();
  });

  test("decoded settings are filtered to known, shareable names", () => {
    const shared = { magnets: 1, slot: 3, nonsense: 5 } as unknown as Partial<Params>;
    expect(applicableParams(shared, defaults)).toEqual({ magnets: 1 });
  });

  test("hash token is found among other hash keys", () => {
    expect(hashToken("#fit=abc_-1")).toBe("abc_-1");
    expect(hashToken("#about&fit=xyz")).toBe("xyz");
    expect(hashToken("#about")).toBeNull();
  });
});
