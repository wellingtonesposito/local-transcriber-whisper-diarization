/* Coding on the transcript page: codes drawn under the words, the code picker, the hover card and filters.
   review.js mixes this into its component, so `this` also has the player and the transcript. */
(function () {
  "use strict";

  const same = (a, b) => a.length === b.length && a.every((v, i) => v === b[i]);
  const inField = (el) => /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) || el.isContentEditable;
  const txEl = () => document.querySelector(".review .tx");
  const wordEl = (p) => document.getElementById("w-" + p.seg + "-" + p.i);

  window.Transcriber.coding = function (mid, pid) {
    const { api, toast, store } = window.Transcriber;
    const url = "/api/media/" + mid;
    const RECENT = "transcriber.recent." + pid;
    let drawTimer = 0, cardTimer = 0, resumeAt = 0;
    const canvas = document.createElement("canvas").getContext("2d");  // to measure label widths

    const recent = () => { try { return JSON.parse(store(RECENT) || "[]"); } catch (e) { return []; } };

    return {
      ...window.Transcriber.codeTree(),
      // Transcripts open for revising; reloading a page you were coding brings you back to coding. This is set
      // before the first render: switching just after it can leave hidden controls on screen.
      mode: new URLSearchParams(location.search).get("mode") === "code" ? "code" : "revise",
      codes: [], codeSets: [], codings: [], unplaced: [], me: "",
      view: store("transcriber.codeview") || "labels",
      filter: { set: "", coder: "", off: {}, only: false },
      pauseOnCode: store("transcriber.pauseoncode") !== "0",
      showPicture: store("transcriber.codepicture") === "1",
      picker: null, card: null, codedTurns: {}, stopAt: null, resumeAfter: false, newCode: { open: false, name: "" },

      // ---- setting up -------------------------------------------------------------------
      initCoding() {
        const redraw = () => this.scheduleDraw();
        this.$watch("view", (v) => { store("transcriber.codeview", v); this.closeCard(); redraw(); });
        this.$watch("filter", () => { this.closeCard(); this.findCodedTurns(); redraw(); });
        this.$watch("pauseOnCode", (v) => store("transcriber.pauseoncode", v ? "1" : "0"));
        this.$watch("showPicture", (v) => { store("transcriber.codepicture", v ? "1" : "0"); redraw(); });
        // Codes are placed by measuring the words, so draw again whenever the text reflows.
        let width = 0;
        new ResizeObserver((entries) => {
          const w = Math.round(entries[0].contentRect.width);
          if (w === width) return;
          if (width) this.closeCard();  // the first report is just the starting size
          width = w;
          redraw();
        }).observe(txEl());
        if (document.fonts) document.fonts.ready.then(redraw);
        document.addEventListener("keydown", (e) => this.codingKey(e));
        document.addEventListener("mousedown", (e) => {
          // the choice dialog for a dragged code must not count as clicking away
          if (this.picker && !e.target.closest(".picker, .flow, .codes, .scrim")) this.closePicker(!e.target.closest(".player"));
          if (this.card && !e.target.closest(".codecard, .code-label")) this.closeCard();
        });
      },
      setMode(mode) {
        if (mode === this.mode) return;
        this.closePicker(false);
        this.closeCard();
        this.stopAt = null;
        this.mode = mode;
        history.replaceState(null, "", location.pathname + (mode === "code" ? "?mode=code" : ""));
        if (mode === "code") this.startCoding();
        this.scheduleDraw();
      },
      startCoding() {
        this.editing = null; this.adding = null; this.selection = null;
        if (this.find.open) this.closeFind();
        Alpine.store("exp").version = "revised";  // codes go on the revised copy
        return this.loadCoding();
      },
      // Arriving from the Excerpts or Search page: go to the passage or word that was clicked.
      showRequested(id, wordId) {
        const coding = id && this.codings.find((c) => c.id === id);
        const first = coding ? coding.words[0] : wordId ? Number(wordId) : null;
        const place = first === null ? null : this.wordList().find((w) => w.id === first);
        if (place) setTimeout(() => this.goToWord(place.seg, place.i), 250);  // after the labels have made room
      },
      async loadCoding() {
        try { this.applyCoding(await api("GET", url + "/coding")); }
        catch (e) { toast(e.message); }
      },
      applyCoding(d) {
        this.codes = d.codes;
        // number keys stay in step if a code was merged away while the picker is open
        if (this.picker) this.picker.shortcuts = this.picker.shortcuts.filter((id) => d.codes.some((c) => c.id === id));
        // the code count in the sidebar (codes can be created from the picker)
        document.querySelectorAll('a[href="/projects/' + pid + '/codebook"] .count').forEach((el) => { el.textContent = d.codes.length; });
        this.codeSets = d.sets;
        this.codings = d.codings;
        this.unplaced = d.unplaced;
        this.canUndo = d.can_undo;
        this.me = d.me;
        this.findCodedTurns();
        this.scheduleDraw();
      },

      // ---- codes and filters ------------------------------------------------------------
      code(id) { return this.codes.find((c) => c.id === id); },
      label(id) { const c = this.code(id); return c ? c.path.join(" › ") : ""; },
      tint(id) { const c = this.code(id); return c ? c.color : "#878787"; },
      get coders() { return [...new Set(this.codings.map((c) => c.by).filter(Boolean))].sort(); },
      isShown(c) {
        const set = this.filter.set && this.codeSets.find((s) => s.id === this.filter.set);
        return !this.filter.off[c.code_id] && (!set || set.code_ids.includes(c.code_id))
          && (!this.filter.coder || c.by === this.filter.coder);
      },
      get shownCodings() { return this.codings.filter((c) => this.isShown(c)); },
      family(code) { return this.codes.filter((c) => code.path.every((name, i) => c.path[i] === name)); },  // itself and below
      codeChecked(code) { return this.family(code).every((c) => !this.filter.off[c.id]); },
      toggleCode(code, on) {
        const off = { ...this.filter.off };
        for (const c of this.family(code)) off[c.id] = !on;
        this.filter.off = off;
      },
      count(codeId) { return this.codings.filter((c) => c.code_id === codeId).length; },

      // ---- drawing codes under the words ------------------------------------------------
      findCodedTurns() {
        const places = new Map(this.wordList().map((w) => [w.id, w]));
        const turns = {};
        for (const c of this.shownCodings) for (const id of c.words) {
          const p = places.get(id);
          if (p) turns[this.turnOf(p.seg)] = true;
        }
        this.codedTurns = turns;
      },
      turnShown(t) { return this.mode !== "code" || !this.filter.only || !!this.codedTurns[t.id]; },
      scheduleDraw() { clearTimeout(drawTimer); drawTimer = setTimeout(() => { this.draw(); this.placePicker(); }, 40); },
      draw() {
        const tx = txEl();
        if (!tx) return;
        tx.querySelectorAll(".code-layer").forEach((el) => { el.textContent = ""; });
        tx.querySelectorAll(".flow").forEach((el) => { el.style.lineHeight = ""; });
        tx.querySelectorAll(".w.coded").forEach((el) => { el.classList.remove("coded"); delete el.dataset.k; });
        if (this.mode !== "code" || this.view === "off") return;
        const places = new Map(this.wordList().map((w) => [w.id, w]));
        const lines = new Map();  // article -> Map(coding -> word elements)
        const onWord = new Map(); // word element -> coding ids
        for (const c of this.shownCodings) {
          for (const id of c.words) {
            const p = places.get(id), el = p && wordEl(p);
            if (!el) continue;
            const article = el.closest("article");
            if (!lines.has(article)) lines.set(article, new Map());
            if (!lines.get(article).has(c)) lines.get(article).set(c, []);
            lines.get(article).get(c).push(el);
            if (!onWord.has(el)) onWord.set(el, []);
            onWord.get(el).push(c.id);
          }
        }
        for (const [el, ids] of onWord) { el.classList.add("coded"); el.dataset.k = ids.join(" "); }
        for (const [article, codings] of lines) {
          const deepest = Math.max(...[...codings.values()].flat().map((el) => onWord.get(el).length));
          this.drawTurn(article, codings, deepest);
        }
      },
      // Underlines stack in lanes; with labels, the line spacing grows to make room for them.
      drawTurn(article, codings, lanes) {
        const flow = article.querySelector(".flow"), layer = article.querySelector(".code-layer");
        if (!flow || !layer || !flow.offsetParent) return;
        const labels = this.view === "labels", step = labels ? 17 : 5;
        canvas.font = "11px " + getComputedStyle(document.body).fontFamily;
        let items = [];
        for (let pass = 0; pass < 3; pass++) {
          flow.style.lineHeight = 27 + lanes * step + "px";
          const base = article.getBoundingClientRect();
          const right = flow.getBoundingClientRect().right - base.left;
          items = [];
          for (const [c, els] of codings) {
            const rows = [];
            for (const el of els) for (const r of el.getClientRects()) {
              const row = rows.find((o) => Math.abs(o.bottom - r.bottom) < 4 && r.left - o.right < 14 && o.left - r.right < 14);
              if (row) { row.left = Math.min(row.left, r.left); row.right = Math.max(row.right, r.right); }
              else rows.push({ bottom: r.bottom, left: r.left, right: r.right });
            }
            const width = canvas.measureText(this.label(c.code_id)).width + 2;
            rows.forEach((o, i) => {
              const x = o.left - base.left;
              items.push({ c, first: i === 0, x, w: o.right - o.left, y: o.bottom - base.top, width,
                           labelX: Math.max(0, Math.min(x, right - width)) });  // a label near the edge shifts left
            });
          }
          items.sort((a, b) => a.y - b.y || a.x - b.x || b.w - a.w);
          const taken = {};  // line -> what each lane already holds, as [left, right] pairs
          let used = 1;
          for (const it of items) {
            const line = taken[Math.round(it.y)] || (taken[Math.round(it.y)] = []);
            const named = labels && it.first;
            const from = named ? Math.min(it.x, it.labelX) : it.x, to = Math.max(it.x + it.w, named ? it.labelX + it.width + 4 : 0);
            let lane = line.findIndex((spans) => spans.every(([a, b]) => to <= a || from >= b));
            if (lane < 0) lane = line.length;
            (line[lane] || (line[lane] = [])).push([from, to]);
            it.lane = lane;
            used = Math.max(used, lane + 1);
          }
          if (used <= lanes) break;
          lanes = used;
        }
        for (const it of items) {
          const top = it.y + 1 + it.lane * step, line = document.createElement("i");
          line.className = "code-line";
          line.style.cssText = "left:" + it.x + "px; top:" + top + "px; width:" + it.w + "px; background:" + this.tint(it.c.code_id);
          layer.appendChild(line);
          if (labels && it.first) {
            const button = document.createElement("button");
            button.type = "button";
            button.className = "code-label";
            button.textContent = this.label(it.c.code_id);
            button.style.cssText = "left:" + it.labelX + "px; top:" + (top + 3) + "px";
            button.addEventListener("click", () => this.openCard([it.c.id], button, true));
            layer.appendChild(button);
          }
        }
      },

      // ---- the card for a coded passage ------------------------------------------------
      get cardCodings() { return this.card ? this.codings.filter((c) => this.card.ids.includes(c.id)) : []; },
      // A memo saves when its field loses focus, so take the focus away before the card goes.
      closeCard() {
        const field = document.activeElement;
        if (field && field.closest && field.closest(".codecard")) field.blur();
        this.card = null;
      },
      openCard(ids, anchor, pinned) {
        this.closeCard();
        const tx = txEl().getBoundingClientRect(), r = anchor.getBoundingClientRect();
        this.card = { ids, pinned, x: Math.max(8, Math.min(r.left - tx.left, tx.width - 296)), y: r.bottom - tx.top + 6 };
      },
      hover(e) {
        if (this.mode !== "code" || this.picker) return;
        if (e.target.closest(".codecard")) { clearTimeout(cardTimer); return; }
        const word = e.target.closest(".w.coded");
        if (!word || (this.card && this.card.pinned)) return;
        clearTimeout(cardTimer);
        cardTimer = setTimeout(() => this.openCard(word.dataset.k.split(" "), word, false), 300);
      },
      unhover(e) {
        const from = e.target.closest(".w.coded, .codecard");
        if (!from || (e.relatedTarget && from.contains(e.relatedTarget))) return;
        clearTimeout(cardTimer);
        cardTimer = setTimeout(() => { if (this.card && !this.card.pinned) this.closeCard(); }, 300);
      },
      async saveMemo(c, value) {
        if (value.trim() === c.memo) return;
        try { this.applyCoding(await api("PATCH", url + "/codings/" + c.id, { memo: value })); }
        catch (e) { toast(e.message); }
      },
      async recode(c, codeId) {
        if (!codeId) return;
        try {
          this.applyCoding(await api("PATCH", url + "/codings/" + c.id, { code_id: codeId }));
          toast("Code changed. Undo brings the old one back.");
        } catch (e) { toast(e.message); }
      },
      async removeCoding(c) {
        try {
          this.applyCoding(await api("DELETE", url + "/codings/" + c.id));
          if (this.card && !this.cardCodings.length) this.card = null;
          toast("Code removed. Undo brings it back.");
        } catch (e) { toast(e.message); }
      },
      async dismiss(u) {
        try { this.applyCoding(await api("DELETE", url + "/codings/" + u.id)); }
        catch (e) { toast(e.message); }
      },

      // ---- the picker that codes a selection -------------------------------------------
      pickFromSelection(event) {
        const range = this.selectedRange();
        if (!range) {  // a plain click: a word plays from itself, anywhere else carries on where you were
          if (this.picker && !(event && event.target.closest(".picker"))) this.closePicker(!(event && event.target.closest(".w")));
          return;
        }
        const words = this.wordList();
        const at = (p) => words.findIndex((w) => w.seg === p.id && w.i === p.word);
        const picked = words.slice(at(range.start), at(range.end) + 1).filter((w) => !w.deleted);
        if (!picked.length) return;
        this.closeCard();
        this.unmarkSelection();
        const known = new Set(this.codes.map((c) => c.id));
        const shortcuts = recent().filter((id) => known.has(id));
        for (const c of this.codes) if (shortcuts.length < 9 && !shortcuts.includes(c.id)) shortcuts.push(c.id);
        this.picker = { sel: range, ids: picked.map((w) => w.id), from: picked[0].start, to: picked[picked.length - 1].end,
                        query: "", shortcuts: shortcuts.slice(0, 9), x: 0, y: 0 };
        picked.forEach((w) => { const el = wordEl(w); if (el) el.classList.add("sel"); });
        window.getSelection().removeAllRanges();
        const player = this.player;
        if (this.pauseOnCode && !player.paused) { resumeAt = player.currentTime; this.resumeAfter = true; player.pause(); }
        this.$nextTick(() => this.placePicker());
      },
      placePicker() {
        const box = document.querySelector(".picker"), marked = txEl().querySelectorAll(".w.sel");
        if (!this.picker || !box || !marked.length) return;
        const tx = txEl().getBoundingClientRect();
        const first = marked[0].getBoundingClientRect(), last = marked[marked.length - 1].getBoundingClientRect();
        const bar = document.querySelector(".player").getBoundingClientRect();
        const tools = [...document.querySelectorAll(".txbar")].find((e) => e.offsetParent);
        const clear = tools ? tools.getBoundingClientRect().bottom : 0;  // the pinned header and toolbar
        const below = last.bottom + 8, above = first.top - 8 - box.offsetHeight;
        const top = below + box.offsetHeight > bar.top && above > clear ? above : below;
        this.picker.x = Math.max(8, Math.min(first.left - tx.left, tx.width - box.offsetWidth - 8));
        this.picker.y = top - tx.top;
      },
      unmarkSelection() { document.querySelectorAll(".w.sel").forEach((el) => el.classList.remove("sel")); },
      closePicker(resume = true) {
        if (!this.picker) return;
        this.picker = null;
        this.unmarkSelection();
        this.stopAt = null;
        if (this.resumeAfter && resume) { this.player.currentTime = resumeAt; this.player.play().catch(() => {}); }
        this.resumeAfter = false;
      },
      applied(codeId) {
        return this.picker && this.codings.find((c) => c.code_id === codeId && same(c.words, this.picker.ids));
      },
      get pickerItems() {
        if (!this.picker) return [];
        const q = this.picker.query.trim().toLowerCase().replace(/\s*[>›]\s*/g, " › ");
        const item = (c) => ({ code: c, key: this.picker.shortcuts.indexOf(c.id) + 1 || "" });
        if (q) return this.codes.filter((c) => c.path.join(" › ").toLowerCase().includes(q)).map(item);
        const first = this.picker.shortcuts.map((id) => this.code(id)).filter(Boolean);
        return [...first, ...this.codes.filter((c) => !this.picker.shortcuts.includes(c.id))].map(item);
      },
      pathOf(text) { return text.split(/[>›]/).map((p) => p.trim()).filter(Boolean); },  // "Parent > Child"
      get newCodeName() {  // what "Create" would make, if the search names no existing code
        const parts = this.picker ? this.pathOf(this.picker.query) : [];
        if (!parts.length) return "";
        const path = parts.join(" › ").toLowerCase();
        return this.codes.some((c) => c.path.join(" › ").toLowerCase() === path) ? "" : parts.join(" › ");
      },
      async toggleApply(codeId) {
        const p = this.picker;
        if (!p) return;
        const have = this.applied(codeId);
        try {
          if (have) this.applyCoding(await api("DELETE", url + "/codings/" + have.id));
          else {
            this.applyCoding(await api("POST", url + "/codings", { code_id: codeId, start_id: p.sel.start.id, start_word: p.sel.start.word,
                                                                   end_id: p.sel.end.id, end_word: p.sel.end.word }));
            store(RECENT, JSON.stringify([codeId, ...recent().filter((id) => id !== codeId)].slice(0, 9)));
          }
        } catch (e) { toast(e.message); }
      },
      // Make sure each code along the path exists; returns the last one's id.
      async ensureCode(names) {
        let parent = null;
        for (const name of names) {
          const found = this.codes.find((c) => c.parent_id === parent && c.name.toLowerCase() === name.toLowerCase());
          if (found) { parent = found.id; continue; }
          parent = (await api("POST", "/api/projects/" + pid + "/codes", { name, parent_id: parent })).result;
          await this.loadCoding();
        }
        return parent;
      },
      async createCode() {
        const names = this.pathOf(this.newCodeName);
        if (!names.length) return;
        try {
          const id = await this.ensureCode(names);
          this.picker.query = "";
          if (!this.applied(id)) await this.toggleApply(id);
          this.$nextTick(() => this.placePicker());
        } catch (e) { toast(e.message); }
      },
      // "New code" in the panel: with words selected, the new code goes straight onto them.
      async createFromPanel() {
        const names = this.pathOf(this.newCode.name);
        if (!names.length) return;
        try {
          const id = await this.ensureCode(names);
          this.newCode = { open: false, name: "" };
          if (this.picker && !this.applied(id)) await this.toggleApply(id);
        } catch (e) { toast(e.message); }
      },
      // Rearranging in the palette changes the codebook; coded passages follow their codes.
      async changeCodes(method, path, body) {
        try {
          await api(method, "/api/projects/" + pid + path, body);
          await this.loadCoding();
          return true;
        } catch (e) { toast(e.message); return false; }
      },
      moveCode(id, body) { return this.changeCodes("PATCH", "/codes/" + id, body); },
      mergeCode(id, into) { return this.changeCodes("POST", "/codes/" + id + "/merge", { into }); },
      focusCode(id) { const el = document.getElementById("pal-" + id); if (el) el.focus(); },
      paletteClick(code) {
        if (this.picker) this.toggleApply(code.id);
        else this.toggleCode(code, !this.codeChecked(code));
      },
      pickerEnter() {
        if (this.newCodeName && !this.pickerItems.length) this.createCode();
        else if (this.picker.query.trim() && this.pickerItems.length) { this.toggleApply(this.pickerItems[0].code.id); this.picker.query = ""; }
      },

      // ---- playing coded passages -------------------------------------------------------
      playPassage(from, to) {
        const player = this.player;
        player.currentTime = from;
        this.stopAt = to;
        player.play().catch(() => {});
      },
      get marks() {
        const total = this.total || 1;
        return this.shownCodings.map((c) => ({ c, left: (c.start / total) * 100, width: Math.max(0.6, ((c.end - c.start) / total) * 100) }));
      },

      codingKey(e) {
        if (this.mode !== "code") return;
        if (e.key === "Escape") { if (this.choice) this.choice = null; else { if (this.picker) this.closePicker(); this.closeCard(); } return; }
        if (inField(e.target) || e.metaKey || e.ctrlKey || e.altKey) return;
        if (this.picker && e.key >= "1" && e.key <= "9") {
          const id = this.picker.shortcuts[Number(e.key) - 1];
          if (id) { e.preventDefault(); this.toggleApply(id); }
        } else if (e.key === " " && e.target === document.body) { e.preventDefault(); this.toggle(); }
      },
    };
  };
})();
