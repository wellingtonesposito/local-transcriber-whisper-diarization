"""A study shared through a GitHub repository or a folder: turning it into records and back, and Get / Send changes.

What travels: the codebook, codings and memos, and the transcripts. If the owner turns it on, an audio-only copy of
each recording travels too, attached to a release so it stays out of git's history and can be removed. What never
travels: video, the original recordings, tokens, the database, saved exports and backups.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import threading
import time
from collections import defaultdict
from pathlib import Path

from .. import config
from ..core import audio
from ..core.codebook import CodebookError, clean_color
from ..core.model import Transcript
from ..core.render import ExportOptions
from ..core.imports import TRANSCRIPT_EXTS
from ..core.revision import Revision
from ..core.share import FORMAT, codebook_from, codebook_records, dump, is_transcript, merge
from ..exporters import txt
from . import documents
from .db import DB
from .folder import Folder
from .helpers import MEDIA_EXTS, safe_filename
from .hub import Clone, Repository, ShareError, repo_slug
from .routes_themes import NOTE_KINDS, PRIVATE, STATUSES

_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)  # one Get or Send at a time per project
_CODE_ID = re.compile(r"[0-9a-f-]{1,40}")
_TEXT = ("definition", "include_when", "exclude_when", "example", "memo", "created_by", "updated_by")

SHARED_AUDIO = "shared.m4a"
THEME_FIELDS = ("id", "name", "concept", "status", "position", "code_ids", "created_by", "created_at", "updated_by",
                "updated_at")
NOTE_FIELDS = ("id", "kind", "target", "text", "links", "created_by", "created_at", "updated_at")
HISTORY_FIELDS = ("id", "at", "who", "action", "detail", "round")

README = """# {name}

A study shared from Transcriber. Open it in the app with **Open a shared project** and enter this repository's name.

It holds transcripts, coding and themes; if audio is shared, it is attached to the release named "audio". It contains research
data: keep the repository private. Git keeps history, so removing someone's text means rewriting it and everyone
cloning again. Audio can be removed by deleting it from the release.
"""
FOLDER_README = """# {name}

A study shared from Transcriber through this folder. Open it in the app with **Open a shared project** and choose
this folder. It holds research data: share the folder only with the people on the study, and let it finish syncing
before you get or send changes.
"""
GITIGNORE = "".join(f"*{ext}\n" for ext in sorted(MEDIA_EXTS)) + ".DS_Store\n"


# ------------------------------------------------------------------ recordings
def recording_path(m: dict) -> Path:
    return documents.folder(m) / f"original{m['ext']}"


def shared_audio_path(m: dict) -> Path:
    return documents.folder(m) / SHARED_AUDIO


def playable_path(m: dict) -> Path | None:
    """The recording if it is here, otherwise the shared audio, otherwise nothing."""
    for path in (recording_path(m), shared_audio_path(m)):
        if path.exists():
            return path
    return None


def recording_hash(m: dict) -> str:
    """The recording's checksum, remembered so large files are only read once."""
    cache = documents.folder(m) / "recording.json"
    try:
        known = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = {}
    path = recording_path(m)
    if not path.exists():
        return str(known.get("sha256") or "")
    stamp = [path.stat().st_size, path.stat().st_mtime_ns]
    if known.get("stamp") != stamp:
        digest = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1024 * 1024), b""):
                digest.update(block)
        known = {"sha256": digest.hexdigest(), "stamp": stamp}
        cache.write_text(json.dumps(known), encoding="utf-8")
    return known["sha256"]


# ------------------------------------------------------------------ database -> records
def _without_marks(revision: dict) -> dict:
    for x in revision["excerpts"]:
        for w in x["words"]:
            w.pop("codes", None)
    return revision


