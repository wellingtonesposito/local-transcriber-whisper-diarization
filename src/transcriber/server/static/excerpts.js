/* The Excerpts page: ask which passages have which codes, and compare codes across transcripts and speakers.
   The question lives in the address, so a view can be reloaded, bookmarked or opened from a table cell. */
(function () {
  "use strict";
  document.addEventListener("alpine:init", () => {
    const { api, toast } = window.Transcriber;
    const LISTS = ["any", "all", "none"], SINGLES = ["media", "speaker", "coder", "set"];

    Alpine.data("excerpts", (pid) => {
      let asked = 0;
      return {
        d: null, view: "passages", mainOnly: false, by: "",
        q: { any: [], all: [], none: [], unit: "overlap", media: "", speaker: "", coder: "", set: "", attrs: {} },
        get views() {
          return [{ key: "passages", name: "Passages" }, { key: "media", name: "By transcript" }, { key: "speaker", name: "By speaker" },
                  ...(this.attributeNames.length ? [{ key: "attribute", name: "By attribute" }] : []), { key: "together", name: "Codes together" }];
        },
        get attributeNames() { return this.d ? Object.keys(this.d.attributes) : []; },
        groups: [{ key: "any", name: "Any of" }, { key: "all", name: "All of" }, { key: "none", name: "None of" }],

        init() {
          const p = new URLSearchParams(location.search);
          this.view = p.get("view") || "passages";
          this.by = p.get("by") || "";
          for (const [k, v] of p) if (k.startsWith("a.")) this.q.attrs[k.slice(2)] = v;
          for (const k of LISTS) this.q[k] = (p.get(k) || "").split(",").filter(Boolean);
          for (const k of SINGLES) this.q[k] = p.get(k) || "";
          if (p.get("unit") === "turn") this.q.unit = "turn";
          this.$watch("view", () => this.load());
          this.$watch("by", () => this.load());
          this.$watch("q", () => this.load());
          this.load();
        },
        params() {
          const p = new URLSearchParams();
          for (const k of LISTS) if (this.q[k].length) p.set(k, this.q[k].join(","));
          for (const k of SINGLES) if (this.q[k]) p.set(k, this.q[k]);
          if (this.q.unit !== "overlap") p.set("unit", this.q.unit);
          for (const [k, v] of Object.entries(this.q.attrs)) if (v) p.set("a." + k, v);
          return p;
        },
        async load() {
          const p = this.params();
          p.set("view", this.view);
          if (this.by) p.set("by", this.by);
          history.replaceState(null, "", location.pathname + "?" + p);
          const mine = ++asked;
          try {
            const d = await api("GET", "/api/projects/" + pid + "/excerpts?" + p);
            if (mine !== asked) return;  // a newer question was asked meanwhile
            const fresh = !this.d;
            this.d = d;
            // selects filled from the reply need their chosen value put back
            if (fresh) this.$nextTick(() => { const q = { ...this.q }; this.q.set = this.q.media = this.q.speaker = this.q.coder = ""; this.$nextTick(() => Object.assign(this.q, { set: q.set, media: q.media, speaker: q.speaker, coder: q.coder })); });
          } catch (e) { toast(e.message); }
        },
        exportUrl(format) { return "/api/projects/" + pid + "/excerpts/export?format=" + format + "&" + this.params(); },

        code(id) { return this.d && this.d.codes.find((c) => c.id === id); },
        name(id) { const c = this.code(id); return c ? c.name : ""; },
        label(id) { const c = this.code(id); return c ? c.path.join(" › ") : ""; },
        tint(id) { const c = this.code(id); return c ? c.color : "#878787"; },
        add(key, id) { if (id && !this.q[key].includes(id)) this.q[key] = [...this.q[key], id]; },
        drop(key, id) { this.q[key] = this.q[key].filter((x) => x !== id); },
        get narrowed() { return LISTS.some((k) => this.q[k].length) || SINGLES.some((k) => this.q[k]) || Object.values(this.q.attrs).some(Boolean); },
        clear() { this.q = { any: [], all: [], none: [], unit: this.q.unit, media: "", speaker: "", coder: "", set: "", attrs: {} }; },
        get found() {
          const n = this.d.total;
          if (!n) return "No passages match.";
          return n + (n === 1 ? " passage" : " passages") + (n > this.d.passages.length ? ", showing the first " + this.d.passages.length : "");
        },
        time(s) {
          const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, sec = Math.floor(s % 60);
          return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(sec).padStart(2, "0");
        },

        // ---- tables ----
        get tableRows() { return this.d.table.rows.filter((r) => !this.mainOnly || r.depth === 0); },
        get matrix() {
          const m = this.d.matrix;
          const keep = m.codes.map((c, i) => i).filter((i) => !this.mainOnly || m.codes[i].depth === 0);
          return { codes: keep.map((i) => m.codes[i]), cells: keep.map((i) => keep.map((j) => m.cells[i][j])) };
        },
        // Stronger colour for higher counts, in the code's own colour.
        heat(n, id) {
          if (!n) return "";
          const all = this.view === "together" ? this.d.matrix.cells.flat() : this.d.table.rows.flatMap((r) => r.cells);
          const share = Math.round(10 + 35 * (n / Math.max(1, ...all.filter(Boolean))));
          return "background: color-mix(in srgb, " + this.tint(id) + " " + share + "%, transparent)";
        },
        // A number in a table opens the passages behind it.
        openCell(codeId, column) {
          const q = { ...this.q, any: [codeId], all: [], none: [] };
          if (column && this.view === "attribute") q.attrs = { ...q.attrs, [this.by || this.attributeNames[0]]: column };
          else if (column) q[this.view === "media" ? "media" : "speaker"] = column;
          this.q = q; this.view = "passages";
        },
        openPair(a, b) {
          this.q = { ...this.q, any: [], all: a === b ? [a] : [a, b], none: [] };
          this.view = "passages";
        },
      };
    });
  });
})();
