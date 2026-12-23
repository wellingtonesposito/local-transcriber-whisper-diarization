"""The codebook page: codes, subcodes and sets, and their import and export."""
from __future__ import annotations

import copy
from dataclasses import asdict

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from .. import config
from ..core import codebook_files
from ..core.codebook import PALETTE, Codebook, CodebookError
from .helpers import content_disposition, safe_filename
from .web import Web

MAX_IMPORT = 2 * 1024 * 1024
READERS = {"qdc": codebook_files.read_qdc, "csv": codebook_files.read_csv}
EXPORTS = {"qdc": "application/xml", "csv": "text/csv",
           "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


async def body_of(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "That request is not valid.")
    if not isinstance(body, dict):
        raise HTTPException(400, "That request is not valid.")
    return body


def register(web: Web) -> None:
    app = web.app

    def document(pid: str, book: Codebook | None = None) -> dict:
        book = book or web.db.load_codebook(pid)
        uses = web.db.coding_counts(pid)
        codes = [{**asdict(c), "depth": depth, "path": list(book.path(c)), "shown_color": book.shown_color(c),
                  "uses": uses.get(c.id, 0)} for c, depth in book.tree()]
        others = [{"id": p["id"], "name": p["name"], "codes": p["n_codes"]}
                  for p in web.db.list_projects() if p["id"] != pid and p["n_codes"]]
        return {"codes": codes, "sets": [asdict(s) for s in book.sets], "palette": PALETTE, "others": others}

    def names(pid: str) -> dict:
        """Each code's name and parent, for noting what a change did."""
        return {c.id: (c.name, c.parent_id) for c in web.db.load_codebook(pid).codes}

    def log(pid: str, action: str, **detail) -> None:
        web.db.log(pid, config.get_user_name(), action, **detail)

    def change(pid: str, apply) -> dict:
        web.get_project_or_404(pid)
        try:
            with web.db.editing_codebook(pid) as book:
                result = apply(book)
        except CodebookError as e:
            raise HTTPException(400, str(e))
        return {**document(pid), "result": result}

    @app.get("/projects/{pid}/codebook", response_class=HTMLResponse)
    def codebook_page(request: Request, pid: str):
        return web.page(request, "codebook.html", project=web.get_project_or_404(pid), nav_sub="codebook")

    @app.get("/api/projects/{pid}/codebook")
    def get_codebook(pid: str):
        web.get_project_or_404(pid)
        return document(pid)

    # ---- codes ------------------------------------------------------------------------------
    @app.post("/api/projects/{pid}/codes")
    async def add_code(pid: str, request: Request):
        body = await body_of(request)
        out = change(pid, lambda book: book.add(str(body.get("name") or ""), body.get("parent_id"),
                                                config.get_user_name(), body.get("color")).id)
        log(pid, "code_added", name=names(pid)[out["result"]][0])
        return out

    @app.patch("/api/projects/{pid}/codes/{cid}")
    async def update_code(pid: str, cid: str, request: Request):
        body = await body_of(request)
        by = config.get_user_name()

        def apply(book: Codebook) -> None:
            if "before" in body:  # dragged to a particular spot
                book.place(cid, body.get("parent_id"), body["before"], by)
            elif "parent_id" in body:
                book.move(cid, body["parent_id"], by)
            changes = {k: v for k, v in body.items() if k not in ("parent_id", "before")}
            if changes:
                book.update(cid, changes, by)

        web.get_project_or_404(pid)
        before = names(pid).get(cid)
        out = change(pid, apply)
        after = names(pid).get(cid)
        if before and after:
            if before[0] != after[0]:
                log(pid, "code_renamed", old=before[0], new=after[0])
            if before[1] != after[1]:
                log(pid, "code_moved", name=after[0])
        return out

    @app.delete("/api/projects/{pid}/codes/{cid}")
    def delete_code(pid: str, cid: str):
        web.get_project_or_404(pid)
        gone = names(pid).get(cid)
        change(pid, lambda book: book.delete(cid, config.get_user_name()))
        web.db.delete_codings_of(pid, cid)
        web.db.replace_theme_code(pid, cid, None)
        log(pid, "code_deleted", name=gone[0])
        return document(pid)

    @app.post("/api/projects/{pid}/codes/{cid}/merge")
    async def merge_code(pid: str, cid: str, request: Request):
        body = await body_of(request)
        into = str(body.get("into") or "")
        web.get_project_or_404(pid)
        before = names(pid)
        change(pid, lambda book: book.merge(cid, into, config.get_user_name()))
        web.db.reassign_codings(pid, cid, into)
        web.db.replace_theme_code(pid, cid, into)
        log(pid, "code_merged", old=before[cid][0], new=before[into][0])
        return document(pid)

    # ---- sets -------------------------------------------------------------------------------
    def code_ids(body: dict) -> list[str]:
        ids = body.get("code_ids") or []
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise HTTPException(400, "That request is not valid.")
        return ids

    @app.post("/api/projects/{pid}/sets")
    async def add_set(pid: str, request: Request):
        body = await body_of(request)
        ids = code_ids(body)
        return change(pid, lambda book: book.add_set(str(body.get("name") or ""), ids, config.get_user_name()).id)

    @app.patch("/api/projects/{pid}/sets/{sid}")
    async def update_set(pid: str, sid: str, request: Request):
        body = await body_of(request)
        if "code_ids" in body:
            code_ids(body)
        return change(pid, lambda book: book.update_set(sid, body))

    @app.delete("/api/projects/{pid}/sets/{sid}")
    def delete_set(pid: str, sid: str):
        return change(pid, lambda book: book.delete_set(sid))

    # ---- import and export ------------------------------------------------------------------
    def bring_in(pid: str, codes, sets, apply: bool) -> dict:
        """Preview an import (on a throwaway copy), or carry it out."""
        def merge(book: Codebook) -> dict:
            return book.merge_import(codes, sets, config.get_user_name())

        if apply:
            had = len(names(pid))
            out = change(pid, merge)
            if len(names(pid)) > had:
                log(pid, "codes_imported", count=len(names(pid)) - had)
            return out
        try:
            return {"result": merge(copy.deepcopy(web.db.load_codebook(pid)))}
        except CodebookError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/projects/{pid}/codebook/import")
    async def import_codebook(pid: str, request: Request, kind: str, apply: bool = False):
        web.get_project_or_404(pid)
        if kind not in READERS:
            raise HTTPException(415, "Choose a .qdc or .csv file.")
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_IMPORT:
                raise HTTPException(413, "That file is too large for a codebook.")
        try:
            codes, sets = READERS[kind](bytes(data))
        except CodebookError as e:
            raise HTTPException(400, str(e))
        return bring_in(pid, codes, sets, apply)

    @app.post("/api/projects/{pid}/codebook/copy")
    async def copy_codebook(pid: str, request: Request):
        web.get_project_or_404(pid)
        body = await body_of(request)
        source = str(body.get("from") or "")
        web.get_project_or_404(source)
        codes, sets = web.db.load_codebook(source).as_import()
        return bring_in(pid, codes, sets, bool(body.get("apply")))

    @app.get("/projects/{pid}/codebook.{fmt}")
    def export_codebook(pid: str, fmt: str):
        p = web.get_project_or_404(pid)
        if fmt not in EXPORTS:
            raise HTTPException(404, "Unknown export format")
        book = web.db.load_codebook(pid)
        try:
            if fmt == "qdc":
                data = codebook_files.to_qdc(book)
            elif fmt == "csv":
                data = codebook_files.to_csv(book)
            else:
                data = codebook_files.to_docx(book, p["name"])
        except CodebookError as e:
            raise HTTPException(409, str(e))
        name = f"{safe_filename(p['name'])}_codebook.{fmt}"
        return Response(data, media_type=EXPORTS[fmt], headers={"Content-Disposition": content_disposition(name)})

    @app.put("/api/setup/name")
    async def set_name(request: Request):
        config.save_user_name(str((await body_of(request)).get("name") or ""))
        return {"name": config.get_user_name()}