def export(db: DB, project: dict) -> dict:
    pid = project["id"]
    records = {"project.json": {"format": FORMAT, "id": pid, "name": project["name"],
                                "description": project["description"], "owner": project["share"]["owner"]}}
    records.update(codebook_records(db.load_codebook(pid)))
    for t in db.list_themes(pid):
        records[f"themes/{t['id']}.json"] = {k: t[k] for k in THEME_FIELDS}
    for n in db.list_notes(pid):
        if n["local"] and n["kind"] in PRIVATE and not project["share"].get("journal"):
            continue  # your journal stays here unless you say otherwise
        records[f"notes/{n['id']}.json"] = {k: n[k] for k in NOTE_FIELDS}
    for e in db.list_history(pid):
        records[f"history/{e['id']}.json"] = {k: e[k] for k in HISTORY_FIELDS}
    for m in db.list_media(pid):
        original = documents.folder(m) / documents.ORIGINAL
        if m["status"] != "done" or not original.exists():
            continue
        base = f"transcripts/{m['id']}"
        records[f"{base}/info.json"] = {"id": m["id"], "filename": m["filename"], "ext": m["ext"],
                                        "duration": m["duration"], "size": m["size"], "sha256": recording_hash(m)}
        if m["kind"]:
            records[f"{base}/info.json"].update(kind=m["kind"], meta=m["meta"])
        if project["share"].get("audio") and playable_path(m):
            records[f"{base}/info.json"]["audio"] = True
        records[f"{base}/transcript.json"] = json.loads(original.read_text(encoding="utf-8"))
        records[f"{base}/revision.json"] = _without_marks(documents.load_revision(m).to_dict())
        for row in db.list_codings(m["id"]):
            if row["placed"] or row["lost"]:
                records[f"{base}/codings/{row['id']}.json"] = {
                    **{k: row[k] for k in ("id", "code_id", "memo", "created_by", "created_at", "updated_by",
                                           "updated_at", "words", "quote", "speaker")},
                    "start": row["start_time"], "end": row["end_time"]}
    return records


def _files(records: dict, project: dict) -> dict[str, bytes]:
    """The repository's (or folder's) contents: the records, plus files for reading them directly."""
    files = {path: dump(record) for path, record in records.items()}
    folder = project["share"].get("kind") == "folder"
    files["README.md"] = (FOLDER_README if folder else README).format(name=project["name"]).encode("utf-8")
    if not folder:
        files[".gitignore"] = GITIGNORE.encode("utf-8")
    for path, revision in records.items():
        if path.endswith("/revision.json"):
            base = path.rsplit("/", 1)[0]
            original = Transcript.from_dict(records[f"{base}/transcript.json"])
            original.media["filename"] = records[f"{base}/info.json"]["filename"]
            original.media["timed"] = (records[f"{base}/info.json"].get("meta") or {}).get("timed", True)
            files[f"{base}/text.txt"] = txt.render(Revision.from_dict(revision).to_transcript(original), None,
                                                   ExportOptions(merge_turns=True))
    return files


# ------------------------------------------------------------------ records -> database
def _text(value, limit: int = 4000) -> str:
    return str(value or "")[:limit]


def _number(value) -> float | None:
    return None if value is None else float(value)


def _clean_codebook(records: dict) -> dict:
    """Coerce code and set records from someone else into what the app would have written itself."""
    out = {}
    for path, r in records.items():
        if path.startswith("codebook/codes/"):
            code_id = path.rsplit("/", 1)[1][:-5]
            try:
                color = clean_color(r.get("color"))
            except CodebookError:
                color = None
            parent = r.get("parent_id")
            out[path] = {
                "id": code_id, "name": " ".join(_text(r.get("name"), 100).replace(">", "-").split()) or "Unnamed code",
                "parent_id": parent if isinstance(parent, str) and _CODE_ID.fullmatch(parent) else None,
                "color": color, **{k: _text(r.get(k)) for k in _TEXT},
                "created_at": float(r.get("created_at") or 0), "updated_at": float(r.get("updated_at") or 0),
                "position": int(r.get("position") or 0)}
        elif path.startswith("codebook/sets/"):
            out[path] = {"id": path.rsplit("/", 1)[1][:-5], "name": _text(r.get("name"), 100) or "Unnamed set",
                         "code_ids": [c for c in r.get("code_ids") or [] if isinstance(c, str)],
                         "created_by": _text(r.get("created_by"), 60), "created_at": float(r.get("created_at") or 0)}
        else:
            out[path] = r
    return out


