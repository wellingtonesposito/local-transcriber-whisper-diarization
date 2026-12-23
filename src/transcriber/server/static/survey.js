/* Coding short survey answers from the keyboard: ↑ ↓ to move, 1–9 to put a code on the answer (or on the words
   you selected), Enter to search for a code. */
(function () {
  "use strict";
  document.addEventListener("alpine:init", () => {
    const { api, toast } = window.Transcriber;

    Alpine.data("survey", (mid, pid, codedInitial) => {
      const url = "/api/media/" + mid;
      return {
        rows: [], codes: [], codings: [], loading: true, current: null, query: "", uncodedOnly: false, attrs: {},
        canUndo: false, coded: !!codedInitial, memoFor: null,
        picked: null,  // { row, from, to }: words selected inside one answer

        async load() {
          try {
            const [answers, coding] = await Promise.all([api("GET", url + "/survey"), api("GET", url + "/coding")]);
            this.rows = answers.rows;
            this.apply(coding);
          } catch (e) { toast(e.message); }
          this.loading = false;
          const at = new URLSearchParams(location.search).get("at");  // arriving from the Excerpts page
          const coding = at && this.codings.find((c) => c.id === at);
          const asked = new URLSearchParams(location.search).get("w");  // or a word, from the Search page
          const word = coding ? coding.words[0] : asked ? Number(asked) : null;
          const row = word === null ? null : this.rows.find((r) => r.words.some((w) => w.id === word));
          if (row || this.rows.length) this.current = (row || this.rows[0]).id;
          if (row) this.$nextTick(() => this.focusRow());
          document.addEventListener("selectionchange", () => this.noteSelection());
        },
        apply(d) { this.codes = d.codes; this.codings = d.codings; this.canUndo = d.can_undo; },

        // ---- what is shown ----
        get attributeNames() { return [...new Set(this.rows.flatMap((r) => Object.keys(r.attrs)))]; },
        valuesOf(name) { return [...new Set(this.rows.map((r) => r.attrs[name]).filter(Boolean))].sort(); },
        codingsOf(r) { const ids = new Set(r.words.map((w) => w.id)); return this.codings.filter((c) => c.words.some((id) => ids.has(id))); },
        partial(r, c) { return r.words.some((w) => !c.words.includes(w.id)); },
        get shown() {
          return this.rows.filter((r) => Object.entries(this.attrs).every(([k, v]) => !v || r.attrs[k] === v)
            && (!this.uncodedOnly || r.id === this.current || !this.codingsOf(r).length));
        },
        get progress() {
          if (this.loading) return "Survey question";
          const done = this.rows.filter((r) => this.codingsOf(r).length).length;
          return done + " of " + this.rows.length + " answers coded";
        },
        code(id) { return this.codes.find((c) => c.id === id); },
        label(id) { const c = this.code(id); return c ? c.path.join(" › ") : ""; },
        tint(id) { const c = this.code(id); return c ? c.color : "#878787"; },
        underline(word) {
          const c = this.codings.find((x) => x.words.includes(word));
          return c ? "text-decoration: underline " + this.tint(c.code_id) + " 3px; text-underline-offset: 5px" : "";
        },
        // Whether the next word belongs to the same coding, so the underline carries on over the space.
        runsOn(r, i) {
          const next = r.words[i + 1];
          const c = next && this.codings.find((x) => x.words.includes(r.words[i].id));
          return !!c && c.words.includes(next.id);
        },
        get found() {
          const q = this.query.trim().toLowerCase();
          return q ? this.codes.filter((c) => c.path.join(" > ").toLowerCase().includes(q.replace(/\s*[>›]\s*/g, " > "))) : this.codes;
        },
        get canCreate() {
          const q = this.query.trim().toLowerCase().replace(/\s*[>›]\s*/g, " > ");
          return !!q && !this.codes.some((c) => c.path.join(" > ").toLowerCase() === q);
        },

        // ---- coding ----
        noteSelection() {
          const s = window.getSelection();
          const word = (node) => node && (node.nodeType === 1 ? node : node.parentElement).closest(".aw");
          if (!s || s.isCollapsed) { if (document.activeElement !== this.$refs.search) this.picked = null; return; }
          const range = s.getRangeAt(0);
          const words = [...document.querySelectorAll(".answers .aw")].filter((el) => range.intersectsNode(el) && el.textContent.length);
          const a = word(s.anchorNode), rows = new Set(words.map((el) => el.closest(".answer").dataset.row));
          if (rows.size !== 1 || !words.length || !a) { this.picked = null; return; }
          this.picked = { row: Number([...rows][0]), from: Number(words[0].dataset.i), to: Number(words[words.length - 1].dataset.i) };
          this.current = this.picked.row;
        },
        get row() { return this.rows.find((r) => r.id === this.current); },
        span(r) {
          return this.picked && this.picked.row === r.id ? [this.picked.from, this.picked.to] : [0, r.words.length - 1];
        },
        // The coding with this code on exactly these words, if there is one.
        same(r, codeId) {
          const [from, to] = this.span(r);
          const ids = r.words.slice(from, to + 1).map((w) => w.id);
          return this.codingsOf(r).find((c) => c.code_id === codeId && c.words.length === ids.length && c.words.every((id, i) => id === ids[i]));
        },
        isOn(codeId) { return !!this.row && !!this.same(this.row, codeId); },
        async toggle(codeId) {
          const r = this.row;
          if (!r || !r.words.length) return;
          const there = this.same(r, codeId);
          if (there) return this.remove(there.id);
          const [from, to] = this.span(r);
          await this.change("POST", "/codings", { code_id: codeId, start_id: r.id, start_word: from, end_id: r.id, end_word: to });
          this.query = "";
          this.picked = null;
          window.getSelection().removeAllRanges();
        },
        remove(id) { return this.change("DELETE", "/codings/" + id); },
        saveMemo(id, memo) { return this.change("PATCH", "/codings/" + id, { memo }); },
        recode(id, codeId) { if (codeId) return this.change("PATCH", "/codings/" + id, { code_id: codeId }); },
        async change(method, path, body) {
          try { this.apply(await api(method, url + path, body)); }
          catch (e) { toast(e.message); }
        },
        async undo() {
          if (!this.canUndo) return;
          try { await api("POST", url + "/undo", {}); this.apply(await api("GET", url + "/coding")); }
          catch (e) { toast(e.message); }
        },
        async create() {
          const names = this.query.split(/\s*[>›]\s*/).map((s) => s.trim()).filter(Boolean);
          try {
            let parent = null;
            for (const name of names) {
              const here = this.codes.find((c) => c.parent_id === parent && c.name.toLowerCase() === name.toLowerCase());
              if (here) { parent = here.id; continue; }
              parent = (await api("POST", "/api/projects/" + pid + "/codes", { name, parent_id: parent })).result;
              this.apply(await api("GET", url + "/coding"));
            }
            this.query = "";
            if (parent) await this.toggle(parent);
            this.focusRow();
          } catch (e) { toast(e.message); }
        },
        enter() {
          const first = this.found[0];
          if (this.query.trim() && this.canCreate && !first) return this.create();
          if (first && this.query.trim()) return this.toggle(first.id).then(() => { this.$refs.search.blur(); this.focusRow(); });
        },

        // ---- moving about ----
        focusRow() {
          const el = document.getElementById("a-" + this.current);
          if (el) { el.focus({ preventScroll: true }); el.scrollIntoView({ block: "nearest" }); }
        },
        move(step) {
          const list = this.shown, i = list.findIndex((r) => r.id === this.current);
          const next = list[Math.max(0, Math.min(list.length - 1, i + step))];
          if (!next) return;
          this.picked = null; this.memoFor = null;
          this.current = next.id;
          this.$nextTick(() => this.focusRow());
        },
        key(e) {
          if (e.target.closest("input, textarea, select")) return;
          if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") { e.preventDefault(); this.undo(); return; }
          if (e.metaKey || e.ctrlKey || e.altKey) return;
          if (e.key === "ArrowDown") { e.preventDefault(); this.move(1); }
          else if (e.key === "ArrowUp") { e.preventDefault(); this.move(-1); }
          else if (e.key >= "1" && e.key <= "9") { const c = this.found[Number(e.key) - 1]; if (c) { e.preventDefault(); this.toggle(c.id); } }
          else if ((e.key === "Enter" && e.target.closest(".answer") && !e.target.closest("button")) || e.key === "/") { e.preventDefault(); this.$refs.search.focus(); }
        },
        async toggleCoded() {
          try { this.coded = (await api("PUT", url + "/coded", { coded: !this.coded })).coded; }
          catch (e) { toast(e.message); }
        },
      };
    });
  });
})();
