"""Sharing by sending a file: no GitHub and no shared folder.

A package holds the whole study as one person has it. Taking one in combines it with yours in the same way Get
changes does. For that, each computer keeps a copy of what it last sent and what it last took in from each person,
and a package says which of your files its sender had already taken in: the newest of those is what you both had,
so only what changed since counts.
"""
from __future__ import annotations

import json
import shutil
import time
import zipfile
from pathlib import Path

from .. import config
from ..core import audio
from ..core.codebook import new_id
from ..core.share import FORMAT, PATHS, dump, is_transcript, merge
from .db import DB
from .hub import ShareError
from .sharing import (_clean_codebook, apply, count_changes, describe, export, join, playable_path, recording_path,
                      shared_audio_path)

EXTENSION = ".transcriber"
MAX_RECORDS = 300 * 1024 * 1024
MAX_AUDIO = 2 * 1024 * 1024 * 1024
KEPT = 20  # how many of your own sent copies are remembered


def _folder(pid: str) -> Path:
    return config.data_dir() / "shared" / pid


def _load(pid: str, name: str) -> dict | None:
    try:
        return json.loads((_folder(pid) / f"{name}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _save(pid: str, name: str, value: dict) -> None:
    _folder(pid).mkdir(parents=True, exist_ok=True)
    (_folder(pid) / f"{name}.json").write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def start(db: DB, project: dict, with_audio: bool = False) -> None:
    """Begin sharing this project by file."""
    name = config.get_user_name()
    shutil.rmtree(_folder(project["id"]), ignore_errors=True)
    db.update_project(project["id"], share={"kind": "file", "owner": name, "me": new_id(), "source": True,
                                            "audio": with_audio, "seq": 0, "seen": {}, "sent": {}})


def _last_known(pid: str, state: dict) -> dict:
    """What was last sent or taken in, for saying what is new since."""
    if state.get("seq"):
        return _load(pid, f"sent-{state['seq']}") or {}
    return _load(pid, f"from-{state.get('from_source')}") or {}


def pending(db: DB, project: dict) -> dict:
    state = project["share"]
    base = _clean_codebook(_last_known(project["id"], state))
    return count_changes(base, export(db, project), state["source"])


def save(db: DB, project: dict, target: Path) -> str:
    """Write the file to send. Returns a name for it."""
    pid, state = project["id"], dict(project["share"])
    records = export(db, project)
    if not state["source"]:  # transcripts are the owner's: pass on exactly what came from them
        theirs = _load(pid, f"from-{state.get('from_source')}") or {}
        records = {p: r for p, r in records.items() if not is_transcript(p) and p != "project.json"
                   and ("/codings/" not in p or f"{p.rsplit('/codings/', 1)[0]}/info.json" in theirs)}
        records.update({p: r for p, r in theirs.items() if is_transcript(p) or p == "project.json"})
    state["seq"] += 1
    manifest = {"app": "Transcriber", "format": FORMAT, "project": pid, "sender": state["me"],
                "name": config.get_user_name(), "owner": state["owner"], "source": state["source"],
                "seq": state["seq"], "seen": state["seen"]}
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", dump(manifest))
        z.writestr("records.json", json.dumps(records, ensure_ascii=False))
        if state["source"] and state.get("audio"):
            for path, info in records.items():
                if not (path.endswith("/info.json") and info.get("audio")):
                    continue
                m = db.get_media(path.split("/")[1])
                copy = shared_audio_path(m)
                if not copy.exists():
                    try:
                        audio.compress(recording_path(m), copy)
                    except audio.AudioError as e:
                        raise ShareError(str(e))
                z.write(copy, f"audio/{m['id']}.m4a", compress_type=zipfile.ZIP_STORED)
    _save(pid, f"sent-{state['seq']}", records)
    state["sent"] = {**state["sent"], str(state["seq"]): dict(state["seen"])}
    for old in sorted(state["sent"], key=int)[:-KEPT]:
        del state["sent"][old]
        (_folder(pid) / f"sent-{old}.json").unlink(missing_ok=True)
    state["saved_at"] = time.time()
    db.update_project(pid, share=state)
    name = "".join(c for c in project["name"] if c not in '/\\:*?"<>|').strip() or "study"
    return f"{name} from {config.get_user_name()} {state['seq']}{EXTENSION}"


def read(path: Path) -> tuple[dict, dict]:
    """The manifest and records of a package, checked. Nothing in it is unpacked to disk by its own name."""
    try:
        with zipfile.ZipFile(path) as z:
            sizes = {i.filename: i.file_size for i in z.infolist()}
            if sizes.get("records.json", 0) > MAX_RECORDS or sizes.get("manifest.json", 0) > 100_000:
                raise ShareError("That file is too large.")
            manifest = json.loads(z.read("manifest.json"))
            raw = json.loads(z.read("records.json"))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        raise ShareError("That is not a Transcriber share file.")
    if (not isinstance(manifest, dict) or not isinstance(raw, dict) or manifest.get("app") != "Transcriber"
            or not isinstance(manifest.get("seen"), dict) or not isinstance(manifest.get("seq"), int)
            or not isinstance(manifest.get("sender"), str) or not manifest["sender"].replace("-", "").isalnum()):
        raise ShareError("That is not a Transcriber share file.")
    if manifest.get("format") not in range(1, FORMAT + 1):
        raise ShareError("That file was made by a newer version of the app. Update yours first.")
    return manifest, {p: r for p, r in raw.items() if PATHS.fullmatch(p) and isinstance(r, dict)}


def _take_audio(db: DB, pid: str, path: Path) -> int:
    """Copy out audio this computer has no recording for."""
    taken = 0
    with zipfile.ZipFile(path) as z:
        for info in z.infolist():
            mid = info.filename.removeprefix("audio/").removesuffix(".m4a")
            if info.filename != f"audio/{mid}.m4a" or info.file_size > MAX_AUDIO:
                continue
            m = db.get_media(mid) if mid.isalnum() else None
            if not m or m["project_id"] != pid or playable_path(m):
                continue
            part = shared_audio_path(m).with_suffix(".download")
            part.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as source, open(part, "wb") as out:
                shutil.copyfileobj(source, out)
            part.replace(shared_audio_path(m))
            taken += 1
    return taken


def _received(pid: str, state: dict, manifest: dict, records: dict) -> None:
    sender = manifest["sender"]
    _save(pid, f"from-{sender}", records)
    state["seen"] = {**state["seen"], sender: manifest["seq"]}
    state["from_seen"] = {**state.get("from_seen", {}), sender: int(manifest["seen"].get(state["me"], 0))}
    if manifest.get("source"):
        state["from_source"] = sender
    state["received_at"] = time.time()


def _common_ground(pid: str, state: dict, manifest: dict) -> dict:
    """The newest state that both you and the sender have had."""
    sender, mine_taken = manifest["sender"], int(manifest["seen"].get(state["me"], 0))
    ours = _load(pid, f"sent-{mine_taken}") if mine_taken else None  # what they took in from you
    theirs = _load(pid, f"from-{sender}")                            # what you took in from them
    if ours is not None and theirs is not None:
        if state["sent"].get(str(mine_taken), {}).get(sender, 0) >= state["seen"].get(sender, 0):
            return ours  # you saved that copy after taking theirs in, so it includes it
        return theirs if state.get("from_seen", {}).get(sender, 0) >= mine_taken else ours
    return ours if ours is not None else theirs if theirs is not None else {}


def take_in(db: DB, project: dict, path: Path, choices: dict | None = None) -> dict:
    """Combine a colleague's file with your copy."""
    pid, state = project["id"], dict(project["share"])
    manifest, records = read(path)
    if manifest.get("project") != pid:
        raise ShareError("That file belongs to a different project.")
    if manifest["sender"] == state["me"]:
        raise ShareError("That is a file you saved yourself.")
    if manifest["seq"] <= state["seen"].get(manifest["sender"], 0):
        raise ShareError("You have already taken in that file, or a newer one from the same person.")
    base = _clean_codebook(_common_ground(pid, state, manifest))
    theirs = _clean_codebook(records)
    mine = export(db, project)
    if not state["source"] and not manifest.get("source"):  # a colleague's copy of the transcripts may be old
        theirs = {**theirs, **{p: r for p, r in mine.items() if is_transcript(p)}}
    merged, clashes = merge(base, mine, theirs, state["source"], choices)
    if clashes:
        return {"clashes": describe(clashes, mine, theirs)}
    try:
        apply(db, project, merged, mine, {**base, **theirs, **mine}, state["source"])
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise ShareError(f"The file could not be read ({type(e).__name__}).")
    _received(pid, state, manifest, records)
    db.update_project(pid, share=state)
    changed = sum(mine.get(p) != merged.get(p) for p in set(mine) | set(merged) if p != "project.json")
    heard = 0 if state["source"] else _take_audio(db, pid, path)
    return {"received": changed, **({"audio_received": heard} if heard else {})}


def open_package(db: DB, path: Path) -> str:
    """Join a study someone sent you. Returns the project id."""
    manifest, records = read(path)
    meta = records.get("project.json")
    if not meta or meta.get("id") != manifest.get("project"):
        raise ShareError("That is not a Transcriber share file.")
    pid = join(db, meta)
    state = {"kind": "file", "owner": str(manifest.get("owner") or "")[:60], "me": new_id(), "source": False,
             "audio": False, "seq": 0, "seen": {}, "sent": {}}
    try:
        db.update_project(pid, share=state)
        apply(db, db.get_project(pid), records, {}, records, False)
        _received(pid, state, manifest, records)
        db.update_project(pid, share=state)
        _take_audio(db, pid, path)
    except (ShareError, KeyError, TypeError, ValueError, AttributeError) as e:
        db.delete_project(pid)
        shutil.rmtree(config.project_dir(pid), ignore_errors=True)
        raise e if isinstance(e, ShareError) else ShareError(f"The file could not be read ({type(e).__name__}).")
    if not config.has_user_name():
        config.save_user_name(config.get_user_name())
    return pid