def _clean_meta(meta) -> dict:
    """Only the shapes the app itself writes: whether there are times, and each survey answer's attributes."""
    if not isinstance(meta, dict):
        return {}
    out: dict = {}
    if "timed" in meta:
        out["timed"] = bool(meta["timed"])
    attributes = meta.get("attributes")
    if isinstance(attributes, dict):
        out["attributes"] = {str(spk)[:20]: {str(k)[:60]: str(v)[:100] for k, v in a.items()}
                             for spk, a in attributes.items() if isinstance(a, dict)}
    return out


def _apply_analysis(db: DB, pid: str, records: dict, mine: dict) -> None:
    """Themes, notes and history from the shared records."""
    for path, r in records.items():
        kind, _, name = path.partition("/")
        key = name[:-5]
        if kind == "themes":
            db.save_theme(pid, {
                "id": key, "name": _text(r.get("name"), 120) or "Unnamed theme", "concept": _text(r.get("concept")),
                "status": r.get("status") if r.get("status") in STATUSES else "candidate",
                "position": int(r.get("position") or 0),
                "code_ids": [c for c in r.get("code_ids") or [] if isinstance(c, str)][:2000],
                "created_by": _text(r.get("created_by"), 60), "created_at": float(r.get("created_at") or 0),
                "updated_by": _text(r.get("updated_by"), 60), "updated_at": float(r.get("updated_at") or 0)})
        elif kind == "notes" and r.get("kind") in NOTE_KINDS:
            have = db.get_note(pid, key)
            links = r.get("links") if isinstance(r.get("links"), dict) else {}
            db.save_note(pid, {
                "id": key, "kind": r["kind"], "target": _text(r.get("target"), 40), "text": _text(r.get("text"), 20000),
                "links": {k: _text(v, 40) for k, v in links.items() if k in ("code", "media", "coding")},
                "created_by": _text(r.get("created_by"), 60), "created_at": float(r.get("created_at") or 0),
                "updated_at": float(r.get("updated_at") or 0), "local": have["local"] if have else 0})
        elif kind == "history":
            detail = r.get("detail") if isinstance(r.get("detail"), dict) else {}
            db.put_history(pid, {
                "id": key, "at": float(r.get("at") or 0), "who": _text(r.get("who"), 60), "action": _text(r.get("action"), 40),
                "detail": {_text(k, 20): v if isinstance(v, int) else _text(v, 200) for k, v in detail.items()},
                "round": int(r.get("round") or 1)})
    for path in set(mine) - set(records):  # removed by someone else
        kind, _, name = path.partition("/")
        if kind == "themes":
            db.delete_theme(pid, name[:-5])
        elif kind == "notes":
            db.delete_note(pid, name[:-5])


def apply(db: DB, project: dict, records: dict, mine: dict, known: dict, owner: bool) -> None:
    """Bring the database and transcript files in line with `records`."""
    pid = project["id"]
    records = _clean_codebook(records)
    meta = records.get("project.json")
    if meta and not owner:
        db.update_project(pid, name=_text(meta.get("name"), 120) or project["name"],
                          description=_text(meta.get("description"), 500))
    book, folded = codebook_from(records, _clean_codebook(known))
    with db.editing_codebook(pid) as stored:
        stored.codes, stored.sets = book.codes, book.sets
    for old, new in folded.items():
        db.reassign_codings(pid, old, new)
    _apply_analysis(db, pid, records, mine)
    for old, new in folded.items():
        db.replace_theme_code(pid, old, new)

    for path, info in records.items():
        if not path.endswith("/info.json") or owner:  # the owner's own files are the source
            continue
        mid = path.split("/")[1]
        base = f"transcripts/{mid}"
        original, revision = records.get(f"{base}/transcript.json"), records.get(f"{base}/revision.json")
        ext, kind = str(info.get("ext") or ""), str(info.get("kind") or "")
        allowed = MEDIA_EXTS if not kind else {*TRANSCRIPT_EXTS, ".csv"}
        if not original or not revision or ext not in allowed or kind not in ("", "import", "survey"):
            continue
        Transcript.from_dict(original), Revision.from_dict(revision)  # reject damaged files before writing
        m = db.get_media(mid)
        if m and m["project_id"] != pid:
            raise ShareError("A file in this shared project is already part of another project here.")
        filename = safe_filename(_text(info.get("filename"), 200).replace("/", "-"))
        if not m:
            db.create_media(mid, pid, filename, ext)
        db.update_media(mid, filename=filename, duration=_number(info.get("duration")), status="done",
                        size=int(info.get("size") or 0), summary="", kind=kind, meta=_clean_meta(info.get("meta")))
        folder = documents.folder(db.get_media(mid))
        folder.mkdir(parents=True, exist_ok=True)
        if not recording_path(db.get_media(mid)).exists():
            (folder / "recording.json").write_text(json.dumps({"sha256": _text(info.get("sha256"), 64)}), encoding="utf-8")
        (folder / documents.ORIGINAL).write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")
        current = folder / documents.REVISION
        have = _without_marks(Revision.from_dict(json.loads(current.read_text(encoding="utf-8"))).to_dict()) if current.exists() else None
        if have != _without_marks(Revision.from_dict(revision).to_dict()):
            current.write_text(json.dumps(revision, ensure_ascii=False), encoding="utf-8")
            documents.forget_undo(db.get_media(mid))

    for m in db.list_media(pid):
        if m["status"] == "done":
            _apply_codings(db, pid, m, records, mine, folded)


