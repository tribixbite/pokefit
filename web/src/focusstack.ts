/**
 * Views that frame the figure (the paint dock, the bed view) save the camera when they begin and put it back when
 * they end. They overlap and can end in any order: this keeps them as one stack (oldest first), so the camera from
 * before the first one comes back when the last one ends, and an older view ending under a newer one does not
 * throw the newer one's camera away.
 */
export interface FocusCamera<V> {
  /** Save the camera, and (`move`) frame the figure: returns the saved camera. */
  focus(move: boolean): V;
  /** Put a saved camera back. */
  restore(saved: V): void;
}

export class FocusStack<V> {
  private stack: { tag: string; saved: V }[] = [];

  constructor(private camera: FocusCamera<V>) {}

  /** The views now framing the figure, oldest first. */
  get tags(): string[] {
    return this.stack.map((f) => f.tag);
  }

  /** `tag` begins: the camera is saved and (`move`) the figure framed. Already active: only framed again. */
  enter(tag: string, move = true): void {
    if (this.stack.some((f) => f.tag === tag)) {
      if (move) this.camera.focus(true);
      return;
    }
    this.stack.push({ tag, saved: this.camera.focus(move) });
  }

  /**
   * `tag` ends. The newest view ending puts back the camera from before it (the figure is where it was then). An
   * older one ending under a newer one hands its saved camera on when it was the first (that one is what the last
   * view to end must restore), and the figure, which may have moved (the bed view ending puts it back in the ball),
   * is framed again for the views still open.
   */
  leave(tag: string): void {
    const i = this.stack.findIndex((f) => f.tag === tag);
    if (i < 0) return;
    const [ended] = this.stack.splice(i, 1);
    if (i === this.stack.length) {
      this.camera.restore(ended.saved);
      return;
    }
    if (i === 0) this.stack[0].saved = ended.saved;
    this.camera.focus(true);
  }
}
