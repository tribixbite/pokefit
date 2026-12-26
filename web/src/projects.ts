/**
 * Saved projects: every figure opened in this browser is kept, with its fit, so it reopens as it was left (the
 * "Recent" list). The model file is stored once per content (SHA-256 key) and shared by every project made from
 * it; a project holds the file's key and the settings that differ from the defaults, the same subset a share link
 * carries (share.ts `sharedParams`: paint, pockets, colours, limbs, print pose, Simplify; the printer's slot map and
 * presets stay out). Reopening goes through `load()` with those settings, like a share link.
 *
 * Storage is the browser's IndexedDB (nothing leaves the device). `Projects` holds the logic over a small
 * `ProjectBackend` interface so it is tested with an in-memory backend (bun has no IndexedDB).
 */
import type { Params } from "./types";

/** One saved project (no file bytes: those are in the file store under `fileKey`). */
export interface ProjectMeta {
  id: string;
  /** Shown name: the file's name. */
  name: string;
  /** The model file's name, as opened. */
  file: string;
  /** Content key of the model file (SHA-256 hex, or a name/size key where hashing is unavailable). */
  fileKey: string;
  bytes: number;
  /** Settings that differ from the defaults (share.ts `sharedParams`). */
  params: Partial<Params>;
  /** Where the model came from when it was opened from a link, else null. */
  url: string | null;
  created: number;
  saved: number;
}

/** Where projects and files live: IndexedDB in the page, a Map in tests. */
export interface ProjectBackend {
  listMeta(): Promise<ProjectMeta[]>;
  putMeta(meta: ProjectMeta): Promise<void>;
  deleteMeta(id: string): Promise<void>;
  getFile(key: string): Promise<Blob | null>;
  putFile(key: string, blob: Blob): Promise<void>;
  deleteFile(key: string): Promise<void>;
}

/** Most projects kept; the least recently saved go first. */
export const MAX_PROJECTS = 24;
/** Files larger than this are not stored (IndexedDB holds them, but a few would fill a phone's quota). */
export const MAX_FILE_BYTES = 120 * 1024 * 1024;

/** Content key of a file: SHA-256 hex where the browser offers it (secure pages), else name + size + date. */
export async function fileKey(file: Blob & { name?: string; lastModified?: number }): Promise<string> {
  const subtle = globalThis.crypto?.subtle;
  if (subtle) {
    const digest = new Uint8Array(await subtle.digest("SHA-256", await file.arrayBuffer()));
    return "sha256:" + Array.from(digest, (b) => b.toString(16).padStart(2, "0")).join("");
  }
  return `name:${file.name ?? ""}:${file.size}:${file.lastModified ?? 0}`;
}