def _apply_codings(db: DB, pid: str, m: dict, records: dict, mine: dict, folded: dict) -> None:
    prefix = f"transcripts/{m['id']}/codings/"
    incoming = {p[len(prefix):-5]: r for p, r in records.items() if p.startswith(prefix)}
    removed = {p[len(prefix):-5] for p in mine if p.startswith(prefix)} - set(incoming)
    for cid in removed:
        db.delete_coding(cid)
    words_of: dict[str, list[int]] = {}
    for cid, r in incoming.items():
        words_of[cid] = [w for w in r.get("words") or [] if isinstance(w, int)]
        code_id = _text(r.get("code_id"), 40)
        db.put_coding(cid, pid, m["id"], {
            "code_id": folded.get(code_id, code_id), "memo": _text(r.get("memo")),
            "created_by": _text(r.get("created_by"), 60), "created_at": float(r.get("created_at") or 0),
            "updated_by": _text(r.get("updated_by"), 60), "updated_at": float(r.get("updated_at") or 0),
            "words": json.dumps(words_of[cid]), "quote": _text(r.get("quote"), 20000),
            "start_time": _number(r.get("start")), "end_time": _number(r.get("end")),
            "speaker": _text(r.get("speaker"), 40)})

    rev = documents.load_revision(m)
    if rev is None:
        return
    before = rev.to_dict()
    words = {w.id: w for x in rev.excerpts for w in x.words}
    for w in words.values():
        w.codes = [c for c in w.codes if c not in incoming and c not in removed]
    lost = []
    for cid, ids in words_of.items():
        found = [words[i] for i in ids if i in words]
        if found:
            rev.mark(cid, found)
        else:
            lost.append(cid)
    if rev.to_dict() != before:
        documents.write_revision(m, rev)  # not an undoable step: it came from someone else
    db.refresh_codings(m["id"], rev.coding_spans())
    for cid in lost:
        db.update_coding(cid, placed=0, lost=1)


# ------------------------------------------------------------------ what differs
def count_changes(base: dict, mine: dict, owner: bool) -> dict[str, int]:
    counts = {"codes": 0, "sets": 0, "codings": 0, "themes": 0, "notes": 0, "transcripts": set(), "recordings": set()}
    for path in set(base) | set(mine):
        if base.get(path) == mine.get(path):
            continue
        if "/codings/" in path:
            counts["codings"] += 1
        elif path.startswith("codebook/codes/"):
            counts["codes"] += 1
        elif path.startswith("codebook/sets/"):
            counts["sets"] += 1
        elif path.startswith(("themes/", "notes/")):
            counts[path.split("/")[0]] += 1
        elif is_transcript(path) and owner:
            old, new = dict(base.get(path) or {}), dict(mine.get(path) or {})
            if old.pop("audio", False) != new.pop("audio", False):
                counts["recordings"].add(path.split("/")[1])
            if old != new:
                counts["transcripts"].add(path.split("/")[1])
    return {**counts, "transcripts": len(counts["transcripts"]), "recordings": len(counts["recordings"])}


