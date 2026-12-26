import { describe, expect, test } from "bun:test";
import { MemoryBackend, Projects, evictions, fileKey, orphanFiles, savedAgo, sizeText, type ProjectMeta } from "./projects";
import type { Params } from "./types";

const file = (name: string, body: string): File => new File([body], name);
const params = (o: Record<string, unknown>): Partial<Params> => o as Partial<Params>;

describe("projects", () => {
  test("a file is stored once by content; each opening is a project", async () => {
    const be = new MemoryBackend();
    const pr = new Projects(be);
    const a = await pr.opened(file("eevee.3mf", "EEVEE"), params({ magnets: 2 }));
    const b = await pr.opened(file("eevee copy.3mf", "EEVEE"), params({ magnets: 3 }));
    expect(a).not.toBeNull();
    expect(b).not.toBe(a);
    expect(be.files.size).toBe(1);
    const list = await pr.list();
    expect(list.map((p) => p.name).sort()).toEqual(["eevee copy.3mf", "eevee.3mf"]);
    expect(pr.current).toBe(b);
  });

  test("save writes only changes, and reopening returns file and settings", async () => {
    const be = new MemoryBackend();
    const pr = new Projects(be);
    const id = (await pr.opened(file("pika.stl", "PIKA"), params({ magnets: 2 })))!;
    expect(await pr.save(params({ magnets: 2 }))).toBe(false);
    expect(await pr.save(params({ magnets: 2, paint: [{ part: 0, face: 3, filament: 2, mode: "wand" }] }))).toBe(true);
    const got = (await pr.get(id))!;
    expect(got.file.name).toBe("pika.stl");
    expect(await got.file.text()).toBe("PIKA");
    expect((got.meta.params.paint as unknown[]).length).toBe(1);
  });

  test("reopening a saved project continues it instead of making another", async () => {
    const be = new MemoryBackend();
    const pr = new Projects(be);
    const id = (await pr.opened(file("mew.3mf", "MEW"), params({ magnets: 1 })))!;
    const again = await pr.opened(file("mew.3mf", "MEW"), params({ magnets: 1 }), { reopened: id });
    expect(again).toBe(id);
    expect((await pr.list()).length).toBe(1);
    expect(await pr.save(params({ magnets: 1 }))).toBe(false);
  });

  test("deleting removes the file only when no other project uses it", async () => {
    const be = new MemoryBackend();
    const pr = new Projects(be);
    const a = (await pr.opened(file("a.3mf", "SAME"), params({})))!;
    const b = (await pr.opened(file("b.3mf", "SAME"), params({})))!;
    await pr.remove(a);
    expect(be.files.size).toBe(1);
    await pr.remove(b);
    expect(be.files.size).toBe(0);
    expect(pr.current).toBeNull();
    expect(await pr.save(params({ magnets: 3 }))).toBe(false);
  });

  test("the oldest projects go past the limit, never the current one, with their files", async () => {
    const be = new MemoryBackend();
    const pr = new Projects(be, 3);
    for (let i = 0; i < 5; i++) {
      await pr.opened(file(`f${i}.3mf`, `BODY${i}`), params({}));
      await new Promise((r) => setTimeout(r, 2));
    }
    const names = (await pr.list()).map((p) => p.name);
    expect(names).toEqual(["f4.3mf", "f3.3mf", "f2.3mf"]);
    expect(be.files.size).toBe(3);
  });

  test("too large a file is not kept", async () => {
    const pr = new Projects(new MemoryBackend());
    const big = file("big.3mf", "x");
    Object.defineProperty(big, "size", { value: 500 * 1024 * 1024 });
    expect(await pr.opened(big, params({}))).toBeNull();
    expect(pr.current).toBeNull();
  });

  test("a project deleted while open stops saving", async () => {
    const be = new MemoryBackend();
    const pr = new Projects(be);
    const id = (await pr.opened(file("a.3mf", "A"), params({})))!;
    be.metas.delete(id);
    expect(await pr.save(params({ magnets: 3 }))).toBe(false);
    expect(pr.current).toBeNull();
  });

  test("helpers", async () => {
    expect(await fileKey(file("x", "abc"))).toBe(
      "sha256:ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    const m = (id: string, saved: number, fileKey = id): ProjectMeta =>
      ({ id, name: id, file: id, fileKey, bytes: 1, params: {}, url: null, created: saved, saved });
    expect(evictions([m("a", 3), m("b", 1), m("c", 2)], 2).map((p) => p.id)).toEqual(["b"]);
    expect(orphanFiles(["k1", "k2"], [m("a", 1, "k2")])).toEqual(["k1"]);
    const now = Date.UTC(2026, 11, 26, 12);
    expect(savedAgo(now - 10_000, now)).toBe("just now");
    expect(savedAgo(now - 5 * 60_000, now)).toBe("5 min ago");
    expect(savedAgo(now - 3 * 3600_000, now)).toBe("3 h ago");
    expect(savedAgo(now - 30 * 3600_000, now)).toBe("yesterday");
    expect(sizeText(850 * 1024)).toBe("850 KB");
    expect(sizeText(12.34 * 1024 * 1024)).toBe("12.3 MB");
  });
});
