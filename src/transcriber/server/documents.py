"""Transcript files on disk.

In each media folder: `transcript.json` is the Original (written by the pipeline, never changed here),
`revision.json` is the Revised working copy, and `revision.undo.json` is the state before the last change.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .. import config
from ..core.analysis import Doc, build_doc
from ..core.model import Edits, Transcript
from ..core.render import ExportOptions
from ..core.revision import Revision
from ..exporters import txt
from .db import DB

ORIGINAL, REVISION, UNDO, OLD_EDITS = "transcript.json", "revision.json", "revision.undo.json", "edits.json"
RECODED = "revision.undo.codes.json"  # for Undo of "change code": the words don't change, only which code they have


def folder(m: dict) -> Path:
    return config.media_dir(m["project_id"], m["id"])


def _write(path: Path, data: str) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(data, encoding="utf-8")
    tmp.replace(path)


def _dump(rev: Revision) -> str:
    return json.dumps(rev.to_dict(), ensure_ascii=False)


def stem(m: dict) -> str:
    """The name without its extension. A survey question has none, and may well contain full stops."""
    return m["filename"] if m.get("kind") == "survey" else Path(m["filename"]).stem


def load_original(m: dict) -> Transcript | None:
    f = folder(m) / ORIGINAL
    if not f.exists():
        return None
    t = Transcript.from_dict(json.loads(f.read_text(encoding="utf-8")))
    t.media["filename"] = m["filename"]  # exports and headings follow the current (renameable) name
    return t


def load_revision(m: dict) -> Revision | None:
    """The working copy, created on first use (carrying over corrections made by earlier versions)."""
    f = folder(m) / REVISION
    if f.exists():
        data = json.loads(f.read_text(encoding="utf-8"))
        rev = Revision.from_dict(data)
        if "next_word_id" not in data:  # written before words had ids: keep the ones just given
            _write(f, _dump(rev))
        return rev
    original = load_original(m)
    if original is None:
        return None
    old = folder(m) / OLD_EDITS  # left on disk untouched
    edits = Edits.from_dict(json.loads(old.read_text(encoding="utf-8"))) if old.exists() else None
    rev = Revision.from_transcript(original, edits)
    _write(f, _dump(rev))
    return rev


def write_revision(m: dict, rev: Revision) -> None:
    """Save without an Undo step (for changes received from a shared project)."""
    _write(folder(m) / REVISION, _dump(rev))
    forget_undo(m)


def forget_undo(m: dict) -> None:
    for name in (UNDO, RECODED):
        (folder(m) / name).unlink(missing_ok=True)


def recoded(m: dict) -> dict[str, str]:
    """Codes to give back when the last change is undone: coding id -> code id."""
    try:
        return json.loads((folder(m) / RECODED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def set_recoded(m: dict, codes: dict[str, str]) -> None:
    if codes:
        _write(folder(m) / RECODED, json.dumps(codes))
    else:
        (folder(m) / RECODED).unlink(missing_ok=True)


def save_revision(m: dict, rev: Revision, codes_before: dict[str, str] | None = None) -> None:
    set_recoded(m, codes_before or {})
    f = folder(m) / REVISION
    if f.exists():
        _write(folder(m) / UNDO, f.read_text(encoding="utf-8"))
    _write(f, _dump(rev))


def load_doc(db: DB, m: dict) -> Doc | None:
    """A transcript with its coding, as analysis sees it."""
    rev = load_revision(m) if m["status"] == "done" else None
    return None if rev is None else build_doc(m["id"], m["filename"], rev, db.list_codings(m["id"]), m["meta"])


def load_docs(db: DB, pid: str) -> list[Doc]:
    found = (load_doc(db, m) for m in sorted(db.list_media(pid), key=lambda m: m["filename"].lower()))
    return [d for d in found if d is not None]


def review_state(m: dict, rev: Revision | None) -> str:
    """"reviewed" once marked so; "in_review" once anything has been corrected, flagged or named."""
    if m["reviewed"]:
        return "reviewed"
    started = rev and (rev.change_count() or any(rev.speakers.values()))
    return "in_review" if started or m["bookmark"] is not None else "to_review"


def can_undo(m: dict) -> bool:
    return (folder(m) / UNDO).exists()


def undo(m: dict) -> bool:
    """Swap back to the state before the last change (calling it again redoes that change)."""
    f, u = folder(m) / REVISION, folder(m) / UNDO
    if not u.exists():
        return False
    before, now = u.read_text(encoding="utf-8"), f.read_text(encoding="utf-8")
    _write(f, before)
    _write(u, now)
    return True


def load_version(m: dict, version: str) -> Transcript | None:
    """`original` as transcribed, or `revised` with the user's changes."""
    original = load_original(m)
    if original is None or version == "original":
        return original
    return load_revision(m).to_transcript(original)


def set_aside_revision(m: dict) -> None:
    """A new transcription replaced the Original: keep the old corrections aside instead of applying them to it."""
    d = folder(m)
    for name in (REVISION, OLD_EDITS):
        if (d / name).exists():
            (d / name).replace(d / name.replace(".json", ".replaced.json"))
    forget_undo(m)


def delete_transcript(m: dict) -> None:
    """Remove the transcript and everything derived from it; keep the recording and saved text copies."""
    d = folder(m)
    for name in (ORIGINAL, REVISION, UNDO, RECODED, OLD_EDITS, "revision.replaced.json", "edits.replaced.json"):
        (d / name).unlink(missing_ok=True)
    for ckpt in (d / "checkpoints").glob("*.json"):  # otherwise a re-run would just reuse the old result
        ckpt.unlink()


def copy_path(m: dict, export_id: str) -> Path:
    return folder(m) / "exports" / f"{export_id}.txt"


def save_copy(db: DB, m: dict, t: Transcript, version: str, formats: list[str], opts: ExportOptions) -> None:
    """Keep a text copy of what was just exported, so it can still be read later.

    Exporting identical text again updates that copy instead of adding another.
    """
    data = txt.render(t, None, opts)
    digest = hashlib.sha256(data).hexdigest()
    old = db.find_export(m["id"], version, digest)
    if old:
        eid = old["id"]
        db.update_export(eid, ",".join(sorted(set(old["formats"].split(",")) | set(formats))))
    else:
        eid = db.add_export(m["id"], version, ",".join(sorted(set(formats))), digest)
    path = copy_path(m, eid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