def describe(clashes: list, mine: dict, theirs: dict) -> list:
    """Clashes in words a person can decide on."""
    both = {**theirs, **mine}

    def code_name(code_id) -> str:
        return str((both.get(f"codebook/codes/{code_id}.json") or {}).get("name") or "(top level)")

    labels = {"name": "Name", "parent_id": "Inside", "color": "Color", "definition": "Definition",
              "include_when": "Include when", "exclude_when": "Exclude when", "example": "Example",
              "memo": "Memo", "code_id": "Code", "description": "Description", "concept": "Central concept",
              "status": "Status", "text": "Note"}
    texts = {"name", "definition", "include_when", "exclude_when", "example", "memo", "description", "concept", "text"}
    out = []
    for c in clashes:
        path, record = c["path"], c["record"]
        if "/codings/" in path:
            title = f"Coded passage “{str(record.get('quote'))[:80]}” ({code_name(record.get('code_id'))})"
        elif path.startswith("codebook/codes/"):
            title = f"Code “{record.get('name')}”"
        elif path.startswith("themes/"):
            title = f"Theme “{record.get('name')}”"
        elif path.startswith("notes/"):
            title = f"Note “{str(record.get('text'))[:60]}”"
        else:
            title = f"Set “{record.get('name')}”"
        fields = []
        for key, (mk, tk) in c["fields"].items():
            show = (lambda v: code_name(v)) if key in ("parent_id", "code_id") else (lambda v: "" if v is None else str(v))
            fields.append({"name": key, "label": labels.get(key, key), "text": key in texts,
                           "mine": show(mk), "theirs": show(tk)})
        out.append({"path": path, "title": title, "removed": c["removed"], "fields": fields})
    return out


