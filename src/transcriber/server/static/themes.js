/* The theme board: group codes into themes (drag, or pick from the list), note what holds each together, and see
   the themes as a simple map. */
(function () {
  "use strict";
  document.addEventListener("alpine:init", () => {
    const { api, toast } = window.Transcriber;

    Alpine.data("themes", (pid) => {
      const url = "/api/projects/" + pid;
      let dragged = null;  // { code, from }
      return {
        d: null, view: "board", over: null, drafts: {},

        async load() { await this.run("GET", "/themes"); },
        async run(method, path, body) {
          try { this.d = await api(method, url + path, body); return this.d; }
          catch (e) { toast(e.message); return null; }
        },
        async add() {
          const d = await this.run("POST", "/themes", { name: "New theme" });
          if (!d) return;
          this.view = "board";
          this.$nextTick(() => { const el = document.getElementById("theme-" + d.result); if (el) { el.focus(); el.select(); } });
        },
        change(t, changes) { return this.run("PATCH", "/themes/" + t.id, changes); },
        remove(t) {
          if (confirm('Delete the theme "' + t.name + '" and its memos? The codes stay.')) this.run("DELETE", "/themes/" + t.id);
        },
        async addNote(t) {
          const text = (this.drafts[t.id] || "").trim();
          if (!text) return;
          try { await api("POST", url + "/notes", { kind: "theme", target: t.id, text }); this.drafts[t.id] = ""; await this.load(); }
          catch (e) { toast(e.message); }
        },
        async removeNote(n) {
          if (!confirm("Delete this memo?")) return;
          try { await api("DELETE", url + "/notes/" + n.id); await this.load(); }
          catch (e) { toast(e.message); }
        },

        code(id) { return this.d && this.d.codes.find((c) => c.id === id); },
        label(id) { const c = this.code(id); return c ? c.path.join(" › ") : ""; },
        tint(id) { const c = this.code(id); return c ? c.color : "#878787"; },
        uses(id) { const c = this.code(id); return c ? c.uses : 0; },
        get loose() {
          const used = new Set(this.d.themes.flatMap((t) => t.codes));
          return this.d.codes.filter((c) => !used.has(c.id));
        },

        // ---- dragging codes between themes ----
        drag(code, from, event) { dragged = { code, from }; event.dataTransfer.setData("text/plain", code); event.dataTransfer.effectAllowed = "move"; },
        dragEnd() { dragged = null; this.over = null; },
        leave(event) { if (!event.currentTarget.contains(event.relatedTarget)) this.over = null; },
        async drop(theme) {
          const item = dragged;
          this.dragEnd();
          if (!item || (theme && theme.id === item.from)) return;
          if (theme && !await this.run("PATCH", "/themes/" + theme.id, { add: item.code })) return;
          if (item.from) await this.run("PATCH", "/themes/" + item.from, { remove: item.code });
        },

        // ---- the map: each theme with its codes below; circles grow with the number of passages ----
        draw() {
          const NS = "http://www.w3.org/2000/svg", W = 230, GAP = 24;
          const themes = this.d.themes, rows = Math.max(1, ...themes.map((t) => t.codes.length));
          const width = Math.max(1, themes.length) * (W + GAP) + GAP, height = 130 + rows * 46;
          const make = (name, attrs, text) => {
            const el = document.createElementNS(NS, name);
            for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
            if (text !== undefined) el.textContent = text;
            return el;
          };
          const cut = (s, n) => (s.length > n ? s.slice(0, n - 1) + "…" : s);
          const svg = make("svg", { xmlns: NS, viewBox: "0 0 " + width + " " + height, width, height,
            "font-family": "system-ui, sans-serif", role: "img", "aria-label": "Map of themes and their codes" });
          svg.appendChild(make("rect", { width, height, fill: "#ffffff" }));
          themes.forEach((t, i) => {
            const x = GAP + i * (W + GAP);
            svg.appendChild(make("rect", { x, y: 20, width: W, height: 62, rx: 14, fill: "#e9f0fb", stroke: "#2b6cd4",
              "stroke-dasharray": t.status === "candidate" ? "6 4" : "none" }));
            svg.appendChild(make("text", { x: x + W / 2, y: 46, "text-anchor": "middle", "font-size": 14, "font-weight": 700, fill: "#14263d" }, cut(t.name, 28)));
            svg.appendChild(make("text", { x: x + W / 2, y: 66, "text-anchor": "middle", "font-size": 11, fill: "#4a5d75" },
              t.passages + (t.passages === 1 ? " passage" : " passages")));
            if (t.codes.length) svg.appendChild(make("path", { d: "M" + (x + 20) + " 82 V " + (104 + (t.codes.length - 1) * 46), stroke: "#c2d3ea", fill: "none" }));
            t.codes.forEach((id, k) => {
              const y = 104 + k * 46, r = Math.min(16, 6 + Math.sqrt(this.uses(id)) * 2.5);
              svg.appendChild(make("line", { x1: x + 20, y1: y, x2: x + 46 - r, y2: y, stroke: "#c2d3ea" }));
              svg.appendChild(make("circle", { cx: x + 46, cy: y, r, fill: this.tint(id) }));
              svg.appendChild(make("text", { x: x + 70, y: y + 4, "font-size": 12, fill: "#14263d" }, cut(this.label(id), 26)));
            });
          });
          this.$refs.map.replaceChildren(svg);
        },
        saveMap() {
          const svg = this.$refs.map.querySelector("svg");
          if (!svg) return;
          const a = document.createElement("a");
          a.href = URL.createObjectURL(new Blob([new XMLSerializer().serializeToString(svg)], { type: "image/svg+xml" }));
          a.download = "theme map.svg";
          a.click();
          setTimeout(() => URL.revokeObjectURL(a.href), 1000);
        },
      };
    });
  });
})();
