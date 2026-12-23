/* The review page: playback, word highlighting and revising the transcript. */
(function () {
  "use strict";

  document.addEventListener("alpine:init", () => {
    const { api, toast, store, refreshNav } = window.Transcriber;

    Alpine.data("review", (mid, reviewedInitial, pid, codedInitial) => {
      // Kept outside Alpine's reactive state: thousands of word timings would make every update expensive.
      const words = new Map();    // excerpt id -> [[word, start, end], ...]
      const segTurn = new Map();  // excerpt id -> turn id
      let curEl = null, raf = 0, lastUserScroll = 0;
      let returnTo = null;   // {id, word}: where to go back to after editing
      let saving = null;     // the edit currently being saved

      const url = "/api/media/" + mid;
      const esc = (x) => x.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
      const tokens = (seg) => seg.text.split(/\s+/).filter(Boolean);

      // Start/end time for each displayed word. The server keeps one timed word per word of text, also after edits.
      function tokenTimes(seg) {
        const w = words.get(seg.id) || [];
        return w.map((x) => [x[1], x[2]]);
      }

      const revising = {
        rows: [], turns: [], speakers: [], info: {}, blocks: [],
        active: -1, activeTurn: -1, editing: null, loading: true, reviewed: !!reviewedInitial, coded: !!codedInitial, canUndo: false,
        playing: false, cur: 0, total: 0, rate: 1, rates: [0.75, 1, 1.25, 1.5], minRate: 0.25, maxRate: 3,
        volume: Number.isFinite(parseFloat(store("transcriber.volume"))) ? parseFloat(store("transcriber.volume")) : 1,
        muted: store("transcriber.muted") === "1",
        theater: store("transcriber.theater") === "1",
        bookmark: null, adding: null, selection: null, renaming: null, readonly: false,
        find: { open: false, query: "", replace: "", matchCase: false, wholeWord: true, matches: [], at: -1 },

        // Looked up directly: $refs depends on which element's handler is running.
        get player() { return document.querySelector('.review [x-ref="player"]'); },
        get version() { return Alpine.store("exp").version; },
        get editable() { return this.version === "revised" && this.mode === "revise" && !this.readonly; },
        get pct() { return this.total ? Math.min(100, (this.cur / this.total) * 100) : 0; },
        get bookmarkRow() { return this.bookmark === null ? null : this.rows.find((r) => r.id === this.bookmark) || null; },
        get findLabel() {
          const f = this.find;
          if (!f.query.trim()) return "";
          if (!f.matches.length) return "No matches";
          return f.at < 0 ? f.matches.length + " found" : (f.at + 1) + " of " + f.matches.length;
        },

        init() {
          this.$watch("$store.exp.version", () => { this.editing = null; this.adding = null; this.selection = null; this.load(); });
          window.addEventListener("scroll", () => { this.selection = null; }, { passive: true });
          document.addEventListener("selectionchange", () => { if (this.selection && window.getSelection().isCollapsed) this.selection = null; });
          // Don't fight the reader: pause auto-follow for a few seconds after they scroll themselves.
          const stamp = () => { lastUserScroll = Date.now(); };
          window.addEventListener("wheel", stamp, { passive: true });
          window.addEventListener("touchmove", stamp, { passive: true });
          // The header stays at the top; the toolbar and side panels stick just below it.
          new ResizeObserver(([entry]) => {
            const bar = entry.target, stuck = getComputedStyle(bar).position === "sticky";
            document.documentElement.style.setProperty("--topbar", (stuck ? bar.offsetHeight : 0) + "px");
          }).observe(document.querySelector(".topbar"));
          window.addEventListener("scroll", () => {
            const bar = document.querySelector(".topbar");
            bar.classList.toggle("stuck", window.scrollY > 0 && bar.getBoundingClientRect().top <= 1);
          }, { passive: true });
          this.initCoding();
        },

        async load() {
          const first = this.loading;
          try { this.apply(await api("GET", url + "/transcript?version=" + this.version)); }
          catch (e) { toast(e.message); }
          this.loading = false;
          if (first && this.mode === "code") {
            const q = new URLSearchParams(location.search);  // read before anything rewrites the address
            const at = q.get("at"), word = q.get("w");
            this.startCoding().then(() => this.showRequested(at, word));
          }
          // Reopening a transcript with a "stopped here" flag takes you back to it.
          // (after a moment, so the speaker strip and resume bar have taken their space first)
          if (first && this.bookmarkRow && this.mode === "revise") setTimeout(() => this.resume(), 250);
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
          this.readonly = d.readonly;
          this.bookmark = d.bookmark;
          this.reviewed = d.reviewed;
          this.coded = d.coded;
          if (!this.total) this.total = d.media.duration || 0;
          this.buildTurns(); this.buildBlocks();
          // Blocks can merge or split; stay in edit mode on whichever one now holds that excerpt.
          if (this.editing !== null) this.editing = segTurn.get(this.editing) ?? null;
          if (this.find.open) this.$nextTick(() => this.runFind(false));
          if (this.mode === "code") { this.findCodedTurns(); this.$nextTick(() => this.scheduleDraw()); }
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
          const d = this.player.duration;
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

        // For a field that x-show is about to reveal: wait until it is on screen, then put the cursor in it.
        focusSoon(el) {
          const tryNow = (left) => {
            if (el.offsetParent) { el.focus(); el.select(); }
            else if (left) setTimeout(() => tryNow(left - 1), 30);
          };
          setTimeout(() => tryNow(30), 0);
        },

        // ---- words ----
        segHtml(seg) {
          // The trailing space keeps sentences apart when text is selected and copied.
          return tokens(seg).map((t, i) => '<span class="w" id="w-' + seg.id + "-" + i + '" data-i="' + i + '">' + esc(t) + "</span>").join(" ") + " ";
        },
        // Every word in order, with the id that codes are attached to and where it is on the page.
        wordList() {
          const out = [];
          for (const r of this.rows) (words.get(r.id) || []).forEach((w, i) => out.push({ id: w[3], seg: r.id, i, start: w[1], end: w[2], deleted: r.deleted }));
          return out;
        },
        turnOf(segId) { return segTurn.get(segId); },
        wordClick(e, seg) {
          const el = e.target.closest(".w");
          if (!el || !window.getSelection().isCollapsed) return;  // selecting words is not a request to play
          const t = tokenTimes(seg)[Number(el.dataset.i)];
          if (t) { const p = this.player; p.currentTime = t[0]; p.play().catch(() => {}); }
        },

        // ---- playback ----
        toggle() {
          const p = this.player; this.stopAt = null;
          if (p.paused) p.play().catch(() => { if (p.error) toast("Attach the recording to play it."); });
          else p.pause();
        },
        // A recording that arrived by another route; the server checks it is the one that was transcribed.
        async attachRecording(event) {
          const file = event.target.files[0];
          event.target.value = "";
          if (!file) return;
          toast("Checking the file…");
          const r = await fetch(url + "/recording", { method: "PUT", body: file });
          if (r.ok) window.location.reload();
          else toast((await r.json().catch(() => ({}))).detail || "The file could not be attached.");
        },
        onPlay() { this.playing = true; cancelAnimationFrame(raf); const loop = () => { this.sync(); if (this.playing) raf = requestAnimationFrame(loop); }; loop(); },
        onPause() { this.playing = false; cancelAnimationFrame(raf); this.sync(); },
        seek(r) { const p = this.player; p.currentTime = r.start; p.play().catch(() => {}); },
        scrub(e) { const rc = e.currentTarget.getBoundingClientRect(); this.player.currentTime = Math.max(0, Math.min(1, (e.clientX - rc.left) / rc.width)) * this.total; },
        nudge(d) { const p = this.player; p.currentTime = Math.max(0, Math.min(this.total, p.currentTime + d)); },
        get rateLabel() { return Number(this.rate.toFixed(2)) + "×"; },
        setRate(r) { this.rate = Math.min(this.maxRate, Math.max(this.minRate, Math.round(r * 100) / 100)); this.player.playbackRate = this.rate; },
        stepRate(d) { this.setRate(this.rate + d); },

        // ---- volume ----
        applyVolume() {
          const p = this.player;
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
        fullscreen() { const v = this.player; const f = v.requestFullscreen || v.webkitRequestFullscreen; if (f) f.call(v); },
        // Keep the playing word in the visible part of the page (below the pinned video in theater mode).
        follow(el) {
          // In theater mode the video is pinned to the top of the window, so measure from there even if it has
          // not been scrolled into its pinned position yet.
          const media = this.theater ? document.querySelector(".media") : null;
          const tools = [...document.querySelectorAll(".txbar")].find((e) => e.offsetParent);
          const top = Math.max(tools ? tools.getBoundingClientRect().bottom + 12 : 90,
                               media ? media.getBoundingClientRect().bottom + 16 : 0);
          const bar = document.querySelector(".player");  // its height depends on the window width
          const bottom = (bar ? bar.getBoundingClientRect().top : window.innerHeight) - 30;
          const r = el.getBoundingClientRect();
          if (r.top < top || r.bottom > bottom) window.scrollBy({ top: r.top - (top + (bottom - top) * 0.4), behavior: "smooth" });
        },

        async toggleReviewed() {
          try {
            const r = await api("PUT", url + "/reviewed", { reviewed: !this.reviewed });
            this.reviewed = r.reviewed;
            if (r.reviewed) this.bookmark = null;  // a finished transcript has no "stopped here" flag
            refreshNav();
          }
          catch (e) { toast(e.message); }
        },
        async toggleCoded() {
          try { this.coded = (await api("PUT", url + "/coded", { coded: !this.coded })).coded; }
          catch (e) { toast(e.message); }
        },
        onTime() { this.sync(); },

        // Called every animation frame while playing (and on seeks): playhead, active turn, current word.
        sync() {
          const p = this.player, t = p.currentTime;
          if (Math.abs(t - this.cur) > 0.03) this.cur = t;
          if (this.stopAt !== null && t >= this.stopAt) { this.stopAt = null; p.pause(); }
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
            if (this.playing && !this.picker && !this.card && Date.now() - lastUserScroll > 4000) this.follow(el);
          }
        },

        // ---- editing ----
        startEdit(turn, seg, event) {
          if (!this.editable) return;
          this.player.pause();
          const target = seg || turn.segs[0];
          const word = event && event.target.closest ? event.target.closest(".w") : null;
          returnTo = { id: target.id, word: word ? Number(word.dataset.i) : 0 };
          window.getSelection().removeAllRanges();
          this.selection = null;
          this.editing = turn.id;
          this.$nextTick(() => { const el = document.getElementById("edit-" + target.id); if (el) el.focus(); });
        },
        // Leaving edit mode returns to the word that was double-clicked, highlighted and ready to play.
        async stopEdit() {
          const focused = document.activeElement;
          if (focused && focused.classList && focused.classList.contains("txt")) focused.blur();
          if (saving) await saving;
          this.editing = null;
          const back = returnTo; returnTo = null;
          if (back) this.$nextTick(() => this.goToWord(back.id, back.word));
        },
        goToWord(id, index) {
          const row = this.rows.find((r) => r.id === id);
          if (!row) return;
          const times = tokenTimes(row);
          const i = Math.max(0, Math.min(index, times.length - 1));
          const el = document.getElementById("w-" + id + "-" + i);
          if (times[i]) { this.player.currentTime = times[i][0] + 0.01; this.sync(); }
          if (!el) return;
          if (curEl && curEl !== el) curEl.classList.remove("now");
          curEl = el;
          el.classList.add("now");
          el.scrollIntoView({ block: "center" });
          el.classList.remove("pulse"); void el.offsetWidth; el.classList.add("pulse");
        },
        async rename(s, value) {
          await this.send("PUT", "/speakers", { [s.id]: value });
        },
        async commit(r, el) {
          if (!this.editable || r.deleted) return;
          const text = el.textContent.replace(/\s+/g, " ").trim();
          if (text === r.text) return;
          if (!text) { el.textContent = r.text; toast("An excerpt can't be empty. Use Remove instead."); return; }
          saving = this.send("PUT", "/segments/" + r.id, { text });
          if (!await saving) el.textContent = r.text;
          saving = null;
        },
        async toggleDelete(r) {
          await this.send("PUT", "/segments/" + r.id, { deleted: !r.deleted });
        },
        async undo() {
          if (!this.canUndo) return;
          if (!await this.send("POST", "/undo", {})) return;
          if (this.mode === "code") await this.loadCoding();
          toast("Last change undone. Press Undo again to bring it back.");
        },

        // ---- speakers: reassign one sentence, or any selected run of words ----
        async setSpeaker(seg, speaker) {
          const d = await this.send("PUT", "/segments/" + seg.id, { speaker });
          if (d && this.editing !== null) this.editing = segTurn.get(seg.id) ?? null;
        },
        // The first and last word of the text the reader has selected, or null.
        selectedRange() {
          const sel = window.getSelection();
          if (!sel.rangeCount || sel.isCollapsed) return null;
          const range = sel.getRangeAt(0);
          const picked = [...this.$root.querySelectorAll(".flow .w")].filter((w) => range.intersectsNode(w));
          // A double-click also selects a word; ignore selections that only brush the edge of a neighbour.
          const words = picked.filter((w) => {
            const r = document.createRange(); r.selectNodeContents(w);
            return range.compareBoundaryPoints(Range.END_TO_START, r) < 0 && range.compareBoundaryPoints(Range.START_TO_END, r) > 0;
          });
          if (!words.length) return null;
          const at = (w) => ({ id: Number(w.closest("[data-seg]").dataset.seg), word: Number(w.dataset.i) });
          return { start: at(words[0]), end: at(words[words.length - 1]), rect: range.getBoundingClientRect() };
        },
        selectionChanged(event) {
          if (this.mode === "code") { this.pickFromSelection(event); return; }
          const range = this.editable && this.editing === null ? this.selectedRange() : null;
          if (!range) { this.selection = null; return; }
          this.selection = {
            start: range.start, end: range.end,
            x: Math.max(180, Math.min(window.innerWidth - 180, range.rect.left + range.rect.width / 2)),
            y: Math.max(70, range.rect.top - 8),
          };
        },
        async assign(speaker) {
          const s = this.selection;
          if (!s) return;
          this.selection = null;
          window.getSelection().removeAllRanges();
          if (await this.send("POST", "/assign", { start_id: s.start.id, start_word: s.start.word, end_id: s.end.id, end_word: s.end.word, speaker })) toast("Speaker changed.");
        },

        // ---- adding an excerpt ----
        openAdd(turn) {
          this.player.pause();
          const last = turn ? turn.segs[turn.segs.length - 1] : null;
          const start = last ? last.end : this.cur;
          const other = turn ? this.speakers.find((p) => p.id !== turn.speaker) : this.speakers[0];
          this.adding = { after: turn ? turn.id : null, anchor: last ? last.id : null, start, time: this.fmt(start),
                          shown: this.fmt(start), speaker: other ? other.id : (this.speakers[0] || {}).id || "new", text: "" };
        },
        parseTime(text) {
          const parts = String(text).trim().split(":").map(Number);
          return parts.length && parts.every((n) => Number.isFinite(n) && n >= 0) ? parts.reduce((a, n) => a * 60 + n, 0) : null;
        },
        async saveAdd() {
          const a = this.adding;
          if (!a) return;
          if (!a.text.trim()) { toast("Type what was said."); return; }
          const start = a.time === a.shown ? a.start : this.parseTime(a.time);  // untouched: keep the exact value
          if (start === null) { toast("Enter the start time as minutes:seconds."); return; }
          const d = await this.send("POST", "/segments", { speaker: a.speaker, start, text: a.text, after_id: a.anchor });
          if (d) { this.adding = null; this.$nextTick(() => this.goToWord(d.result, 0)); }
        },

        // ---- "I stopped here" ----
        isFlagged(turn) { return this.editable && this.bookmark !== null && turn.segs.some((s) => s.id === this.bookmark); },
        async flagTurn(turn) {
          // Flag the sentence being listened to if it is in this block, otherwise the block's first sentence.
          const here = turn.segs.find((s) => s.id === this.active) || turn.segs[0];
          await this.setBookmark(this.isFlagged(turn) ? null : here.id);
        },
        async setBookmark(id) {
          try {
            this.bookmark = (await api("PUT", url + "/bookmark", { id })).bookmark;
            refreshNav();  // "In progress" lists flagged transcripts
            if (id !== null) { this.reviewed = false; toast("Flagged. You'll come back here next time."); }
          } catch (e) { toast(e.message); }
        },
        resume() { if (this.bookmarkRow) this.goToWord(this.bookmarkRow.id, 0); },

        // ---- find and replace ----
        pattern() {
          const q = this.find.query.trim();
          if (!q) return null;
          const body = q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
          const word = "[\\p{L}\\p{M}\\p{N}_]";
          return new RegExp(this.find.wholeWord ? "(?<!" + word + ")" + body + "(?!" + word + ")" : body, this.find.matchCase ? "gu" : "giu");
        },
        openFind() {
          this.find.open = true;
          this.selection = null;
          this.$nextTick(() => { this.$refs.findInput.focus(); this.$refs.findInput.select(); this.runFind(true); });
        },
        closeFind() { this.find.open = false; this.mark([]); this.find.matches = []; this.find.at = -1; },
        runFind(restart) {
          const re = this.pattern(), matches = [];
          if (re && this.find.open) {
            for (const row of this.rows) {
              if (row.deleted) continue;
              let n = 0;
              for (const m of row.text.matchAll(re)) {
                // which words does this match cover?
                const first = row.text.slice(0, m.index).split(/\s+/).filter(Boolean).length - (/\S$/.test(row.text.slice(0, m.index)) ? 1 : 0);
                const span = m[0].trim().split(/\s+/).length;
                matches.push({ id: row.id, occurrence: n++, words: Array.from({ length: span }, (_, k) => first + k) });
              }
            }
          }
          this.find.matches = matches;
          this.find.at = restart || !matches.length ? -1 : Math.min(this.find.at, matches.length - 1);
          this.mark(matches);
        },
        mark(matches) {
          this.$root.querySelectorAll(".w.hit").forEach((el) => el.classList.remove("hit", "cur"));
          matches.forEach((m, i) => m.words.forEach((w) => {
            const el = document.getElementById("w-" + m.id + "-" + w);
            if (el) el.classList.add("hit", ...(i === this.find.at ? ["cur"] : []));
          }));
        },
        step(dir) {
          const n = this.find.matches.length;
          if (!n) return;
          this.editing = null;
          this.find.at = this.find.at < 0 ? (dir > 0 ? 0 : n - 1) : (this.find.at + dir + n) % n;
          this.$nextTick(() => {
            this.mark(this.find.matches);
            const m = this.find.matches[this.find.at];
            const el = m && document.getElementById("w-" + m.id + "-" + m.words[0]);
            if (el) el.scrollIntoView({ block: "center" });
          });
        },
        async replaceOne() {
          if (this.find.at < 0) { this.step(1); return; }  // show what would change first
          const m = this.find.matches[this.find.at], at = this.find.at;
          const d = await this.send("POST", "/replace", { find: this.find.query, replace: this.find.replace, match_case: this.find.matchCase, whole_word: this.find.wholeWord, id: m.id, occurrence: m.occurrence });
          if (d) this.$nextTick(() => { this.runFind(true); if (this.find.matches.length) { this.find.at = (at - 1 + this.find.matches.length) % this.find.matches.length; this.step(1); } });
        },
        async replaceAll() {
          const d = await this.send("POST", "/replace", { find: this.find.query, replace: this.find.replace, match_case: this.find.matchCase, whole_word: this.find.wholeWord });
          if (d) toast(d.result + (d.result === 1 ? " replacement" : " replacements") + " made. Undo reverses them.");
        },
      };
      // Coding lives in coding.js; copying descriptors keeps its getters working.
      return Object.defineProperties(revising, Object.getOwnPropertyDescriptors(window.Transcriber.coding(mid, pid)));
    });
  });
})();
