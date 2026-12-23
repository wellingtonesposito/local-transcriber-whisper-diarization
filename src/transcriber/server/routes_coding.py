"""Coding a transcript: putting codes on words of the revised copy, and taking them off."""
from __future__ import annotations

import time

from fastapi import HTTPException, Request

from .. import config
from ..core.codebook import new_id
from ..core.revision import Revision, RevisionError
from . import documents
from .routes_codes import body_of
from .web import Web


def register(web: Web) -> None:
    app = web.app

    def revision_of(mid: str) -> tuple[dict, Revision]:
        m = web.get_media_or_404(mid)
        rev = documents.load_revision(m) if m["status"] == "done" else None
        if rev is None:
            raise HTTPException(404, "No transcript yet")
        return m, rev

    def document(m: dict) -> dict:
        """Everything the coding view shows besides the transcript itself."""
        book = web.db.load_codebook(m["project_id"])
        codes = [{"id": c.id, "name": c.name, "parent_id": c.parent_id, "depth": depth, "path": list(book.path(c)),
                  "color": book.shown_color(c), "definition": c.definition} for c, depth in book.tree()]
        known = {c["id"] for c in codes}
        placed, unplaced = [], []
        for row in web.db.list_codings(m["id"]):
            if row["code_id"] not in known:
                continue
            item = {"id": row["id"], "code_id": row["code_id"], "memo": row["memo"], "by": row["created_by"],
                    "quote": row["quote"]}
            if row["placed"]:
                placed.append({**item, "words": row["words"], "start": row["start_time"], "end": row["end_time"]})
            elif row["lost"]:
                unplaced.append(item)
        return {"codes": codes, "sets": [{"id": s.id, "name": s.name, "code_ids": s.code_ids} for s in book.sets],
                "codings": placed, "unplaced": unplaced, "can_undo": documents.can_undo(m), "me": config.get_user_name()}

    def save(m: dict, rev: Revision) -> None:
        documents.save_revision(m, rev)
        web.db.refresh_codings(m["id"], rev.coding_spans())

    def coding_or_404(m: dict, cid: str) -> dict:
        row = next((r for r in web.db.list_codings(m["id"]) if r["id"] == cid), None)
        if row is None:
            raise HTTPException(404, "That coding no longer exists. Reload the page.")
        return row

    def log(m: dict, action: str, **detail) -> None:
        web.db.log(m["project_id"], config.get_user_name(), action, media=m["id"], **detail)

    def name_of(m: dict, code_id: str) -> str:
        return next((c.name for c in web.db.load_codebook(m["project_id"]).codes if c.id == code_id), "")

    def code_in_project(m: dict, code_id: str) -> None:
        if all(c.id != code_id for c in web.db.load_codebook(m["project_id"]).codes):
            raise HTTPException(400, "That code no longer exists. Reload the page.")

    @app.get("/api/media/{mid}/coding")
    def get_coding(mid: str):
        m, _ = revision_of(mid)
        return document(m)

    @app.post("/api/media/{mid}/codings")
    async def add_coding(mid: str, request: Request):
        b = await body_of(request)
        m, rev = revision_of(mid)
        code_id = str(b.get("code_id") or "")
        code_in_project(m, code_id)
        try:
            words = rev.span(int(b["start_id"]), int(b["start_word"]), int(b["end_id"]), int(b["end_word"]))
        except RevisionError as e:
            raise HTTPException(400, str(e))
        except (KeyError, TypeError, ValueError):
            raise HTTPException(400, "That selection is not valid.")
        ids = [w.id for w in words]
        same = next((r for r in web.db.list_codings(mid)
                     if r["placed"] and r["code_id"] == code_id and r["words"] == ids), None)
        if same:
            return {**document(m), "result": same["id"]}
        cid = new_id()
        web.db.add_coding(cid, m["project_id"], mid, code_id, config.get_user_name())
        rev.mark(cid, words)
        save(m, rev)
        log(m, "coded", code=name_of(m, code_id), coding=cid)
        return {**document(m), "result": cid}

    @app.patch("/api/media/{mid}/codings/{cid}")
    async def change_coding(mid: str, cid: str, request: Request):
        b = await body_of(request)
        m = web.get_media_or_404(mid)
        before = coding_or_404(m, cid)
        changes: dict = {}
        if "memo" in b:
            changes["memo"] = str(b["memo"] or "").strip()[:4000]
        if "code_id" in b and str(b["code_id"]) != before["code_id"]:
            code_in_project(m, str(b["code_id"]))
            if any(r["id"] != cid and r["placed"] and r["code_id"] == b["code_id"] and r["words"] == before["words"]
                   for r in web.db.list_codings(mid)):
                raise HTTPException(400, "Those words already have that code.")
            changes["code_id"] = str(b["code_id"])
            _, rev = revision_of(mid)
            documents.save_revision(m, rev, {cid: before["code_id"]})  # nothing on the words changes; Undo still can
        if changes:
            web.db.update_coding(cid, updated_by=config.get_user_name(), updated_at=time.time(), **changes)
        if "code_id" in changes:
            log(m, "recoded", old=name_of(m, before["code_id"]), new=name_of(m, changes["code_id"]), coding=cid)
        return document(m)

    @app.delete("/api/media/{mid}/codings/{cid}")
    def remove_coding(mid: str, cid: str):
        m, rev = revision_of(mid)
        row = coding_or_404(m, cid)
        if row["placed"]:
            rev.unmark(cid)
            save(m, rev)  # Undo puts it back
            log(m, "uncoded", code=name_of(m, row["code_id"]), coding=cid)
        else:
            web.db.update_coding(cid, lost=0)  # dismissed from the unplaced list
        return document(m)
