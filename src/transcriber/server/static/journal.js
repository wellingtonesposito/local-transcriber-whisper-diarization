/* The reflexive journal (dated entries and a positionality statement) and the history of changes. */
(function () {
  "use strict";
  document.addEventListener("alpine:init", () => {
    const { api, toast } = window.Transcriber;

    Alpine.data("journal", (pid) => {
      const url = "/api/projects/" + pid;
      return {
        d: null, h: null, view: "entries", statement: "", prompt: "", text: "", link: { code: "", media: "", coding: "" },
        editing: null, about: "",

        async init() {
          const q = new URLSearchParams(location.search);
          await this.load();
          const passage = q.get("passage");  // arriving from a passage on the Excerpts page
          if (passage && this.d && this.d.passages[passage]) {
            const p = this.d.passages[passage];
            this.link = { code: p.code_id, media: p.media_id, coding: passage };
            history.replaceState(null, "", location.pathname);
            setTimeout(() => this.$refs.entry && this.$refs.entry.focus(), 100);
          }
          if (q.get("view") === "history") this.show("history");
        },
        async load() {
          try {
            this.d = await api("GET", url + "/journal");
            this.statement = this.myStatement ? this.myStatement.text : "";
          } catch (e) { toast(e.message); }
        },
        get myStatement() { return this.d && this.d.positionality.find((s) => s.mine); },
        code(id) { return this.d && this.d.codes.find((c) => c.id === id); },
        label(id) { const c = this.code(id); return c ? c.path.join(" › ") : ""; },
        tint(id) { const c = this.code(id); return c ? c.color : "#878787"; },
        file(id) { const t = this.d && this.d.transcripts.find((x) => x.id === id); return t ? t.name : ""; },
        passageUrl(id) { const p = id && this.d.passages[id]; return p ? "/media/" + p.media_id + "?mode=code&at=" + id : "#"; },

        async send(method, path, body) {
          try { await api(method, url + path, body); await this.load(); return true; }
          catch (e) { toast(e.message); return false; }
        },
        saveStatement() {
          const mine = this.myStatement, text = this.statement.trim();
          if (mine) return this.send(text ? "PATCH" : "DELETE", "/notes/" + mine.id, text ? { text } : undefined);
          if (text) return this.send("POST", "/notes", { kind: "positionality", text });
        },
        async save() {
          const text = (this.prompt && !this.editing ? this.prompt + "\n" : "") + this.text.trim();
          const ok = this.editing ? await this.send("PATCH", "/notes/" + this.editing, { text })
            : await this.send("POST", "/notes", { kind: "journal", text, links: this.link });
          if (ok) this.reset();
        },
        reset() { this.editing = null; this.text = ""; this.prompt = ""; this.link = { code: "", media: "", coding: "" }; },
        edit(e) { this.editing = e.id; this.text = e.text; this.prompt = ""; this.$refs.entry.focus(); this.$refs.entry.scrollIntoView({ block: "center" }); },
        remove(e) { if (confirm("Delete this entry?")) return this.send("DELETE", "/notes/" + e.id); },

        // ---- history ----
        show(view) { this.view = view; if (view === "history") this.loadHistory(); },
        async loadHistory() {
          try { this.h = await api("GET", url + "/history?code=" + encodeURIComponent(this.about)); }
          catch (e) { toast(e.message); }
        },
        async newRound() {
          if (!confirm("Start coding round " + (this.h.round + 1) + "? Changes from now on are marked with it.")) return;
          try { await api("POST", url + "/round", {}); await this.loadHistory(); }
          catch (e) { toast(e.message); }
        },
      };
    });
  });
})();
