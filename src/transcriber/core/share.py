"""A shared study as files, and how two people's changes to it are combined.

Every record (a code, a set, a coding, a theme, a note, a transcript) is one JSON file. Changes are combined by comparing three
versions of each record - as last synced, yours, and theirs - field by field, so two people can work on different
things without anything clashing, and git never has to merge a file.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, fields

from .codebook import Code, Codebook, CodeSet

FORMAT = 2  # 2 added themes, notes and history; earlier versions of the app refuse to open it
_ID = r"[0-9a-f-]{1,40}"
_MID = r"[0-9a-f]{6,40}"
# The only files read from a shared repository. Anything else in it is ignored.
PATHS = re.compile(
    rf"project\.json|codebook/(codes|sets)/{_ID}\.json|transcripts/{_MID}/(info|transcript|revision)\.json"
    rf"|(themes|notes|history)/{_ID}\.json"
    rf"|transcripts/{_MID}/codings/{_ID}\.json")
_SILENT = ("updated_at", "updated_by", "position")          # not worth asking anyone about
_FOLLOWS_TEXT = ("words", "quote", "start", "end", "speaker")  # follows the owner's transcript
TEXT_FIELDS = ("name", "definition", "include_when", "exclude_when", "example", "memo", "description", "concept", "text")

Records = dict  # path -> dict


def dump(record: dict) -> bytes:
    return (json.dumps(record, sort_keys=True, indent=1, ensure_ascii=False) + "\n").encode("utf-8")


def is_transcript(path: str) -> bool:
    return path.startswith("transcripts/") and "/codings/" not in path


def _merge_members(base: list, mine: list, theirs: list) -> list:
    """A set's codes: keep what either side added, drop what either side removed."""
    removed = (set(base) - set(mine)) | (set(base) - set(theirs))
    return [c for c in dict.fromkeys([*mine, *theirs]) if c not in removed]


def merge(base: Records, mine: Records, theirs: Records, owner: bool, choices: dict | None = None) -> tuple[Records, list]:
    """Combine `mine` and `theirs`, both descended from `base`.

    Transcripts belong to the owner, so their side always wins. Returns the result and the clashes still to be
    decided; `choices` (path -> {"side": "mine"|"theirs", "fields": {name: text}}) decides them.
    """
    choices = choices or {}
    result: Records = {}
    clashes: list[dict] = []
    for path in sorted(set(base) | set(mine) | set(theirs)):
        b, m, t = base.get(path), mine.get(path), theirs.get(path)
        choice = choices.get(path) or {}
        if m == t:
            value = m
        elif is_transcript(path) or path == "project.json":
            value = m if owner else t
        elif m == b:
            value = t
        elif t == b:
            value = m
        elif m is None or t is None:  # removed on one side, changed on the other
            if choice.get("side") not in ("mine", "theirs"):
                clashes.append({"path": path, "removed": "mine" if m is None else "theirs", "record": t or m, "fields": {}})
            value = m if choice.get("side") == "mine" else t
        else:
            value, differing = {}, {}
            for key in dict.fromkeys([*m, *t]):
                mk, tk, bk = m.get(key), t.get(key), (b or {}).get(key)
                if mk == tk:
                    value[key] = mk
                elif key == "code_ids":
                    value[key] = _merge_members(bk or [], mk or [], tk or [])
                elif b is not None and mk == bk:
                    value[key] = tk
                elif b is not None and tk == bk:
                    value[key] = mk
                elif key in _FOLLOWS_TEXT:
                    value[key] = mk if owner else tk
                elif key in _SILENT:
                    value[key] = tk
                else:
                    differing[key] = (mk, tk)
                    value[key] = mk if choice.get("side") == "mine" else tk
            if differing:
                if choice.get("side") not in ("mine", "theirs"):
                    clashes.append({"path": path, "removed": None, "record": m, "fields": differing})
                edited = choice.get("fields")
                if isinstance(edited, dict):  # a combined text typed by the user
                    for key, text in edited.items():
                        if key in differing and key in TEXT_FIELDS and isinstance(text, str) and text.strip():
                            value[key] = text.strip()[:4000]
        if value is not None:
            result[path] = value
    return result, clashes


# ------------------------------------------------------------------ codebook records
def _build(cls, record: dict):
    known = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in record.items() if k in known})


def codebook_records(book: Codebook) -> Records:
    records = {f"codebook/codes/{c.id}.json": asdict(c) for c in book.codes}
    records.update({f"codebook/sets/{s.id}.json": asdict(s) for s in book.sets})
    return records


def codebook_from(records: Records, known: Records) -> tuple[Codebook, dict[str, str]]:
    """The codebook in `records`, put right where two people's changes don't fit together.

    A code that someone's coding still uses is brought back from `known` (every version seen); a code whose parent
    is gone, or that ends up inside itself, moves to the top; two codes with the same name in the same place become
    one. Returns the codebook and {removed code id: the code its codings now belong to}.
    """
    codes = {r["id"]: _build(Code, r) for p, r in records.items() if p.startswith("codebook/codes/")}
    used = {r["code_id"] for p, r in records.items() if "/codings/" in p}
    wanted = list(used)
    while wanted:  # restore used codes, and the parents they sat under
        code_id = wanted.pop()
        record = known.get(f"codebook/codes/{code_id}.json")
        if code_id not in codes and record:
            codes[code_id] = _build(Code, record)
        if code_id in codes and codes[code_id].parent_id and codes[code_id].parent_id not in codes:
            wanted.append(codes[code_id].parent_id)
    for c in codes.values():
        if c.parent_id not in codes:
            c.parent_id = None
    for c in sorted(codes.values(), key=lambda c: c.id):
        seen, step = {c.id}, c
        while step.parent_id:
            if step.parent_id in seen:
                c.parent_id = None
                break
            seen.add(step.parent_id)
            step = codes[step.parent_id]
    sets = [_build(CodeSet, r) for p, r in records.items() if p.startswith("codebook/sets/")]
    for s in sets:
        s.code_ids = [c for c in s.code_ids if c in codes]
    book = Codebook(list(codes.values()), sorted(sets, key=lambda s: (s.created_at, s.id)))

    merged: dict[str, str] = {}
    while True:
        seen_names: dict[tuple, Code] = {}
        twin = None
        for c in sorted(book.codes, key=lambda c: (c.created_at, c.id)):
            key = (c.parent_id, c.name.casefold())
            if key in seen_names:
                twin = (c, seen_names[key])
                break
            seen_names[key] = c
        if not twin:
            return book, merged
        book.merge(twin[0].id, twin[1].id)
        merged = {old: (twin[1].id if new == twin[0].id else new) for old, new in merged.items()}
        merged[twin[0].id] = twin[1].id
