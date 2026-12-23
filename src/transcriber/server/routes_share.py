"""Sharing a project through a private GitHub repository, and attaching recordings that travel separately."""
from __future__ import annotations

import hashlib
import os

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse

from . import documents, sharing
from .helpers import safe_filename
from .hub import ShareError, user_name
from .routes_codes import body_of
from .web import Web


def register(web: Web) -> None:
    app = web.app

    def study(pid: str) -> sharing.Study:
        p = web.get_project_or_404(pid)
        if not p["share"]:
            raise HTTPException(409, "This project is not shared.")
        return sharing.Study(web.db, app.state.hub, p)

    def one_at_a_time(pid: str, action):
        lock = sharing._locks[pid]
        if not lock.acquire(blocking=False):
            raise HTTPException(409, "Still busy with the last request. Try again in a moment.")
        try:
            return action()
        finally:
            lock.release()

    def choices_of(body: dict) -> dict:
        choices = body.get("choices") or {}
        if not isinstance(choices, dict) or not all(isinstance(v, dict) for v in choices.values()):
            raise HTTPException(400, "That request is not valid.")
        return choices

    def status(pid: str) -> dict:
        p = web.get_project_or_404(pid)
        tools = app.state.hub.status()
        out = {"shared": bool(p["share"]), "tools": tools,
               "suggested": safe_filename(p["name"]).lower().replace(" ", "-")}
        if not p["share"]:
            return out
        s = study(pid)
        repo = s.state["repo"]
        out.update(repo=repo, url=app.state.hub.web_url(repo), owner=s.state["owner"], me=s.state["me"],
                   is_owner=s.owner, synced_at=s.state.get("synced_at"), private=None, people=[], invited=[],
                   audio=bool(s.state.get("audio")), journal=bool(s.state.get("journal")),
                   pending=None, problem="")
        try:
            out["pending"] = s.pending()
            out["private"] = app.state.hub.is_private(repo)
            if s.owner:
                out.update(app.state.hub.people(repo))
        except ShareError as e:  # offline, or signed out: show what is known
            out["problem"] = str(e)
        return out

    # ---- pages ------------------------------------------------------------------------------
    @app.get("/projects/{pid}/share", response_class=HTMLResponse)
    def share_page(request: Request, pid: str):
        return web.page(request, "share.html", project=web.get_project_or_404(pid), nav_sub="share")

    @app.get("/api/projects/{pid}/share")
    def get_status(pid: str):
        return status(pid)

    # ---- starting, people, Get and Send ------------------------------------------------------
    @app.post("/api/projects/{pid}/share")
    async def start_sharing(pid: str, request: Request):
        body = await body_of(request)
        p = web.get_project_or_404(pid)
        if p["share"]:
            raise HTTPException(409, "This project is already shared.")
        if body.get("allowed") is not True:
            raise HTTPException(400, "Confirm that this study's data may be stored on GitHub.")

        def run():
            one_at_a_time(pid, lambda: sharing.share_project(web.db, app.state.hub, p, body.get("name"),
                                                             body.get("audio") is True))
            return status(pid)

        return await run_in_threadpool(run)

    @app.put("/api/projects/{pid}/share/audio")
    async def share_audio(pid: str, request: Request):
        """Turn sharing audio on or off. It takes effect the next time changes are sent."""
        on = (await body_of(request)).get("on") is True

        def run():
            def save():
                s = study(pid)
                if not s.owner:
                    raise HTTPException(403, "Only the computer that shared the project can change this.")
                web.db.update_project(pid, share={**s.state, "audio": on})

            one_at_a_time(pid, save)
            return status(pid)

        return await run_in_threadpool(run)

    @app.put("/api/projects/{pid}/share/journal")
    async def share_journal(pid: str, request: Request):
        """Whether your own journal travels with your changes. Each person decides for theirs."""
        on = (await body_of(request)).get("on") is True

        def run():
            def save():
                web.db.update_project(pid, share={**study(pid).state, "journal": on})

            one_at_a_time(pid, save)
            return status(pid)

        return await run_in_threadpool(run)

    @app.post("/api/projects/{pid}/share/people")
    async def add_person(pid: str, request: Request):
        name = str((await body_of(request)).get("username") or "")

        def run():
            s = study(pid)
            if not s.owner:
                raise HTTPException(403, "Only the person who shared the project can add people.")
            app.state.hub.add_person(s.state["repo"], user_name(name))
            return status(pid)

        return await run_in_threadpool(run)

    @app.post("/api/projects/{pid}/share/get")
    async def get_changes(pid: str, request: Request):
        choices = choices_of(await body_of(request))
        result = await run_in_threadpool(one_at_a_time, pid, lambda: study(pid).get(choices))
        return {**result, "status": await run_in_threadpool(status, pid)}

    @app.post("/api/projects/{pid}/share/send")
    async def send_changes(pid: str, request: Request):
        body = await body_of(request)
        choices = choices_of(body)
        result = await run_in_threadpool(one_at_a_time, pid, lambda: study(pid).send(str(body.get("note") or ""), choices))
        return {**result, "status": await run_in_threadpool(status, pid)}

    @app.delete("/api/projects/{pid}/share")
    def stop_sharing(pid: str):
        """Forget the link on this computer. The repository on GitHub is left as it is."""
        s = study(pid)
        if not s.owner:
            raise HTTPException(403, "To leave a project someone shared with you, delete it from your computer.")
        web.db.update_project(pid, share=None)
        return status(pid)

    @app.post("/api/shared/open")
    async def open_project(request: Request):
        address = str((await body_of(request)).get("repo") or "")
        pid = await run_in_threadpool(one_at_a_time, "_open", lambda: sharing.open_shared(web.db, app.state.hub, address))
        return {"project_id": pid}

    # ---- recordings -------------------------------------------------------------------------
    @app.put("/api/media/{mid}/recording")
    async def attach_recording(mid: str, request: Request):
        """A recording received outside the repository: accepted only if it is exactly the one transcribed."""
        m = web.get_media_or_404(mid)
        target = sharing.recording_path(m)
        if target.exists():
            raise HTTPException(409, "This file already has its recording.")
        expected = sharing.recording_hash(m)
        if not expected:
            raise HTTPException(409, "This project does not say which recording this is.")
        documents.folder(m).mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        digest, size = hashlib.sha256(), 0
        try:
            with open(part, "wb") as f:
                async for chunk in request.stream():
                    size += len(chunk)
                    if m["size"] and size > m["size"]:
                        break
                    digest.update(chunk)
                    await run_in_threadpool(f.write, chunk)
            if digest.hexdigest() != expected:
                raise HTTPException(400, "That is a different file from the one that was transcribed.")
            os.replace(part, target)
        finally:
            part.unlink(missing_ok=True)
        return {"ok": True}
