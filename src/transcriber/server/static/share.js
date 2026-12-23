/* The Sharing page: start sharing, add people, send and get changes, and decide when both changed something. */
(function () {
  "use strict";
  document.addEventListener("alpine:init", () => {
    const { api, toast } = window.Transcriber;

    Alpine.data("share", (pid) => {
      const url = "/api/projects/" + pid + "/share";
      const count = (n, one, many) => n + " " + (n === 1 ? one : many);
      return {
        s: null, busy: false, name: "", allowed: false, audio: false, username: "", note: "",
        clashes: null, picks: {}, edits: {}, waiting: "",

        async load() {
          try { this.s = await api("GET", url); }
          catch (e) { toast(e.message); return; }
          if (!this.s.shared) this.name = this.s.suggested;
        },
        get pendingText() {
          const p = this.s && this.s.pending;
          if (!p) return "";
          const parts = [];
          if (p.codes) parts.push(count(p.codes, "code", "codes"));
          if (p.sets) parts.push(count(p.sets, "set", "sets"));
          if (p.codings) parts.push(count(p.codings, "coded passage", "coded passages"));
          if (p.themes) parts.push(count(p.themes, "theme", "themes"));
          if (p.notes) parts.push(count(p.notes, "note", "notes"));
          if (p.transcripts) parts.push(count(p.transcripts, "transcript", "transcripts"));
          if (p.recordings && this.s.audio) parts.push("audio of " + count(p.recordings, "recording", "recordings"));
          const removal = p.recordings && !this.s.audio ? "Sending will remove the audio from GitHub." : "";
          if (parts.length) return [parts.join(", ") + " to send.", removal].join(" ").trim();
          return removal || "You have nothing new to send.";
        },
        when(seconds) { return new Date(seconds * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }); },

        // Run one slow request with the buttons disabled. Returns the reply, or null if it failed.
        async run(method, path, body) {
          this.busy = true;
          try { return await api(method, url + path, body); }
          catch (e) { toast(e.message); return null; }
          finally { this.busy = false; }
        },
        async start() {
          const d = await this.run("POST", "", { name: this.name.trim(), allowed: this.allowed, audio: this.audio });
          if (d) { this.s = d; toast("Shared. Add the people who should work on it."); }
          else this.load();
        },
        async setAudio(event) {
          const on = event.target.checked;
          if (on && !confirm("Upload the audio of each recording to GitHub?\n\nVoices identify people. Colleagues keep what they download.")) {
            event.target.checked = false;
            return;
          }
          const d = await this.run("PUT", "/audio", { on });
          if (d) this.s = d; else event.target.checked = !on;
        },
        async setJournal(event) {
          const on = event.target.checked;
          if (on && !confirm("Share your reflexive journal and positionality statement?\n\nEveryone on this project can read what you send, and Git keeps it even if you turn this off later.")) {
            event.target.checked = false;
            return;
          }
          const d = await this.run("PUT", "/journal", { on });
          if (d) this.s = d; else event.target.checked = !on;
        },
        async add() {
          const d = await this.run("POST", "/people", { username: this.username });
          if (d) { this.s = d; this.username = ""; toast("Invitation sent."); }
        },
        async stop() {
          if (!confirm("Stop sharing from this computer?\n\nThe repository on GitHub and the copies your colleagues have are not deleted.")) return;
          const d = await this.run("DELETE", "");
          if (d) this.s = d;
        },

        // ---- Get and Send ----
        async sync(action, choices) {
          const d = await this.run("POST", "/" + action, { note: this.note, choices: choices || {} });
          if (!d) return;
          this.s = d.status;
          if (d.clashes) { this.ask(d.clashes, action); return; }
          this.clashes = null;
          const extra = [];
          if (d.audio_sent) extra.push("Uploaded audio of " + count(d.audio_sent, "recording", "recordings") + ".");
          if (d.audio_removed) extra.push("Removed audio of " + count(d.audio_removed, "recording", "recordings") + ".");
          if (d.audio_received) extra.push("Downloaded audio of " + count(d.audio_received, "recording", "recordings") + ".");
          if (d.audio_missing) extra.push("Some audio could not be downloaded. Try Get changes again.");
          let text;
          if (action === "send") {
            text = d.sent || d.received ? "Sent " + count(d.sent, "change", "changes") + (d.received ? ", received " + d.received : "") + "." : "";
            this.note = "";
          } else text = d.received ? "Received " + count(d.received, "change", "changes") + "." : "";
          toast([text, ...extra].join(" ").trim() || (action === "send" ? "Nothing new to send." : "Nothing new."));
        },
        get() { return this.sync("get"); },
        send() { return this.sync("send"); },
        ask(clashes, action) {
          const picks = {}, edits = {};
          for (const c of clashes) {
            picks[c.path] = "";
            edits[c.path] = {};
            for (const f of c.fields) if (f.text) edits[c.path][f.name] = f.mine === f.theirs ? f.mine : (f.mine + "\n" + f.theirs).trim();
          }
          this.picks = picks; this.edits = edits; this.waiting = action; this.clashes = clashes;
        },
        get decided() { return !!this.clashes && this.clashes.every((c) => this.picks[c.path]); },
        decide() {
          const choices = {};
          for (const c of this.clashes) {
            const pick = this.picks[c.path];
            choices[c.path] = pick === "edit" ? { side: "mine", fields: this.edits[c.path] } : { side: pick };
          }
          return this.sync(this.waiting, choices);
        },
      };
    });
  });
})();
