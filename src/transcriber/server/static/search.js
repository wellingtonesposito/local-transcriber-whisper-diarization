/* Search across a project's transcripts, and put a code on the matches you tick. */
(function () {
  "use strict";
  document.addEventListener("alpine:init", () => {
    const { api, toast } = window.Transcriber;

    Alpine.data("search", (pid) => {
      const url = "/api/projects/" + pid;
      let asked = 0;
      return {
        d: null, q: "", whole: true, matchCase: false, media: "", chosen: [], code: "", newName: "", unit: "words", busy: false, searched: "",

        init() {
          const p = new URLSearchParams(location.search);
          this.q = p.get("q") || ""; this.media = p.get("media") || "";
          this.whole = p.get("whole") !== "0"; this.matchCase = p.get("case") === "1";
          this.run();
          if (!this.q) setTimeout(() => this.$refs.q.focus(), 100);
        },
        params() {
          return new URLSearchParams({ q: this.q.trim(), whole: this.whole ? "1" : "0", case: this.matchCase ? "1" : "0", media: this.media });
        },
        async run() {
          const p = this.params(), mine = ++asked;
          if (this.q.trim()) history.replaceState(null, "", location.pathname + "?" + p);
          try {
            const d = await api("GET", url + "/search?" + p);
            if (mine !== asked) return;
            const same = d.hits.map((h) => this.key(h));
            this.chosen = this.chosen.filter((k) => same.includes(k));
            this.d = d; this.searched = this.q.trim();
          } catch (e) { toast(e.message); }
        },
        get found() {
          if (!this.d || !this.searched) return "";
          if (!this.d.total) return "Nothing found.";
          const s = this.d.total + (this.d.total === 1 ? " match in " : " matches in ") + this.d.found_in + (this.d.found_in === 1 ? " transcript" : " transcripts");
          return s + (this.d.total > this.d.hits.length ? ", showing the first " + this.d.hits.length : "");
        },
        key(h) { return h.media_id + ":" + h.first; },
        choose(h, on) { this.chosen = on ? [...this.chosen, this.key(h)] : this.chosen.filter((k) => k !== this.key(h)); },
        get allChosen() { return !!this.d && this.d.hits.length > 0 && this.chosen.length === this.d.hits.length; },
        chooseAll(on) { this.chosen = on ? this.d.hits.map((h) => this.key(h)) : []; },
        get ready() { return this.chosen.length > 0 && !!this.code && (this.code !== "new" || !!this.newName.trim()); },
        label(id) { const c = this.d.codes.find((x) => x.id === id); return c ? c.path.join(" › ") : ""; },
        tint(id) { const c = this.d.codes.find((x) => x.id === id); return c ? c.color : "#878787"; },
        time(s) {
          const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, sec = Math.floor(s % 60);
          return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(sec).padStart(2, "0");
        },
        async apply() {
          this.busy = true;
          try {
            let code = this.code;
            if (code === "new") code = (await api("POST", url + "/codes", { name: this.newName.trim() })).result;
            const hits = this.d.hits.filter((h) => this.chosen.includes(this.key(h))).map((h) => this.unit === "sentence"
              ? { media_id: h.media_id, first: h.sentence_first, last: h.sentence_last } : { media_id: h.media_id, first: h.first, last: h.last });
            const done = await api("POST", url + "/search/code", { code_id: code, hits });
            this.code = code; this.newName = ""; this.chosen = [];
            await this.run();
            toast("Coded " + done.added + (done.added === 1 ? " passage." : " passages.") + (done.skipped ? " " + done.skipped + " already had it." : "")
              + (done.added ? " Undo in a transcript takes its share back." : ""));
          } catch (e) { toast(e.message); }
          this.busy = false;
        },
      };
    });
  });
})();