# ------------------------------------------------------------------ Get and Send
class Study:
    """One shared project on this computer."""

    def __init__(self, db: DB, hub, project: dict) -> None:
        self.db, self.hub, self.project = db, hub, project
        self.state = dict(project["share"])
        self.kind = self.state.get("kind") or "github"
        local = config.data_dir() / "shared" / project["id"]
        self.remote = (Folder(Path(self.state["path"]), local) if self.kind == "folder"
                       else Repository(local, hub, self.state["repo"]))

    @property
    def owner(self) -> bool:
        """Whether this computer holds the originals. The same account on a second computer does not."""
        return self.project["share"]["source"]

    def _remember(self, **changes) -> None:
        self.state.update(changes)
        self.db.update_project(self.project["id"], share=self.state)
        self.project = self.db.get_project(self.project["id"])

    def pending(self) -> dict[str, int]:
        """What you have changed since the last Get or Send, by kind."""
        self.remote.ensure()
        base = _clean_codebook(self.remote.records(self.state.get("last")))
        return count_changes(base, export(self.db, self.project), self.owner)

    def get(self, choices: dict | None = None) -> dict:
        self.remote.ensure()
        head = self.remote.fetch()
        last = self.state.get("last")
        if head == last:
            return {"received": 0, **self._fetch_audio(head)}  # anything that failed to download last time
        base, theirs = _clean_codebook(self.remote.records(last)), _clean_codebook(self.remote.records(head))
        newest = (theirs.get("project.json") or {}).get("format")
        if isinstance(newest, int) and newest > FORMAT:
            raise ShareError("This project was sent by a newer version of the app. Update yours first.")
        if self.kind == "folder" and base:
            gone = [p for p in set(base) - set(theirs) if not p.startswith("history/")]
            if "project.json" not in theirs or len(gone) > max(20, len(base) // 2):
                raise ShareError("Much of the project is missing from the folder. Check that it has finished syncing.")
        mine = export(self.db, self.project)
        merged, clashes = merge(base, mine, theirs, self.owner, choices)
        if clashes:
            return {"clashes": describe(clashes, mine, theirs)}
        try:
            apply(self.db, self.project, merged, mine, {**base, **theirs, **mine}, self.owner)
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            raise ShareError(f"The shared data could not be read ({type(e).__name__}).")
        changed = sum(mine.get(p) != merged.get(p) for p in set(mine) | set(merged) if p != "project.json")
        self._remember(last=head, synced_at=time.time())
        return {"received": changed, **self._fetch_audio(head)}

    def send(self, note: str = "", choices: dict | None = None) -> dict:
        for attempt in (1, 2):
            got = self.get(choices)
            if "clashes" in got:
                return got
            head = self.state.get("last")
            there = self.remote.records(head)
            records = export(self.db, self.project)
            if not self.owner:  # transcripts are the owner's: send back exactly what is there
                records = {p: r for p, r in records.items()
                           if not is_transcript(p) and p != "project.json"
                           and ("/codings/" not in p or f"{p.rsplit('/codings/', 1)[0]}/info.json" in there)}
                records.update({p: r for p, r in there.items() if is_transcript(p) or p == "project.json"})
            if records == there:
                return {**got, "sent": 0, **self._sync_audio(records)}
            if not self.remote.private():
                raise ShareError("That repository is public, so nothing was sent. Make it private on GitHub first.")
            message = " ".join(str(note or "").split())[:200] or "Changes from Transcriber"
            try:
                commit = self.remote.send(_files(records, self.project), message, self.state["me"], head)
            except ShareError:
                if attempt == 2:
                    raise
                continue  # someone sent in between: take their changes and try once more
            sent = sum(there.get(p) != records.get(p) for p in set(there) | set(records))
            self._remember(last=commit, synced_at=time.time())
            return {**got, "sent": sent, **self._sync_audio(records)}

    def _sync_audio(self, records: dict) -> dict:
        """Make the release hold the audio of exactly the transcripts that say they have it."""
        wanted = {p.split("/")[1] for p, r in records.items() if p.endswith("/info.json") and r.get("audio")}
        if not self.owner or not (wanted or self.state.get("attachments")):
            return {}
        if not self.remote.private():
            raise ShareError("That repository is public, so nothing was sent. Make it private on GitHub first.")
        self._remember(attachments=True)  # before uploading, so that a half-finished upload can still be removed
        there = self.remote.audio_names()
        sent = removed = 0
        for mid in sorted(wanted):
            if f"{mid}.m4a" in there:
                continue
            m = self.db.get_media(mid)
            if not shared_audio_path(m).exists():
                try:
                    audio.compress(recording_path(m), shared_audio_path(m))
                except audio.AudioError as e:
                    raise ShareError(str(e))
            self.remote.audio_upload(f"{mid}.m4a", shared_audio_path(m))
            sent += 1
        for name in sorted(there):
            if name.endswith(".m4a") and name[:-4] not in wanted:
                self.remote.audio_delete(name)
                removed += 1
        return {"audio_sent": sent, "audio_removed": removed}

    def _fetch_audio(self, commit: str | None) -> dict:
        """Download shared audio this computer does not have yet. A failure does not undo anything else."""
        if self.owner:
            return {}
        received = missing = 0
        for path, info in self.remote.records(commit).items():
            if not path.endswith("/info.json") or not info.get("audio"):
                continue
            mid = path.split("/")[1]
            m = self.db.get_media(mid)
            if not m or m["project_id"] != self.project["id"] or playable_path(m):
                continue
            part = shared_audio_path(m).with_suffix(".download")
            try:
                part.parent.mkdir(parents=True, exist_ok=True)
                self.remote.audio_download(f"{mid}.m4a", part)
                part.replace(shared_audio_path(m))
                received += 1
            except ShareError:
                missing += 1
            finally:
                part.unlink(missing_ok=True)
        return {"audio_received": received, "audio_missing": missing} if received or missing else {}


# ------------------------------------------------------------------ starting and joining
def share_project(db: DB, hub, project: dict, name: str, with_audio: bool = False) -> dict:
    name = str(name or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", name) or name in (".", ".."):
        raise ShareError("Use letters, numbers, dots, dashes or underscores for the repository name.")
    login = hub.login()
    repo = hub.create(name)
    db.update_project(project["id"], share={"repo": repo, "owner": login, "me": login, "last": None,
                                            "source": True, "audio": with_audio})
    config.save_user_name(config.get_user_name() if config.has_user_name() else login)
    shutil.rmtree(config.data_dir() / "shared" / project["id"], ignore_errors=True)
    study = Study(db, hub, db.get_project(project["id"]))
    study.send("Share the project")
    return study.state


def open_shared(db: DB, hub, address: str) -> str:
    """Join a study someone shared. Returns the project id."""
    repo = repo_slug(address)
    login = hub.login()
    hub.accept_invitation(repo)
    if not hub.is_private(repo):
        raise ShareError("That repository is public. Only private study repositories can be opened.")
    staging = config.data_dir() / "shared" / "_opening"
    shutil.rmtree(staging, ignore_errors=True)
    try:
        clone = Clone(staging, hub, repo)
        clone.ensure()
        meta = clone.records(clone.fetch()).get("project.json")
        pid = join(db, meta)
        db.update_project(pid, share={"repo": repo, "owner": _text(meta.get("owner"), 39), "me": login, "last": None,
                                      "source": False})
        staging.rename(config.data_dir() / "shared" / pid)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    if not config.has_user_name():
        config.save_user_name(login)
    try:
        Study(db, hub, db.get_project(pid)).get()
    except ShareError:
        db.delete_project(pid)
        raise
    return pid


def folder_path(text: str) -> Path:
    """The folder someone typed, refused if using it could mix study data with other things."""
    raw = str(text or "").strip().strip("'\"")
    path = Path(raw).expanduser()
    if not raw or not path.is_absolute():
        raise ShareError("Enter the folder's full path, for example ~/OneDrive/My study.")
    path = path.resolve()
    data = config.data_dir().resolve()
    if path == Path.home().resolve() or path.parent == path or path == data or data in path.parents or path in data.parents:
        raise ShareError("Choose a folder of its own for this study.")
    if not path.parent.is_dir():
        raise ShareError("The folder that would contain it does not exist.")
    return path


def share_folder(db: DB, hub, project: dict, path: str, with_audio: bool = False) -> None:
    folder = folder_path(path)
    if folder.exists() and (not folder.is_dir() or any(not p.name.startswith(".") for p in folder.iterdir())):
        raise ShareError("Choose a new or empty folder.")
    folder.mkdir(exist_ok=True)
    name = config.get_user_name()
    shutil.rmtree(config.data_dir() / "shared" / project["id"], ignore_errors=True)
    db.update_project(project["id"], share={"kind": "folder", "path": str(folder), "owner": name, "me": name,
                                            "last": None, "source": True, "audio": with_audio})
    Study(db, hub, db.get_project(project["id"])).send()


def join(db: DB, meta: dict | None) -> str:
    """Create the empty project a shared study will be read into."""
    if not meta or meta.get("format") not in range(1, FORMAT + 1) or not re.fullmatch(r"[0-9a-f]{6,40}", str(meta.get("id"))):
        raise ShareError("That place does not hold a Transcriber project this version can open.")
    pid = meta["id"]
    if db.get_project(pid):
        raise ShareError("You already have this project.")
    db.insert_project(pid, _text(meta.get("name"), 120) or "Shared project", _text(meta.get("description"), 500))
    config.project_dir(pid).mkdir(parents=True, exist_ok=True)
    shutil.rmtree(config.data_dir() / "shared" / pid, ignore_errors=True)
    return pid


def open_folder(db: DB, hub, path: str) -> str:
    folder = folder_path(path)
    if not folder.is_dir():
        raise ShareError("That folder does not exist on this computer.")
    meta = Folder(folder, config.data_dir() / "shared" / "_opening").read().get("project.json")
    pid = join(db, meta)
    db.update_project(pid, share={"kind": "folder", "path": str(folder), "owner": _text(meta.get("owner"), 60),
                                  "me": config.get_user_name(), "last": None, "source": False})
    try:
        Study(db, hub, db.get_project(pid)).get()
    except ShareError:
        db.delete_project(pid)
        raise
    return pid
