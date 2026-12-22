/* The review page: playback, word highlighting and revising the transcript. */
(function () {
  "use strict";

  document.addEventListener("alpine:init", () => {
    const { api, toast, store } = window.Transcriber;

    Alpine.data("review", (mid, reviewedInitial) => {
      // Kept outside Alpine's reactive state: thousands of word timings would make every update expensive.
      const words = new Map();    // excerpt id -> [[word, start, end], ...]
      const segTurn = new Map();  // excerpt id -> turn id
      let curEl = null, raf = 0, lastUserScroll = 0;

      const url = "/api/media/" + mid;
      const esc = (x) => x.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
      const tokens = (seg) => seg.text.split(/\s+/).filter(Boolean);

      // Start/end time for each displayed word. The server keeps one timed word per word of text, also after edits.
      function tokenTimes(seg) {
        const w = words.get(seg.id) || [];
        return w.map((x) => [x[1], x[2]]);
      }

      return {
        rows: [], turns: [], speakers: [], info: {}, blocks: [],
        active: -1, activeTurn: -1, editing: null, loading: true, reviewed: !!reviewedInitial, canUndo: false,
        playing: false, cur: 0, total: 0, rate: 1, rates: [0.75, 1, 1.25, 1.5], minRate: 0.25, maxRate: 3,
        volume: Number.isFinite(parseFloat(store("transcriber.volume"))) ? parseFloat(store("transcriber.volume")) : 1,
        muted: store("transcriber.muted") === "1",
        theater: store("transcriber.theater") === "1",

        get version() { return Alpine.store("exp").version; },
        get editable() { return this.version === "revised"; },
        get pct() { return this.total ? Math.min(100, (this.cur / this.total) * 100) : 0; },

        init() {
          this.$watch("$store.exp.version", () => { this.editing = null; this.load(); });
          // Don't fight the reader: pause auto-follow for a few seconds after they scroll themselves.
          const stamp = () => { lastUserScroll = Date.now(); };
          window.addEventListener("wheel", stamp, { passive: true });
          window.addEventListener("touchmove", stamp, { passive: true });
        },

        async load() {
          try { this.apply(await api("GET", url + "/transcript?version=" + this.version)); }
          catch (e) { toast(e.message); }
          this.loading = false;
        },
        // Merge a server document into the page. Unchanged excerpts keep their objects, so the page
        // only redraws what changed (and a sentence being typed in is left alone).
        apply(d) {
          const old = new Map(this.rows.map((r) => [r.id, r]));
          words.clear();
          this.rows = d.rows.map((row) => {
            words.set(row.id, row.words);
            delete row.words;
            const have = old.get(row.id);
            if (!have) return row;
            for (const k of Object.keys(row)) if (have[k] !== row[k]) have[k] = row[k];
            return have;
          });
          this.speakers = d.speakers;
          this.info = d.media;
          this.canUndo = d.can_undo;
          this.reviewed = d.reviewed;
          if (!this.total) this.total = d.media.duration || 0;
          this.buildTurns(); this.buildBlocks();
        },
        // Send one change and show the result. Returns the document, or null if it failed.
        async send(method, path, body) {
          try {
            const d = await api(method, url + path, body);
            this.apply(d);
            return d;
          } catch (e) { toast(e.message); return null; }
        },
        // One block per speaker: consecutive excerpts from the same speaker are shown together.
        buildTurns() {
          const turns = []; segTurn.clear();
          for (const r of this.rows) {
            const last = turns[turns.length - 1];
            if (last && last.speaker === r.speaker) last.segs.push(r);
            else turns.push({ id: r.id, speaker: r.speaker, segs: [r] });
            segTurn.set(r.id, turns[turns.length - 1].id);
          }
          this.turns = turns;
        },
        onMeta() {
          const d = this.$refs.player.duration;
          if (isFinite(d) && d > 0) { this.total = d; this.buildBlocks(); }
          this.applyVolume();
        },

        fmt(t) {
          t = Math.max(0, Math.floor(t || 0));
          const h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = t % 60;
          const mm = String(m).padStart(h ? 2 : 1, "0"), ss = String(s).padStart(2, "0");
          return h ? h + ":" + mm + ":" + ss : mm + ":" + ss;
        },
        speaker(id) { return this.speakers.find((x) => x.id === id); },
        name(id) { const s = this.speaker(id); return (s && s.name) || id; },
        initial(id) { const s = this.speaker(id), i = this.speakers.findIndex((x) => x.id === id); return s && s.name ? s.name.charAt(0).toUpperCase() : String(i + 1); },
        color(id) { const i = this.speakers.findIndex((x) => x.id === id); return "var(--spk" + ((Math.max(i, 0) % 5) + 1) + ")"; },
        share(id) {
          let mine = 0, all = 0;
          for (const r of this.rows) { if (r.deleted) continue; const d = r.end - r.start; all += d; if (r.speaker === id) mine += d; }
          return all ? Math.round((mine / all) * 100) : 0;
        },
        buildBlocks() {
          const last = this.rows.length ? this.rows[this.rows.length - 1].end : 0;
          const T = Math.max(this.total, last);
          if (!T) { this.blocks = []; return; }
          let c = 0; const b = [];
          for (const r of this.rows) {
            if (r.deleted) continue;
            if (r.start > c + 0.01) b.push({ flex: r.start - c, spk: null, color: "transparent" });
            b.push({ flex: Math.max(0.05, r.end - Math.max(r.start, c)), spk: r.speaker, color: this.color(r.speaker) });
            c = Math.max(c, r.end);
          }
          if (T > c) b.push({ flex: T - c, spk: null, color: "transparent" });
          this.blocks = b;
        },

        // ---- words ----
        segHtml(seg) {
          return tokens(seg).map((t, i) => '<span class="w" id="w-' + seg.id + "-" + i + '" data-i="' + i + '">' + esc(t) + "</span>").join(" ");
        },
        wordClick(e, seg) {
          const el = e.target.closest(".w");
          if (!el) return;
          const t = tokenTimes(seg)[Number(el.dataset.i)];
          if (t) { const p = this.$refs.player; p.currentTime = t[0]; p.play().catch(() => {}); }
        },

        // ---- playback ----
        toggle() { const p = this.$refs.player; if (p.paused) p.play().catch(() => {}); else p.pause(); },
        onPlay() { this.playing = true; cancelAnimationFrame(raf); const loop = () => { this.sync(); if (this.playing) raf = requestAnimationFrame(loop); }; loop(); },
        onPause() { this.playing = false; cancelAnimationFrame(raf); this.sync(); },
        seek(r) { const p = this.$refs.player; p.currentTime = r.start; p.play().catch(() => {}); },
        scrub(e) { const rc = e.currentTarget.getBoundingClientRect(); this.$refs.player.currentTime = Math.max(0, Math.min(1, (e.clientX - rc.left) / rc.width)) * this.total; },
        nudge(d) { const p = this.$refs.player; p.currentTime = Math.max(0, Math.min(this.total, p.currentTime + d)); },
        get rateLabel() { return Number(this.rate.toFixed(2)) + "×"; },
        setRate(r) { this.rate = Math.min(this.maxRate, Math.max(this.minRate, Math.round(r * 100) / 100)); this.$refs.player.playbackRate = this.rate; },
        stepRate(d) { this.setRate(this.rate + d); },

        // ---- volume ----
        applyVolume() {
          const p = this.$refs.player;
          if (p) { p.volume = Math.max(0, Math.min(1, this.volume)); p.muted = this.muted; }
          store("transcriber.volume", String(this.volume)); store("transcriber.muted", this.muted ? "1" : "0");
        },
        setVolume(v) { this.volume = v; if (v > 0) this.muted = false; this.applyVolume(); },
        toggleMute() { this.muted = !this.muted; this.applyVolume(); },

        // ---- video: small on the side (default) or "theater" (full width, transcript below) ----
        toggleTheater() {
          this.theater = !this.theater;
          store("transcriber.theater", this.theater ? "1" : "0");
          // The layout is pure CSS, so the video keeps playing. Re-centre the current word once it has reflowed.
          this.$nextTick(() => { if (curEl && curEl.isConnected) this.follow(curEl); });
        },
        fullscreen() { const v = this.$refs.player; const f = v.requestFullscreen || v.webkitRequestFullscreen; if (f) f.call(v); },
        // Keep the playing word in the visible part of the page (below the pinned video in theater mode).
        follow(el) {
          // In theater mode the video is pinned to the top of the window, so measure from there even if it has
          // not been scrolled into its pinned position yet.
          const media = this.theater ? document.querySelector(".media") : null;
          const top = Math.max(90, media ? media.getBoundingClientRect().height + 16 : 0);
          const bottom = window.innerHeight - 150;
          const r = el.getBoundingClientRect();
          if (r.top < top || r.bottom > bottom) window.scrollBy({ top: r.top - (top + (bottom - top) * 0.4), behavior: "smooth" });
        },

        async toggleReviewed() {
          try { const r = await api("PUT", url + "/reviewed", { reviewed: !this.reviewed }); this.reviewed = r.reviewed; }
          catch (e) { toast(e.message); }
        },
        onTime() { this.sync(); },

        // Called every animation frame while playing (and on seeks): playhead, active turn, current word.
        sync() {
          const p = this.$refs.player, t = p.currentTime;
          if (Math.abs(t - this.cur) > 0.03) this.cur = t;
          let lo = 0, hi = this.rows.length - 1, found = -1;
          while (lo <= hi) { const mid = (lo + hi) >> 1; if (this.rows[mid].start <= t + 0.05) { found = mid; lo = mid + 1; } else hi = mid - 1; }
          const row = found >= 0 ? this.rows[found] : null;
          const id = row ? row.id : -1;
          if (id !== this.active) this.active = id;
          this.activeTurn = segTurn.has(id) ? segTurn.get(id) : -1;
          this.highlight(row, t);
        },
        highlight(row, t) {
          let el = null;
          if (row && !row.deleted && t <= row.end + 0.6) {
            const tm = tokenTimes(row);
            let lo = 0, hi = tm.length - 1, j = -1;
            while (lo <= hi) { const mid = (lo + hi) >> 1; if (tm[mid][0] <= t + 0.03) { j = mid; lo = mid + 1; } else hi = mid - 1; }
            if (j >= 0) el = document.getElementById("w-" + row.id + "-" + j);
          }
          if (el === curEl) return;
          if (curEl) curEl.classList.remove("now");
          curEl = el;
          if (el) {
            el.classList.add("now");
            if (this.playing && Date.now() - lastUserScroll > 4000) this.follow(el);
          }
        },

        // ---- editing ----
        startEdit(turn, seg) {
          if (!this.editable) return;
          this.$refs.player.pause();
          this.editing = turn.id;
          const target = seg || turn.segs[0];
          this.$nextTick(() => { const el = document.getElementById("edit-" + target.id); if (el) el.focus(); });
        },
        stopEdit() { this.editing = null; },
        async rename(s, value) {
          await this.send("PUT", "/speakers", { [s.id]: value });
        },
        async commit(r, el) {
          if (!this.editable || r.deleted) return;
          const text = el.textContent.replace(/\s+/g, " ").trim();
          if (text === r.text) return;
          if (!text) { el.textContent = r.text; toast("An excerpt can't be empty. Use Remove instead."); return; }
          if (!await this.send("PUT", "/segments/" + r.id, { text })) el.textContent = r.text;
        },
        async toggleDelete(r) {
          await this.send("PUT", "/segments/" + r.id, { deleted: !r.deleted });
        },
      };
    });
  });
})();
