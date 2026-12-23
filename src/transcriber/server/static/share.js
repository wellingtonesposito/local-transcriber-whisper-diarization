/* The Sharing page: start sharing, add people, send and get changes, and decide when both changed something. */
(function () {
  "use strict";
  document.addEventListener("alpine:init", () => {
    const { api, toast } = window.Transcriber;

    Alpine.data("share", (pid) => {
      const url = "/api/projects/" + pid + "/share";
      const count = (n, one, many) => n + " " + (n === 1 ? one : many);
      return {
        s: null, busy: false, name: "", allowed: false, audio: false, username: "", note: "", method: "github", path: "",
        methods: [{ key: "github", name: "GitHub", about: "A private repository. Colleagues need a GitHub account." },
                  { key: "folder", name: "Shared folder", about: "A folder you already share, on OneDrive, Box, Dropbox or a network drive." },
                  { key: "file", name: "Files", about: "You save a file and send it; colleagues send one back." }],
        clashes: null, picks: {}, edits: {}, waiting: "",

        async load() {
          try { this.s = await api("GET", url); }
          catch (e) { toast(e.message); return; }
          if (!this.s.shared) this.name = this.s.suggested;
        },
        get consent() {
          return { github: "This study’s data may be stored on GitHub", folder: "This study’s data may be stored in that folder",
                   file: "This study’s data may be sent as a file" }[this.method];
        },
        get canStart() {
          const ready = { github: !!this.name && this.s.tools && !!this.s.tools.login, folder: !!this.path.trim(), file: true }[this.method];
          return this.allowed && !!ready;
        },
        get startLabel() { return { github: "Create private repository", folder: "Share through this folder", file: "Start sharing" }[this.method]; },
        short(folder) { return folder.split("/").pop(); },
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
          const removal = p.recordings && !this.s.audio && this.s.kind !== "file" ? "Sending will remove the shared audio." : "";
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
          const d = await this.run("POST", "", { method: this.method, name: this.name.trim(), path: this.path, allowed: this.allowed, audio: this.audio });
          if (!d) { this.load(); return; }
          this.s = d;
          toast({ github: "Shared. Add the people who should work on it.", folder: "Shared. Give your colleagues access to the folder.",
                  file: "Ready. Save a file and send it to your colleague." }[d.kind]);
        },
        async setAudio(event) {
          const on = event.target.checked;
          if (on && !confirm("Share the audio of each recording?\n\nVoices identify people. Colleagues keep what they receive.")) {
            event.target.checked = false;
            return;
          }
          const d = await this.run("PUT", "/audio", { on });
          if (d) this.s = d; else event.target.checked = !on;
        },
        async setJournal(event) {
          const on = event.target.checked;
          if (on && !confirm("Share your reflexive journal and positionality statement?\n\nEveryone on this project can read what you send, and may keep it even if you turn this off later.")) {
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
          if (!confirm("Stop sharing from this computer?\n\nWhat you have already sent, and your colleagues' copies, are not deleted.")) return;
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
        async saveFile() {
          this.busy = true;
          try {
            const r = await fetch(url + "/file", { method: "POST" });
            if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "The file could not be made.");
            const named = /filename\*=UTF-8''([^;]+)/.exec(r.headers.get("content-disposition") || "");
            const a = document.createElement("a");
            a.href = URL.createObjectURL(await r.blob());
            a.download = named ? decodeURIComponent(named[1]) : "study.transcriber";
            a.click();
            setTimeout(() => URL.revokeObjectURL(a.href), 2000);
            toast("Saved to your downloads.");
            await this.load();
          } catch (e) { toast(e.message); }
          this.busy = false;
        },
        async takeIn(event) {
          const file = event.target.files[0];
          event.target.value = "";
          if (!file) return;
          this.busy = true;
          try {
            const r = await fetch(url + "/file/import", { method: "POST", body: file });
            const d = await r.json().catch(() => ({}));
            if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : "The file could not be read.");
            this.taken(d);
          } catch (e) { toast(e.message); }
          this.busy = false;
        },
        taken(d) {
          this.s = d.status;
          if (d.clashes) { this.ask(d.clashes, "file"); return; }
          this.clashes = null;
          const heard = d.audio_received ? " Audio of " + count(d.audio_received, "recording", "recordings") + " added." : "";
          toast((d.received ? "Received " + count(d.received, "change", "changes") + "." : "Nothing new.") + heard);
        },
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
          if (this.waiting === "file") return this.run("POST", "/file/apply", { choices }).then((d) => d && this.taken(d));
          return this.sync(this.waiting, choices);
        },
      };
    });
  });
})();
