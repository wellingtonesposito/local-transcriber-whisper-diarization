"""Sharing a project (a private GitHub repository, a shared folder, or a file sent by hand), and attaching
recordings that travel separately."""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse
from starlette.background import BackgroundTask

from .. import config
from . import documents, packages, sharing
from .helpers import content_disposition, safe_filename
from .hub import ShareError, user_name
from .routes_codes import body_of
from .web import Web


def register(web: Web) -> None:
    app = web.app

    def study(pid: str) -> sharing.Study:
        p = web.get_project_or_404(pid)
        if not p["share"] or p["share"].get("kind") == "file":
            raise HTTPException(409, "This project is not shared through GitHub or a folder.")
        return sharing.Study(web.db, app.state.hub, p)

    def one_at_a_time(pid: str, action):
        lock = sharing._locks[pid]
        if not lock.acquire(blocking=False):
            raise HTTPException(409, "Still busy with the last request. Try again in a moment.")
        try:
            return action()
        finally:
            lock.release()

    def shared(pid: str) -> dict:
        share = web.get_project_or_404(pid)["share"]
        if not share:
            raise HTTPException(409, "This project is not shared.")
        return share

    def choices_of(body: dict) -> dict:
        choices = body.get("choices") or {}
        if not isinstance(choices, dict) or not all(isinstance(v, dict) for v in choices.values()):
            raise HTTPException(400, "That request is not valid.")
        return choices

    def kind_of(share: dict) -> str:
        return share.get("kind") or "github"

    def cloud_folders() -> list[str]:
        """Folders that a sync service keeps, offered as places to share through."""
        home = Path.home()
        found = [*(home / "Library" / "CloudStorage").glob("*"), *home.glob("OneDrive*"), home / "Dropbox", home / "Box",
                 home / "Library" / "Mobile Documents" / "com~apple~CloudDocs"]
        return [str(p) for p in found if p.is_dir()][:8]

    def status(pid: str) -> dict:
        p = web.get_project_or_404(pid)
        share = p["share"]
        kind = kind_of(share) if share else None
        out = {"shared": bool(share), "kind": kind, "suggested": safe_filename(p["name"]).lower().replace(" ", "-")}
        if not share or kind == "github":
            out["tools"] = app.state.hub.status()
        if not share:
            return {**out, "folders": cloud_folders(), "folder_name": safe_filename(p["name"])}
        out.update(owner=share["owner"], is_owner=share["source"], synced_at=share.get("synced_at"),
                   audio=bool(share.get("audio")), journal=bool(share.get("journal")), pending=None, problem="")
        if kind == "file":
            out.update(saved_at=share.get("saved_at"), received_at=share.get("received_at"),
                       pending=packages.pending(web.db, p))
            return out
        s = study(pid)
        try:
            out["pending"] = s.pending()
            if kind == "folder":
                out["path"] = share["path"]
                conflicts = s.remote.conflicted()
                if conflicts:
                    out["problem"] = ("The folder has copies the sync service made when two people wrote at once, "
                                      "which the app ignores: " + ", ".join(conflicts))
            else:
                repo = share["repo"]
                out.update(repo=repo, url=app.state.hub.web_url(repo), me=share["me"], private=None, people=[], invited=[])
                out["private"] = app.state.hub.is_private(repo)
                if s.owner:
                    out.update(app.state.hub.people(repo))
        except ShareError as e:  # offline, signed out, or the folder is missing: show what is known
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
        method = body.get("method") or "github"
        if method not in ("github", "folder", "file"):
            raise HTTPException(400, "That request is not valid.")
        if body.get("allowed") is not True:
            raise HTTPException(400, "Confirm that this study's data may be shared this way.")

        def run():
            with_audio = body.get("audio") is True
            if method == "github":
                start = lambda: sharing.share_project(web.db, app.state.hub, p, body.get("name"), with_audio)  # noqa: E731
            elif method == "folder":
                start = lambda: sharing.share_folder(web.db, app.state.hub, p, body.get("path"), with_audio)  # noqa: E731
            else:
                start = lambda: packages.start(web.db, p, with_audio)  # noqa: E731
            one_at_a_time(pid, start)
            return status(pid)

        return await run_in_threadpool(run)

    @app.put("/api/projects/{pid}/share/audio")
    async def share_audio(pid: str, request: Request):
        """Turn sharing audio on or off. It takes effect the next time changes are sent."""
        on = (await body_of(request)).get("on") is True

        def run():
            def save():
                share = shared(pid)
                if not share["source"]:
                    raise HTTPException(403, "Only the computer that shared the project can change this.")
                web.db.update_project(pid, share={**share, "audio": on})

            one_at_a_time(pid, save)
            return status(pid)

        return await run_in_threadpool(run)

    @app.put("/api/projects/{pid}/share/journal")
    async def share_journal(pid: str, request: Request):
        """Whether your own journal travels with your changes. Each person decides for theirs."""
        on = (await body_of(request)).get("on") is True

        def run():
            def save():
                web.db.update_project(pid, share={**shared(pid), "journal": on})

            one_at_a_time(pid, save)
            return status(pid)

        return await run_in_threadpool(run)

    @app.post("/api/projects/{pid}/share/people")
    async def add_person(pid: str, request: Request):
        name = str((await body_of(request)).get("username") or "")

        def run():
            s = study(pid)
            if not s.owner or s.kind != "github":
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
        """Forget the link on this computer. The repository, folder or files already sent are left as they are."""
        if not shared(pid)["source"]:
            raise HTTPException(403, "To leave a project someone shared with you, delete it from your computer.")
        web.db.update_project(pid, share=None)
        shutil.rmtree(config.data_dir() / "shared" / pid, ignore_errors=True)
        return status(pid)

    @app.post("/api/shared/open")
    async def open_project(request: Request):
        body = await body_of(request)
        address, path = str(body.get("repo") or ""), str(body.get("path") or "")

        def run():
            if path:
                return sharing.open_folder(web.db, app.state.hub, path)
            return sharing.open_shared(web.db, app.state.hub, address)

        return {"project_id": await run_in_threadpool(one_at_a_time, "_open", run)}

    # ---- sharing by file ---------------------------------------------------------------------
    async def receive(request: Request, target: Path) -> None:
        """Stream an uploaded share file to disk."""
        target.parent.mkdir(parents=True, exist_ok=True)
        size = 0
        with open(target, "wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > packages.MAX_AUDIO + packages.MAX_RECORDS:
                    raise HTTPException(413, "That file is too large.")
                await run_in_threadpool(f.write, chunk)

    def by_file(pid: str) -> dict:
        p = web.get_project_or_404(pid)
        if not p["share"] or p["share"].get("kind") != "file":
            raise HTTPException(409, "This project is not shared by file.")
        return p

    @app.post("/api/shared/open-file")
    async def open_file(request: Request):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "incoming.transcriber"
            await receive(request, path)
            pid = await run_in_threadpool(one_at_a_time, "_open", lambda: packages.open_package(web.db, path))
        return {"project_id": pid}

    @app.post("/api/projects/{pid}/share/file")
    async def save_file(pid: str):
        """The file to send to a colleague."""
        by_file(pid)
        handle, path = tempfile.mkstemp(suffix=packages.EXTENSION)
        os.close(handle)
        try:
            name = await run_in_threadpool(one_at_a_time, pid, lambda: packages.save(web.db, by_file(pid), Path(path)))
        except BaseException:
            os.unlink(path)
            raise
        return FileResponse(path, media_type="application/zip", headers={"Content-Disposition": content_disposition(name)},
                            background=BackgroundTask(os.unlink, path))

    def incoming(pid: str) -> Path:
        return config.data_dir() / "shared" / pid / f"incoming{packages.EXTENSION}"

    async def take_in(pid: str, choices: dict) -> dict:
        result = await run_in_threadpool(one_at_a_time, pid,
                                         lambda: packages.take_in(web.db, by_file(pid), incoming(pid), choices))
        if "clashes" not in result:
            incoming(pid).unlink(missing_ok=True)
        return {**result, "status": await run_in_threadpool(status, pid)}

    @app.post("/api/projects/{pid}/share/file/import")
    async def import_file(pid: str, request: Request):
        by_file(pid)
        await receive(request, incoming(pid))
        try:
            return await take_in(pid, {})
        except BaseException:
            incoming(pid).unlink(missing_ok=True)
            raise

    @app.post("/api/projects/{pid}/share/file/apply")
    async def apply_file(pid: str, request: Request):
        """Finish taking in the last file, with the choices made about what both changed."""
        choices = choices_of(await body_of(request))
        by_file(pid)
        if not incoming(pid).exists():
            raise HTTPException(409, "Choose the file again.")
        return await take_in(pid, choices)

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
