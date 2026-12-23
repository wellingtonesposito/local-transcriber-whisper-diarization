/* The Transcripts screen: filter the list, search the words of every transcript, and code the matches you pick. */
(function () {
  "use strict";
  document.addEventListener("alpine:init", () => {
    const { api, toast } = window.Transcriber;
    const FIRST = 3;  // matches shown per transcript until you ask for the rest

    Alpine.data("transcripts", (pid) => {
      const url = "/api/projects/" + pid;
      let asked = 0, timer = 0;
      return {
        filter: "all", q: "", whole: true, matchCase: false, d: null, open: {},
        picking: false, chosen: [], code: "", newName: "", unit: "words", busy: false,
        stateLabel: { to_review: "To review", in_review: "In review", reviewed: "Reviewed" },
        stateClass: { to_review: "queued", in_review: "info", reviewed: "done" },

        init() {
          const p = new URLSearchParams(location.search);  // coming back from a transcript keeps the search
          this.q = p.get("q") || "";
          this.whole = p.get("whole") !== "0"; this.matchCase = p.get("case") === "1";
          this.$watch("filter", () => { if (this.searching) this.run(true); });
          if (this.q) this.run(true);
        },
        show(reviewed, coded) {
          return { all: true, todo: !reviewed, reviewed: reviewed, tocode: !coded, coded: coded }[this.filter];
        },

        // ---- searching ----
        get searching() { return !!this.d; },
        typed() {
          clearTimeout(timer);
          if (this.q.trim().length < 2) { this.reset(); return; }  // Enter searches for a single letter
          timer = setTimeout(() => this.run(), 350);
        },
        reset() {
          asked++;
          this.d = null; this.open = {}; this.stopPicking();
          history.replaceState(null, "", location.pathname);
        },
        clear() { this.q = ""; clearTimeout(timer); this.reset(); this.$refs.q.focus(); },
        async run(now) {
          if (now) clearTimeout(timer);
          if (!this.q.trim()) { this.reset(); return; }
          const p = new URLSearchParams({ q: this.q.trim(), whole: this.whole ? "1" : "0", case: this.matchCase ? "1" : "0" });
          history.replaceState(null, "", location.pathname + "?" + p);
          p.set("filter", this.filter);
          const mine = ++asked;
          try {
            const d = await api("GET", url + "/search?" + p);
            if (mine !== asked) return;  // a newer search was made meanwhile
            const there = d.groups.flatMap((g) => g.hits).map((h) => this.key(h));
            this.chosen = this.chosen.filter((k) => there.includes(k));
            this.d = d;
          } catch (e) { toast(e.message); }
        },
        get loaded() { return this.d ? this.d.groups.flatMap((g) => g.hits) : []; },
        get found() {
          if (!this.d) return "";
          if (!this.d.total) return this.filter === "all" ? "Nothing found." : "Nothing found in these transcripts.";
          const s = this.d.total + (this.d.total === 1 ? " match in " : " matches in ") + this.d.found_in + (this.d.found_in === 1 ? " transcript" : " transcripts");
          return s + (this.d.total > this.d.shown ? ", showing the first " + this.d.shown : "");
        },
        visible(g) { return this.open[g.id] ? g.hits : g.hits.slice(0, FIRST); },
        label(id) { const c = this.d.codes.find((x) => x.id === id); return c ? c.path.join(" › ") : ""; },
        tint(id) { const c = this.d.codes.find((x) => x.id === id); return c ? c.color : "#878787"; },
        time(s) {
          const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, sec = Math.floor(s % 60);
          return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(sec).padStart(2, "0");
        },

        // ---- coding matches ----
        key(h) { return h.media_id + ":" + h.first; },
        stopPicking() { this.picking = false; this.chosen = []; this.newName = ""; },
        choose(h, on) { this.chosen = on ? [...this.chosen, this.key(h)] : this.chosen.filter((k) => k !== this.key(h)); },
        // Ticking a whole transcript (or everything) opens it up, so you see what you are about to code.
        chooseGroup(g, on) {
          const keys = g.hits.map((h) => this.key(h));
          const others = this.chosen.filter((k) => !keys.includes(k));
          this.chosen = on ? [...others, ...keys] : others;
          if (on) this.open[g.id] = true;
        },
        chooseAll(on) {
          this.chosen = on ? this.loaded.map((h) => this.key(h)) : [];
          if (on) for (const g of this.d.groups) this.open[g.id] = true;
        },
        get ready() { return this.chosen.length > 0 && !!this.code && (this.code !== "new" || !!this.newName.trim()); },
        async apply() {
          this.busy = true;
          try {
            let code = this.code;
            if (code === "new") code = (await api("POST", url + "/codes", { name: this.newName.trim() })).result;
            const hits = this.loaded.filter((h) => this.chosen.includes(this.key(h))).map((h) => this.unit === "sentence"
              ? { media_id: h.media_id, first: h.sentence_first, last: h.sentence_last } : { media_id: h.media_id, first: h.first, last: h.last });
            const done = await api("POST", url + "/search/code", { code_id: code, hits });
            this.code = code;
            this.stopPicking();
            await this.run(true);
            toast("Coded " + done.added + (done.added === 1 ? " passage." : " passages.") + (done.skipped ? " " + done.skipped + " already had it." : "")
              + (done.added ? " Undo in a transcript takes its share back." : ""));
          } catch (e) { toast(e.message); }
          this.busy = false;
        },
      };
    });
  });
})();
