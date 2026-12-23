/* Familiarisation notes on a transcript. The button that opens them shows how many there are. */
(function () {
  "use strict";
  document.addEventListener("alpine:init", () => {
    const { api, toast } = window.Transcriber;

    Alpine.data("notes", (pid, mid) => {
      const url = "/api/projects/" + pid + "/notes";
      return {
        open: false, list: [], draft: "",
        async load() {
          try {
            this.list = (await api("GET", url + "?kind=familiarisation&target=" + mid)).notes;
            document.querySelectorAll(".notecount").forEach((el) => { el.textContent = this.list.length || ""; });
          } catch (e) { toast(e.message); }
        },
        show() { this.open = !this.open; if (this.open) setTimeout(() => this.$refs.draft.focus(), 50); },
        async add() {
          if (!this.draft.trim()) return;
          try { await api("POST", url, { kind: "familiarisation", target: mid, text: this.draft }); this.draft = ""; await this.load(); }
          catch (e) { toast(e.message); }
        },
        async remove(n) {
          if (!confirm("Delete this note?")) return;
          try { await api("DELETE", url + "/" + n.id); await this.load(); }
          catch (e) { toast(e.message); }
        },
      };
    });
  });
})();
