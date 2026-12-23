/* The codebook page: a tree of codes on the left, the chosen code or set on the right. */
(function () {
  "use strict";
  document.addEventListener("alpine:init", () => {
    const { api, toast } = window.Transcriber;
    const COLOR_NAMES = ["Coral", "Teal", "Purple", "Blue", "Pink", "Green", "Brown", "Slate"];

    // Update list items in place, so a field being typed in is not overwritten when another is saved.
    function reconcile(current, incoming) {
      const known = new Map(current.map((i) => [i.id, i]));
      return incoming.map((i) => (known.has(i.id) ? Object.assign(known.get(i.id), i) : i));
    }

    Alpine.data("codebook", (pid) => {
      const url = "/api/projects/" + pid;
      return {
        codes: [], sets: [], palette: [], others: [], selected: null, loading: true, adding: null, preview: null,
        dragged: null, over: null, choice: null,
        fields: [
          { key: "definition", label: "Definition", hint: "What this code is about" },
          { key: "include_when", label: "Include when", hint: "When a passage belongs here" },
          { key: "exclude_when", label: "Exclude when", hint: "When it does not, and which code to use instead" },
          { key: "example", label: "Example", hint: "A quotation that shows it well" },
          { key: "memo", label: "Memo", hint: "Your own notes about this code" },
        ],

        get code() { return this.codes.find((c) => c.id === this.selected) || null; },
        get set() { return this.sets.find((s) => s.id === this.selected) || null; },
        get parentColor() {
          const p = this.code && this.codes.find((c) => c.id === this.code.parent_id);
          return p ? p.shown_color : "transparent";
        },
        async load() {
          try { this.apply(await api("GET", url + "/codebook")); } catch (e) { toast(e.message); }
          this.loading = false;
        },
        apply(d) {
          this.codes = reconcile(this.codes, d.codes);
          this.sets = reconcile(this.sets, d.sets);
          this.palette = d.palette;
          this.others = d.others;
          if (this.selected && !this.code && !this.set) this.selected = null;
          if (!this.selected && this.codes.length) this.selected = this.codes[0].id;
          // the code count in the sidebar
          document.querySelectorAll('a[href="/projects/' + pid + '/codebook"] .count').forEach((el) => { el.textContent = this.codes.length; });
        },
        // Send one change and show the result. Returns the reply, or null if it failed.
        async send(method, path, body) {
          try {
            const d = await api(method, url + path, body);
            this.apply(d);
            return d;
          } catch (e) { toast(e.message); return null; }
        },

        select(id) {
          this.selected = id;
          // In a narrow window the details sit below the list: bring them into view.
          if (window.innerWidth <= 900) this.$nextTick(() => this.$refs.detail.scrollIntoView({ block: "start" }));
        },
        colorName(i) { return COLOR_NAMES[i] || "Color " + (i + 1); },
        byline(c) {
          const added = c.created_by ? "Added by " + c.created_by : "";
          return c.updated_by && c.updated_by !== c.created_by ? added + " · last changed by " + c.updated_by : added;
        },

        // ---- codes ----
        openNew(parent) {
          this.adding = { name: "", parent: parent || "" };
          setTimeout(() => document.getElementById("new-code-name").focus(), 40);
        },
        async create() {
          const d = await this.send("POST", "/codes", { name: this.adding.name, parent_id: this.adding.parent || null });
          if (d) { this.selected = d.result; this.adding = null; }
        },
        async save(key, el) {
          const c = this.code;
          if (!c || el.value === c[key]) return;
          if (!await this.send("PATCH", "/codes/" + c.id, { [key]: el.value })) el.value = c[key];
        },
        setColor(color) { this.send("PATCH", "/codes/" + this.code.id, { color }); },
        remove() {
          const c = this.code;
          const subs = this.codes.filter((o) => o.parent_id === c.id).length;
          const note = subs ? "\n\nIts " + subs + (subs === 1 ? " subcode moves" : " subcodes move") + " up a level." : "";
          const used = c.uses ? "\n\n" + c.uses + (c.uses === 1 ? " coded passage loses" : " coded passages lose") + " this code." : "";
          if (confirm('Delete the code "' + c.name + '"?' + used + note + "\n\nThis cannot be undone.")) this.send("DELETE", "/codes/" + c.id);
        },

        // ---- dragging: above or below a code reorders, onto it offers nesting or merging ----
        within(code, parent) { return parent.path.every((name, i) => code.path[i] === name); },  // itself or below
        siblings(parentId, except) { return this.codes.filter((c) => c.parent_id === parentId && c.id !== except); },
        rowClass(c) {
          const over = this.over && this.over.id === c.id ? "drop-" + this.over.zone : "";
          return [this.selected === c.id ? "on" : "", c.depth === 0 ? "top" : "", this.dragged === c.id ? "dragging" : "",
                  over, over === "drop-below" && this.siblings(c.id, this.dragged).length ? "inside" : ""].join(" ");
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
          const d = await this.send("PATCH", "/codes/" + code.id, { parent_id: parentId, before });
          if (d) { this.selected = code.id; this.$nextTick(() => document.getElementById("code-" + code.id).focus()); }
        },
        nest() {
          const { source, target } = this.choice;
          this.choice = null;
          this.put(source, target.id, null);
        },
        async mergeDropped() {
          const { source, target } = this.choice;
          this.choice = null;
          if (await this.send("POST", "/codes/" + source.id + "/merge", { into: target.id })) this.selected = target.id;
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

        // ---- sets ----
        async newSet() {
          let n = 1;
          while (this.sets.some((s) => s.name === "Set " + n)) n++;
          const d = await this.send("POST", "/sets", { name: "Set " + n, code_ids: [] });
          if (d) this.selected = d.result;
        },
        async saveSet(changes, el) {
          if (!await this.send("PATCH", "/sets/" + this.set.id, changes) && el) el.value = this.set.name;
        },
        toggleInSet(codeId, on) {
          const ids = this.set.code_ids.filter((i) => i !== codeId);
          this.saveSet({ code_ids: on ? [...ids, codeId] : ids });
        },
        removeSet() {
          if (confirm('Delete the set "' + this.set.name + '"? Its codes are kept.')) this.send("DELETE", "/sets/" + this.set.id);
        },

        // ---- import and copy: always preview first ----
        async pickFile(event) {
          const file = event.target.files[0];
          event.target.value = "";
          if (!file) return;
          const kind = /\.csv$/i.test(file.name) ? "csv" : "qdc";
          const run = async (apply) => {
            const r = await fetch(url + "/codebook/import?kind=" + kind + "&apply=" + (apply ? 1 : 0), { method: "POST", body: file });
            const data = await r.json().catch(() => ({}));
            if (!r.ok) throw new Error(data.detail || "The file could not be read.");
            return data;
          };
          try { this.preview = { from: "From " + file.name, report: (await run(false)).result, run }; }
          catch (e) { toast(e.message); }
        },
        async previewCopy(project) {
          const run = (apply) => api("POST", url + "/codebook/copy", { from: project.id, apply });
          try { this.preview = { from: "From the project " + project.name, report: (await run(false)).result, run }; }
          catch (e) { toast(e.message); }
        },
        summary(report) {
          const n = (count, one, many) => count + " " + (count === 1 ? one : many);
          const parts = [n(report.added.length, "new code", "new codes")];
          if (report.updated.length) parts.push(n(report.updated.length, "code", "codes") + " with empty fields to fill in");
          if (report.unchanged) parts.push(n(report.unchanged, "code", "codes") + " you already have");
          if (report.sets.length) parts.push(n(report.sets.length, "set", "sets"));
          return parts.join(", ") + ".";
        },
        async confirmImport() {
          try {
            const d = await this.preview.run(true);
            this.apply(d);
            toast("Codes imported.");
            this.preview = null;
          } catch (e) { toast(e.message); }
        },
        closeDialogs() { this.adding = null; this.preview = null; this.choice = null; },
      };
    });
  });
})();
