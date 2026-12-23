/* Importing a transcript or a survey: choose a file, check what was read, then keep it. */
(function () {
  "use strict";
  document.addEventListener("alpine:init", () => {
    const { toast } = window.Transcriber;

    Alpine.data("importer", (pid) => {
      let file = null;
      return {
        open: false, kind: "transcript", preview: null, error: "", busy: false,

        show() { this.choose("transcript"); this.open = true; },
        choose(kind) {
          this.kind = kind; this.preview = null; this.error = ""; file = null;
          if (this.$refs.file) this.$refs.file.value = "";
        },
        async send(params) {
          const url = "/api/projects/" + pid + "/import/" + this.kind + "?" + new URLSearchParams({ filename: file.name, ...params });
          const r = await fetch(url, { method: "POST", body: file });
          const d = await r.json().catch(() => ({}));
          if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : "The file could not be imported.");
          return d;
        },
        async picked(chosen) {
          file = chosen || null; this.preview = null; this.error = "";
          if (!file) return;
          this.busy = true;
          try { this.preview = await this.send({}); }
          catch (e) { this.error = e.message; }
          this.busy = false;
        },
        get ready() {
          return !!this.preview && (this.kind !== "survey" || this.preview.columns.some((c) => c.role === "question"));
        },
        get action() {
          if (this.kind !== "survey" || !this.preview) return "Import";
          const n = this.preview.columns.filter((c) => c.role === "question").length;
          return n ? "Import " + n + (n === 1 ? " question" : " questions") : "Choose a question column";
        },
        async run() {
          this.busy = true; this.error = "";
          try {
            const d = await this.send(this.kind === "survey"
              ? { roles: JSON.stringify(this.preview.columns.map((c) => c.role)) } : { apply: "true" });
            this.open = false;
            toast(this.kind === "survey" ? "Imported " + d.answers + " answers." : "Imported.");
            document.body.dispatchEvent(new CustomEvent("refresh-files"));
            setTimeout(() => window.location.reload(), 600);  // counts in the sidebar change too
          } catch (e) { this.error = e.message; }
          this.busy = false;
        },
      };
    });
  });
})();