/** A new random project id. */
function newId(): string {
  return globalThis.crypto?.randomUUID?.() ?? `p${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
}

/** Projects to drop so at most `max` remain: the least recently saved first. */
export function evictions(list: ProjectMeta[], max: number): ProjectMeta[] {
  if (list.length <= max) return [];
  return [...list].sort((a, b) => a.saved - b.saved).slice(0, list.length - max);
}

/** File keys no project in `list` refers to any more, among `candidates`. */
export function orphanFiles(candidates: string[], list: ProjectMeta[]): string[] {
  const used = new Set(list.map((p) => p.fileKey));
  return [...new Set(candidates)].filter((k) => !used.has(k));
}

/** "just now", "5 min ago", "3 h ago", "yesterday", or the date. */
export function savedAgo(saved: number, now: number = Date.now()): string {
  const s = Math.max(0, (now - saved) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  if (s < 2 * 86400) return "yesterday";
  return new Date(saved).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

/** File size as "850 KB" / "12.3 MB". */
export function sizeText(bytes: number): string {
  return bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** Saved projects over a backend: open (record a new project), save its settings, list, reopen, delete. */
export class Projects {
  /** The project of the figure open now, or null (a figure opened from a local path, or storage refused it). */
  current: string | null = null;
  /** JSON of the settings last written for `current` (a save with the same settings writes nothing). */
  private lastSaved = "";

  constructor(private readonly backend: ProjectBackend, private readonly max = MAX_PROJECTS) {}

  /** Every project, most recently saved first. */
  async list(): Promise<ProjectMeta[]> {
    return (await this.backend.listMeta()).sort((a, b) => b.saved - a.saved);
  }

  /**
   * A figure was opened from `file`: record it as a new project (or continue `reopened`, the saved project it was
   * opened from) and make it current. Returns its id, or null when the file is too large to keep.
   */
  async opened(file: File, params: Partial<Params>, opts: { url?: string | null; reopened?: string | null } = {}
  ): Promise<string | null> {
    this.current = null;
    this.lastSaved = "";
    if (file.size > MAX_FILE_BYTES) return null;
    const now = Date.now();
    if (opts.reopened) {
      const meta = (await this.backend.listMeta()).find((p) => p.id === opts.reopened);
      if (meta) {
        this.current = meta.id;
        this.lastSaved = JSON.stringify(meta.params);
        await this.backend.putMeta({ ...meta, saved: now });
        return meta.id;
      }
    }
    const key = await fileKey(file);
    if (!(await this.backend.getFile(key))) await this.backend.putFile(key, file);
    const meta: ProjectMeta = { id: newId(), name: file.name, file: file.name, fileKey: key, bytes: file.size,
      params, url: opts.url ?? null, created: now, saved: now };
    await this.backend.putMeta(meta);
    this.current = meta.id;
    this.lastSaved = JSON.stringify(params);
    await this.prune();
    return meta.id;
  }

  /** Save the current project's settings; true when anything was written. */
  async save(params: Partial<Params>): Promise<boolean> {
    if (!this.current) return false;
    const json = JSON.stringify(params);
    if (json === this.lastSaved) return false;
    const meta = (await this.backend.listMeta()).find((p) => p.id === this.current);
    if (!meta) {                       // deleted (in another tab, or from the list) while open
      this.current = null;
      return false;
    }
    await this.backend.putMeta({ ...meta, params, saved: Date.now() });
    this.lastSaved = json;
    return true;
  }

  /** A project's model file and settings, to reopen it; null when it is gone. */
  async get(id: string): Promise<{ meta: ProjectMeta; file: File } | null> {
    const meta = (await this.backend.listMeta()).find((p) => p.id === id);
    if (!meta) return null;
    const blob = await this.backend.getFile(meta.fileKey);
    if (!blob) return null;
    return { meta, file: new File([blob], meta.file) };
  }

  /** Rename a project. */
  async rename(id: string, name: string): Promise<void> {
    const meta = (await this.backend.listMeta()).find((p) => p.id === id);
    if (meta && name.trim()) await this.backend.putMeta({ ...meta, name: name.trim() });
  }

  /** Delete a project, and its file when no other project uses it. */
  async remove(id: string): Promise<void> {
    const all = await this.backend.listMeta();
    const meta = all.find((p) => p.id === id);
    if (!meta) return;
    await this.backend.deleteMeta(id);
    if (this.current === id) this.current = null;
    for (const k of orphanFiles([meta.fileKey], all.filter((p) => p.id !== id))) await this.backend.deleteFile(k);
  }

  /** Keep at most `max` projects (never the current one), and drop files left without a project. */
  private async prune(): Promise<void> {
    const all = await this.backend.listMeta();
    const drop = evictions(all.filter((p) => p.id !== this.current), this.max - 1);
    if (!drop.length) return;
    for (const p of drop) await this.backend.deleteMeta(p.id);
    const kept = all.filter((p) => !drop.includes(p));
    for (const k of orphanFiles(drop.map((p) => p.fileKey), kept)) await this.backend.deleteFile(k);
  }
}

/** Test and fallback backend: everything in memory. */
export class MemoryBackend implements ProjectBackend {
  readonly metas = new Map<string, ProjectMeta>();
  readonly files = new Map<string, Blob>();
  async listMeta(): Promise<ProjectMeta[]> { return [...this.metas.values()].map((m) => ({ ...m })); }
  async putMeta(meta: ProjectMeta): Promise<void> { this.metas.set(meta.id, { ...meta }); }
  async deleteMeta(id: string): Promise<void> { this.metas.delete(id); }
  async getFile(key: string): Promise<Blob | null> { return this.files.get(key) ?? null; }
  async putFile(key: string, blob: Blob): Promise<void> { this.files.set(key, blob); }
  async deleteFile(key: string): Promise<void> { this.files.delete(key); }
}

const DB_NAME = "pokefit";
const DB_VERSION = 1;
const META = "projects";
const FILES = "files";

/** A request as a promise. */
function done<T>(req: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error ?? new Error("IndexedDB request failed"));
  });
}

/** The page's backend: IndexedDB database "pokefit" with stores "projects" (by id) and "files" (by key). */
export class IdbBackend implements ProjectBackend {
  private db: Promise<IDBDatabase> | null = null;

  private open(): Promise<IDBDatabase> {
    this.db ??= new Promise((resolve, reject) => {
      const req = indexedDB.open(DB_NAME, DB_VERSION);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(META)) db.createObjectStore(META, { keyPath: "id" });
        if (!db.objectStoreNames.contains(FILES)) db.createObjectStore(FILES);
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error ?? new Error("IndexedDB is not available"));
      req.onblocked = () => reject(new Error("IndexedDB is blocked by another tab"));
    });
    return this.db;
  }

  private async store(name: string, mode: IDBTransactionMode): Promise<IDBObjectStore> {
    return (await this.open()).transaction(name, mode).objectStore(name);
  }

  async listMeta(): Promise<ProjectMeta[]> { return done((await this.store(META, "readonly")).getAll()); }
  async putMeta(meta: ProjectMeta): Promise<void> { await done((await this.store(META, "readwrite")).put(meta)); }
  async deleteMeta(id: string): Promise<void> { await done((await this.store(META, "readwrite")).delete(id)); }
  async getFile(key: string): Promise<Blob | null> {
    return (await done((await this.store(FILES, "readonly")).get(key)) as Blob | undefined) ?? null;
  }
  async putFile(key: string, blob: Blob): Promise<void> { await done((await this.store(FILES, "readwrite")).put(blob, key)); }
  async deleteFile(key: string): Promise<void> { await done((await this.store(FILES, "readwrite")).delete(key)); }
}

/** The backend for this page: IndexedDB, or null where the browser has none (or blocks site data). */
export function browserBackend(): ProjectBackend | null {
  try {
    return typeof indexedDB === "undefined" ? null : new IdbBackend();
  } catch {
    return null;
  }
}
