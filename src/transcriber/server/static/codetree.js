/* Rearranging codes by dragging them, shared by the codebook and the coding view.
   The component it is mixed into provides `codes` (in tree order), `moveCode(id, body)` and `mergeCode(id, into)`
   (both return true when the change was made), and `focusCode(id)`. */
(function () {
  "use strict";

  window.Transcriber.codeTree = () => ({
    dragged: null, over: null, choice: null,

    within(code, parent) { return parent.path.every((name, i) => code.path[i] === name); },  // itself or below
    siblings(parentId, except) { return this.codes.filter((c) => c.parent_id === parentId && c.id !== except); },
    // Shows where a dragged code would land.
    dragClass(c) {
      const over = this.over && this.over.id === c.id ? "drop-" + this.over.zone : "";
      return [this.dragged === c.id ? "dragging" : "", over,
              over === "drop-below" && this.siblings(c.id, this.dragged).length ? "inside" : ""].join(" ");
    },

    dragStart(c, event) {
      this.dragged = c.id;
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", c.name);  // Firefox needs data to start a drag
    },
    dragOver(c, event) {
      const source = this.codes.find((o) => o.id === this.dragged);
      if (!source || this.within(c, source)) { this.over = null; return; }  // not onto itself or its subcodes
      event.preventDefault();
      const box = event.currentTarget.getBoundingClientRect();
      const at = (event.clientY - box.top) / box.height;
      this.over = { id: c.id, zone: at < 0.28 ? "above" : at > 0.72 ? "below" : "on" };
    },
    dragLeave(c, event) {
      if (this.over && this.over.id === c.id && !event.currentTarget.contains(event.relatedTarget)) this.over = null;
    },
    dragEnd() { this.dragged = null; this.over = null; },
    // Above or below a code reorders; onto it offers nesting or merging.
    drop(target) {
      const source = this.codes.find((c) => c.id === this.dragged);
      const zone = this.over && this.over.id === target.id ? this.over.zone : null;
      this.dragEnd();
      if (!source || !zone) return;
      if (zone === "on") { this.choice = { source, target }; return; }
      const children = this.siblings(target.id, source.id);
      if (zone === "above") this.put(source, target.parent_id, target.id);
      // Just under a code that has subcodes, the line is where its first subcode would be.
      else if (children.length) this.put(source, target.id, children[0].id);
      else {
        const level = this.siblings(target.parent_id, source.id);
        const next = level[level.findIndex((c) => c.id === target.id) + 1];
        this.put(source, target.parent_id, next ? next.id : null);
      }
    },
    async put(code, parentId, before) {
      if (await this.moveCode(code.id, { parent_id: parentId, before })) this.$nextTick(() => this.focusCode(code.id));
    },
    nest() {
      const { source, target } = this.choice;
      this.choice = null;
      this.put(source, target.id, null);
    },
    async mergeDropped() {
      const { source, target } = this.choice;
      this.choice = null;
      await this.mergeCode(source.id, target.id);
    },

    // The same moves from the keyboard.
    shift(c, step) {
      const level = this.siblings(c.parent_id);
      const i = level.findIndex((o) => o.id === c.id), to = i + step;
      if (to < 0 || to >= level.length) return;
      const before = step < 0 ? level[to].id : level[to + 1] ? level[to + 1].id : null;
      this.put(c, c.parent_id, before);
    },
    indent(c) {
      const level = this.siblings(c.parent_id);
      const previous = level[level.findIndex((o) => o.id === c.id) - 1];
      if (previous) this.put(c, previous.id, null);
    },
    outdent(c) {
      const parent = this.codes.find((o) => o.id === c.parent_id);
      if (!parent) return;
      const level = this.siblings(parent.parent_id);
      const next = level[level.findIndex((o) => o.id === parent.id) + 1];
      this.put(c, parent.parent_id, next ? next.id : null);
    },
  });
})();
