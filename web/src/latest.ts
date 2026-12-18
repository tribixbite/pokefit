/**
 * Latest-wins queue for calls that only matter while they are the newest (pose estimates while a slider moves).
 *
 * The browser engine runs Python synchronously inside the worker, so a call cannot be interrupted: requests that
 * arrive while one runs queue up as messages. `push` keeps only the newest waiting item; an item it replaces is
 * handed to `drop` (the worker answers it with an empty result so its promise settles). The waiting item runs on the
 * next `schedule` tick, after the messages already queued have been seen, so a burst collapses to its last item.
 */
export class LatestOnly<T> {
  private waiting: T | null = null;
  private scheduled = false;

  constructor(
    private readonly run: (item: T) => void,
    private readonly drop: (item: T) => void,
    private readonly schedule: (fn: () => void) => void = (fn) => { setTimeout(fn, 0); },
  ) {}

  /** Queue `item` as the newest; a still-waiting older item is dropped. */
  push(item: T): void {
    if (this.waiting !== null) this.drop(this.waiting);
    this.waiting = item;
    if (!this.scheduled) {
      this.scheduled = true;
      this.schedule(() => this.flush());
    }
  }

  /** True while an item waits to run. */
  get pending(): boolean {
    return this.waiting !== null;
  }

  private flush(): void {
    this.scheduled = false;
    const item = this.waiting;
    this.waiting = null;
    if (item !== null) this.run(item);
  }
}
