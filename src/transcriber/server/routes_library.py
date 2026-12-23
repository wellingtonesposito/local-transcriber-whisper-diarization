"""Looking after projects and files: rename, delete just the transcript, archive and pin."""
from __future__ import annotations

from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse

from . import documents
from .helpers import safe_filename
from .web import Web


def new_filename(current: str, wanted: str) -> str:
    """The name a user typed, keeping the recording's extension (exports are named from the part before it)."""
    suffix = Path(current).suffix
    name = wanted.replace("/", "-").replace("\\", "-").strip()
    if suffix and name.lower().endswith(suffix.lower()):
        name = name[: -len(suffix)].strip()
    name = safe_filename(name[:180]) if name else ""
    if not name.strip(". "):
        raise HTTPException(400, "Enter a name.")
    return name + suffix


def register(web: Web) -> None:
    app = web.app

    @app.patch("/api/media/{mid}")
    async def rename_media(mid: str, request: Request):
        m = web.get_media_or_404(mid)
        web.require_owner(m["project_id"])
        if m["kind"] == "survey":  # the name is the question; full stops in it are not an extension
            title = safe_filename(str((await request.json()).get("name") or "").replace("/", "-").strip()[:150])
            if not title.strip(". ") or title == "file":
                raise HTTPException(400, "Enter a name.")
            web.db.update_media(mid, filename=title)
            return {"filename": title}
        filename = new_filename(m["filename"], str((await request.json()).get("name") or ""))
        web.db.update_media(mid, filename=filename)  # the stored media file is named "original.*" and stays put
        return {"id": mid, "filename": filename}

    @app.delete("/api/media/{mid}/transcript")
    def delete_transcript(mid: str):
        m = web.get_media_or_404(mid)
        web.require_owner(m["project_id"])
        if m["kind"]:
            raise HTTPException(409, "This was imported, so there is nothing to transcribe again. Delete it instead.")
        if web.db.active_job_for_media(mid):
            raise HTTPException(409, "This file is being transcribed. Cancel that first.")
        if documents.load_original(m) is None:
            raise HTTPException(409, "There is no transcript to delete.")
        web.db.lose_codings(mid)  # kept, with their quotes, in the coding view's unplaced list
        documents.delete_transcript(m)
        web.db.update_media(mid, status="uploaded", stage="", progress=0, message="", error="", reviewed=0, coded=0,
                            bookmark=None, summary="", pinned=0, opened_at=None)
        return {"ok": True}

    @app.put("/api/media/{mid}/pinned")
    async def pin_media(mid: str, request: Request):
        web.get_media_or_404(mid)
        pinned = bool((await request.json()).get("pinned"))
        web.db.update_media(mid, pinned=int(pinned))
        return {"pinned": pinned}

    @app.put("/api/projects/{pid}/pinned")
    async def pin_project(pid: str, request: Request):
        web.get_project_or_404(pid)
        pinned = bool((await request.json()).get("pinned"))
        web.db.update_project(pid, pinned=int(pinned))
        return {"pinned": pinned}

    @app.put("/api/projects/{pid}/archived")
    async def archive_project(pid: str, request: Request):
        web.get_project_or_404(pid)
        archived = bool((await request.json()).get("archived"))
        web.db.update_project(pid, archived=int(archived))  # a flag only: nothing is moved or deleted
        return {"archived": archived}

    @app.get("/archived", response_class=HTMLResponse)
    def archived_page(request: Request):
        projects = [p for p in web.db.list_projects() if p["archived"]]
        return web.page(request, "archived.html", projects=projects, nav_page="archived")

    @app.get("/nav/work", response_class=HTMLResponse)
    def nav_work(request: Request):
        return web.page(request, "_nav_work.html")
