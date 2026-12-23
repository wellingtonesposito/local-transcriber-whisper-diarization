/* Transcriber front-end: Alpine components + live progress over SSE. No external requests. */
(function () {
  "use strict";

  async function api(method, url, body) {
    const opts = { method, headers: {} };
    if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
    const r = await fetch(url, opts);
    let data = null;
    try { data = await r.json(); } catch (e) { /* empty body */ }
    if (!r.ok) throw new Error((data && data.detail) || r.statusText || "Request failed");
    return data;
  }

  function toast(msg) {
    const el = document.createElement("div");
    el.className = "toast"; el.setAttribute("role", "status"); el.textContent = msg;
    document.body.appendChild(el);
    setTimeout(() => el.remove(), 3600);
  }

  function refreshFiles() { htmx.trigger(document.body, "refresh-files"); }

  function store(key, value) { try { if (value === undefined) return localStorage.getItem(key); localStorage.setItem(key, value); } catch (e) { /* storage unavailable */ } return null; }

  // ---- sidebar shortcuts (Pinned, In progress, Recent) ------------------------------------
  function restoreSections() {
    for (const d of document.querySelectorAll(".navsec")) d.open = store("transcriber.nav." + d.dataset.sec) !== "closed";
  }
  function refreshNav() {
    const el = document.getElementById("nav-work");
    if (el) htmx.ajax("GET", "/nav/work", { target: el, swap: "innerHTML" }).then(restoreSections);
  }
  document.addEventListener("DOMContentLoaded", restoreSections);
  // Remember on click, not on "toggle": that also fires while the page is still loading.
  document.addEventListener("click", (e) => {
    const summary = e.target.closest ? e.target.closest(".navsec > summary") : null;
    if (summary) store("transcriber.nav." + summary.parentElement.dataset.sec, summary.parentElement.open ? "closed" : "open");
  });

  window.Transcriber = { api, toast, store, refreshNav };  // shared with review.js

  // ---- live progress -------------------------------------------------------------------
  const STAGES = { prepare: "Preparing audio", transcribe: "Transcribing", diarize: "Identifying speakers", align: "Finishing" };

  function applyEvent(ev) {
    const row = document.querySelector('[data-media="' + ev.media_id + '"]');
    const page = document.querySelector("[data-project]");
    if (!row) {
      if (page && page.dataset.project === ev.project_id) refreshFiles();
      return;
    }
    if (row.dataset.status !== ev.status) { refreshFiles(); return; }
    const pct = Math.round((ev.progress || 0) * 1000) / 10;
    const bar = row.querySelector("[data-bar]");
    if (bar) bar.style.width = pct + "%";
    const pill = row.querySelector("[data-pill]");
    if (pill) pill.textContent = (STAGES[ev.stage] || "Working") + " · " + Math.round(pct) + "%";
    const msg = row.querySelector("[data-msg]");
    if (msg) msg.textContent = ev.message || "";
  }

  function connect() {
    const es = new EventSource("/events");
    es.onmessage = (e) => { try { applyEvent(JSON.parse(e.data)); } catch (err) { /* ignore */ } };
    // EventSource reconnects by itself; refresh once on reconnect to catch missed events.
    es.onopen = () => { if (document.querySelector("[data-project]")) refreshFiles(); };
  }
  document.addEventListener("DOMContentLoaded", connect);

  // ---- Alpine -----------------------------------------------------------------------------
  document.addEventListener("alpine:init", () => {
    Alpine.store("app", {
      post(url, body) { return api("POST", url, body === undefined ? {} : body).then(refreshFiles).catch((e) => toast(e.message)); },
      async transcribe(pid, ids) {
        try {
          const r = await api("POST", "/api/projects/" + pid + "/transcribe", ids ? { media_ids: ids } : {});
          if (!r.queued.length) toast("Nothing to transcribe.");
          refreshFiles();
        } catch (e) { toast(e.message); }
      },
      async setReviewed(id, value) {
        try { await api("PUT", "/api/media/" + id + "/reviewed", { reviewed: value }); refreshFiles(); }
        catch (e) { toast(e.message); }
      },
      async setCoded(id, value) {
        try { await api("PUT", "/api/media/" + id + "/coded", { coded: value }); refreshFiles(); }
        catch (e) { toast(e.message); }
      },
      async removeMedia(id, name, done, coded) {
        const codes = coded ? " and its " + coded + (coded === 1 ? " coded passage" : " coded passages") : "";
        const msg = done || coded ? 'Remove "' + name + '", its transcript' + codes + '? This cannot be undone.' : 'Remove "' + name + '"?';
        if (!confirm(msg)) return;
        try { await api("DELETE", "/api/media/" + id); refreshFiles(); refreshNav(); } catch (e) { toast(e.message); }
      },
      async deleteTranscript(id, name, coded) {
        const codes = coded ? "\n\nIt has " + coded + (coded === 1 ? " coded passage. Its quote is" : " coded passages. Their quotes are") + " kept in a list, but the codes are no longer on the text." : "";
        if (!confirm('Delete the transcript of "' + name + '"?\n\nYour corrections to it are deleted too. The recording and the saved text copies are kept. This cannot be undone.' + codes)) return;
        try {
          await api("DELETE", "/api/media/" + id + "/transcript");
          toast("Transcript deleted. You can transcribe the recording again.");
          refreshFiles(); refreshNav();
        } catch (e) { toast(e.message); }
      },
      // kind is "media" or "projects". Returns the new state, so a button can show it.
      async pin(kind, id, pinned) {
        try {
          const r = await api("PUT", "/api/" + kind + "/" + id + "/pinned", { pinned });
          refreshNav();
          return r.pinned;
        } catch (e) { toast(e.message); return !pinned; }
      },
      async openShared(where) {
        try { window.location.href = "/projects/" + (await api("POST", "/api/shared/open", where)).project_id; }
        catch (e) { toast(e.message); }
      },
      async openFile(file) {
        if (!file) return;
        try {
          const r = await fetch("/api/shared/open-file", { method: "POST", body: file });
          const d = await r.json().catch(() => ({}));
          if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : "The file could not be opened.");
          window.location.href = "/projects/" + d.project_id;
        } catch (e) { toast(e.message); }
      },
      async setArchived(pid, archived) {
        try {
          await api("PUT", "/api/projects/" + pid + "/archived", { archived });
          if (archived) window.location.href = "/archived"; else window.location.reload();
        } catch (e) { toast(e.message); }
      },
    });

    Alpine.store("rename", {
      id: null, value: "",
      open(id, name) {
        const dot = name.lastIndexOf(".");
        this.value = dot > 0 ? name.slice(0, dot) : name;  // the extension is kept by the server
        this.id = id;
        setTimeout(() => { const i = document.getElementById("rename-input"); i.focus(); i.select(); }, 40);
      },
      close() { this.id = null; },
      async save() {
        try {
          await api("PATCH", "/api/media/" + this.id, { name: this.value });
          this.close();
          if (document.querySelector("[data-project]")) { refreshFiles(); refreshNav(); }
          else window.location.reload();  // the name is in the heading and breadcrumbs here
        } catch (e) { toast(e.message); }
      },
    });

    Alpine.store("theme", {
      mode: "Auto",
      init() { const t = store("transcriber.theme"); this.mode = t === "light" ? "Light" : t === "dark" ? "Dark" : "Auto"; },
      cycle() {
        this.mode = { Auto: "Light", Light: "Dark", Dark: "Auto" }[this.mode];
        const root = document.documentElement;
        if (this.mode === "Auto") { delete root.dataset.theme; try { localStorage.removeItem("transcriber.theme"); } catch (e) { /* ignore */ } }
        else { root.dataset.theme = this.mode.toLowerCase(); store("transcriber.theme", this.mode.toLowerCase()); }
      },
    });

    Alpine.store("sidebar", {
      hidden: false,
      init() { this.hidden = store("transcriber.sidebar") === "hidden"; },
      toggle() {
        this.hidden = !this.hidden;
        const root = document.documentElement;
        if (this.hidden) { root.dataset.sidebar = "hidden"; store("transcriber.sidebar", "hidden"); }
        else { delete root.dataset.sidebar; try { localStorage.removeItem("transcriber.sidebar"); } catch (e) { /* ignore */ } }
      },
    });

    Alpine.store("exp", {
      version: "revised", timestamps: true, precision: 1, voice: false, merge: true, formats: ["docx_table", "vtt"],
      init() {
        try {
          const d = JSON.parse(store("transcriber.exp") || "{}");
          for (const k of ["timestamps", "precision", "voice", "merge", "formats"]) if (d[k] !== undefined) this[k] = d[k];
          if (d.speaker_style === "voice") this.voice = true;  // older saved shape
        } catch (e) { /* ignore */ }
      },
      save() {
        store("transcriber.exp", JSON.stringify({ timestamps: this.timestamps, precision: this.precision, voice: this.voice, merge: this.merge, formats: this.formats }));
      },
      set(k, v) { this[k] = v; this.save(); },
      has(k) { return this.formats.includes(k); },
      toggle(k) { this.formats = this.has(k) ? this.formats.filter((x) => x !== k) : [...this.formats, k]; this.save(); },
      qs(extra) {
        return new URLSearchParams(Object.assign({
          version: this.version, timestamps: this.timestamps ? 1 : 0, precision: this.precision, speaker_style: this.voice ? "voice" : "prefix",
          merge_turns: this.merge ? 1 : 0,
        }, extra || {})).toString();
      },
    });

    // Export dialog. scope = { projectId, mediaIds: [...], count, name }
    Alpine.store("dlg", {
      open: false, scope: null,
      show(scope) { this.scope = scope; this.open = true; },
      close() { this.open = false; },
      get subtitle() {
        const s = this.scope; if (!s) return "";
        return s.count === 1 ? s.name : s.count + " transcribed files in " + s.name;
      },
      get buttonLabel() {
        const n = (this.scope ? this.scope.count : 0) * Alpine.store("exp").formats.length;
        return n > 1 ? "Download " + n + " files (.zip)" : "Download";
      },
      preview() {
        const s = this.scope;
        if (s) window.location.href = "/media/" + s.mediaIds[0] + "/text?" + Alpine.store("exp").qs();
      },
      download() {
        const e = Alpine.store("exp"), s = this.scope;
        if (!s || !e.formats.length) return;
        if (s.count === 1 && e.formats.length === 1) {
          window.location.href = "/media/" + s.mediaIds[0] + "/export/" + e.formats[0] + "?" + e.qs();
        } else {
          window.location.href = "/projects/" + s.projectId + "/export.zip?" + e.qs({ formats: e.formats.join(","), media: s.mediaIds.join(",") });
        }
        this.close();
      },
    });

    Alpine.data("uploader", (pid) => ({
      items: [], dragging: false, auto: false, busy: false, seq: 0,
      add(fileList) {
        for (const f of Array.from(fileList)) this.items.push({ id: ++this.seq, file: f, name: f.name, pct: 0, state: "waiting", error: "" });
        this.pump();
      },
      async pump() {
        if (this.busy) return;
        this.busy = true;
        try {
          for (const it of this.items) { if (it.state === "waiting") await this.send(it); }
        } finally { this.busy = false; }
      },
      send(it) {
        return new Promise((resolve) => {
          it.state = "uploading";
          const xhr = new XMLHttpRequest();
          xhr.open("POST", "/api/projects/" + pid + "/upload?filename=" + encodeURIComponent(it.name));
          xhr.upload.onprogress = (e) => { if (e.lengthComputable) it.pct = Math.round((e.loaded / e.total) * 100); };
          xhr.onload = () => {
            let data = {};
            try { data = JSON.parse(xhr.responseText); } catch (e) { /* not json */ }
            if (xhr.status >= 200 && xhr.status < 300) {
              it.state = "done"; it.pct = 100; refreshFiles();
              if (this.auto) Alpine.store("app").transcribe(pid, [data.id]);
              setTimeout(() => { this.items = this.items.filter((x) => x.id !== it.id); }, 4000);
            } else {
              it.state = "error"; it.error = it.name + ": " + (data.detail || xhr.statusText || "upload failed");
              setTimeout(() => { this.items = this.items.filter((x) => x.id !== it.id); }, 12000);
            }
            resolve();
          };
          xhr.onerror = () => { it.state = "error"; it.error = it.name + ": network error"; resolve(); };
          xhr.send(it.file);
        });
      },
    }));

    const blank = (v) => (v === null || v === undefined || v === "" ? "" : Number(v));
    const PRESETS = {
      interview: { diarize: true, num_speakers: 2, min_speakers: "", max_speakers: "" },
      focus: { diarize: true, num_speakers: "", min_speakers: 3, max_speakers: 8 },
      draft: { diarize: false, num_speakers: "", min_speakers: "", max_speakers: "" },
    };

    Alpine.data("settingsForm", (pid, initial, hasToken) => ({
      s: Object.assign({}, initial, {
        language: initial.language || "", num_speakers: blank(initial.num_speakers),
        min_speakers: blank(initial.min_speakers), max_speakers: blank(initial.max_speakers),
      }),
      hasToken, status: "", timer: null,
      get active() {
        for (const [name, p] of Object.entries(PRESETS)) {
          if (this.s.diarize === p.diarize && blank(this.s.num_speakers) === p.num_speakers
              && blank(this.s.min_speakers) === p.min_speakers && blank(this.s.max_speakers) === p.max_speakers) return name;
        }
        return "";
      },
      applyPreset(name) { Object.assign(this.s, PRESETS[name]); this.save(); },
      save() {
        clearTimeout(this.timer);
        this.status = "Saving…";
        this.timer = setTimeout(async () => {
          try {
            const body = Object.assign({}, this.s);
            for (const k of ["num_speakers", "min_speakers", "max_speakers"]) if (body[k] === "") body[k] = null;
            await api("PUT", "/api/projects/" + pid + "/settings", body);
            this.status = "Saved";
          } catch (e) { this.status = "Could not save: " + e.message; }
        }, 300);
      },
    }));

    Alpine.data("nameForm", (initial) => ({
      name: initial,
      async save() {
        try { this.name = (await api("PUT", "/api/setup/name", { name: this.name })).name; toast("Name saved."); }
        catch (e) { toast(e.message); }
      },
    }));

    Alpine.data("tokenForm", (has) => ({
      has, token: "", msg: "", ok: false, busy: false,
      async save() {
        this.busy = true;
        try { await api("POST", "/api/setup/token", { token: this.token }); this.has = true; this.token = ""; this.ok = true; this.msg = "Token saved. Click “Test access” to verify it."; }
        catch (e) { this.ok = false; this.msg = e.message; }
        this.busy = false;
      },
      async test() {
        this.busy = true; this.msg = "Checking with Hugging Face…"; this.ok = true;
        try { const r = await api("POST", "/api/setup/test-token", {}); this.ok = r.ok; this.msg = r.message; }
        catch (e) { this.ok = false; this.msg = e.message; }
        this.busy = false;
      },
      async remove() {
        await api("POST", "/api/setup/token", { token: "" }); this.has = false; this.ok = true; this.msg = "Token removed.";
      },
    }));
  });
})();
