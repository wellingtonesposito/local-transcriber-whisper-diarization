"""FastAPI application: pages (Jinja + HTMX), JSON/API routes, SSE, uploads and exports."""
from __future__ import annotations

import asyncio
import json
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .. import __version__, config
from ..core import audio, device
from ..exporters import get_exporters
from . import routes_codes, routes_coding, routes_excerpts, routes_imports, routes_library, routes_review, routes_search, routes_share, routes_themes
from .db import DB, new_id
from .events import EventBus
from .hub import GitHub, ShareError
from .helpers import (LANGUAGES, MEDIA_EXTS, MODEL_SIZES, VIDEO_EXTS, clean_settings, export_options, fmt_duration,
                      fmt_hm, fmt_size, safe_filename)
from .jobs import JobManager
from .runner import ProcessRunner
from .web import Web

HERE = Path(__file__).parent
ALLOWED_HOSTS = {"localhost", "127.0.0.1", "[::1]", "testserver"}


def asset_url(name: str) -> str:
    """URL of a file in static/ that changes when the file does.

    Without this a browser can go on using its saved copy of a stylesheet or script after an update.
    """
    return f"/static/{name}?v={(HERE / 'static' / name).stat().st_mtime_ns}"


# ------------------------------------------------------------------ app factory
def create_app(runner=None, data_path: Path | None = None, hub=None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        d = data_path or config.data_dir()
        app.state.db = DB(d / "app.db")
        app.state.bus = EventBus()
        app.state.runner = runner or ProcessRunner(str(d))
        app.state.jobs = JobManager(app.state.db, app.state.bus, app.state.runner)
        app.state.jobs.start()
        yield
        app.state.jobs.stop()

    app = FastAPI(title="Transcriber", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    templates.env.filters["duration"] = fmt_duration
    templates.env.filters["filesize"] = fmt_size
    templates.env.filters["hm"] = fmt_hm
    templates.env.globals["asset"] = asset_url
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    # --- security: local-only, same-origin ----------------------------------------------
    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = request.headers.get("host", "")
        hostname = host.split("]")[0] + "]" if host.startswith("[") else host.split(":")[0]
        if hostname not in ALLOWED_HOSTS:  # blocks DNS-rebinding
            return Response("Forbidden host", status_code=400)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin and urlparse(origin).netloc != host:  # blocks cross-site form posts / fetches
                return Response("Cross-origin request blocked", status_code=403)
        return await call_next(request)

    app.state.hub = hub or GitHub()

    web = Web(app, templates)
    db, page, nav_ctx = lambda: web.db, web.page, web.nav_ctx
    get_project_or_404, get_media_or_404 = web.get_project_or_404, web.get_media_or_404

    # --- pages -----------------------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        projects = [p for p in db().list_projects() if not p["archived"]]
        return page(request, "projects.html", projects=projects, nav_page="projects")

    @app.post("/projects")
    async def create_project(request: Request):
        form = await request.form()
        name = str(form.get("name") or "").strip()
        if not name:
            raise HTTPException(400, "Project name is required")
        p = db().create_project(name[:120], str(form.get("description") or "")[:500])
        config.project_dir(p["id"]).mkdir(parents=True, exist_ok=True)
        return RedirectResponse(f"/projects/{p['id']}", status_code=303)

    def project_ctx(p: dict) -> dict:
        settings = clean_settings(p["settings"])
        media = [m for m in db().list_media(p["id"]) if not m["kind"]]  # imports live on the Transcripts screen
        pending = sum(m["status"] in ("uploaded", "failed", "cancelled") for m in media)
        done_ids = [m["id"] for m in media if m["status"] == "done"]
        return {"project": p, "media": media, "settings": settings, "pending": pending, "video_exts": VIDEO_EXTS,
                "done_ids": done_ids, "copy_counts": db().export_counts(p["id"]),
                "coded_counts": db().coding_counts(p["id"], by="media_id"),
                "model_sizes": MODEL_SIZES, "languages": LANGUAGES, "exporters": get_exporters().values(),
                "has_token": config.has_hf_token(), "extensions": sorted(MEDIA_EXTS)}

    @app.get("/projects/{pid}", response_class=HTMLResponse)
    def project_page(request: Request, pid: str):
        return page(request, "project.html", nav_sub="recordings", **project_ctx(get_project_or_404(pid)))

    @app.get("/projects/{pid}/files", response_class=HTMLResponse)
    def files_fragment(request: Request, pid: str):
        return page(request, "_files.html", **project_ctx(get_project_or_404(pid)))

    @app.post("/projects/{pid}/delete")
    def delete_project(pid: str):
        get_project_or_404(pid)
        for m in db().list_media(pid):
            app.state.jobs.cancel(m["id"])
        db().delete_project(pid)
        shutil.rmtree(config.project_dir(pid), ignore_errors=True)
        shutil.rmtree(config.data_dir() / "shared" / pid, ignore_errors=True)  # the local clone only
        return RedirectResponse("/", status_code=303)

    @app.get("/setup", response_class=HTMLResponse)
    async def setup_page(request: Request):
        return page(request, "setup.html", nav_page="setup", **(await run_in_threadpool(setup_status)))

    def setup_status() -> dict:
        info = device.detect()
        try:
            ffmpeg = audio.ffmpeg_exe()
        except audio.AudioError:
            ffmpeg = None
        cached = False
        try:
            from huggingface_hub import try_to_load_from_cache

            cached = isinstance(try_to_load_from_cache("pyannote/speaker-diarization-3.1", "config.yaml"), str)
        except Exception:
            pass
        return {"info": info, "ffmpeg": ffmpeg, "has_token": config.has_hf_token(), "diar_cached": cached,
                "data_dir": str(config.data_dir()), "user_name": config.get_user_name(), "github": app.state.hub.status()}

    # --- JSON API: setup ---------------------------------------------------------------------
    @app.post("/api/setup/token")
    async def set_token(request: Request):
        token = str((await request.json()).get("token") or "").strip()
        if not token:
            config.clear_hf_token()
            return {"ok": True, "has_token": False}
        if not token.startswith("hf_") or len(token) < 10:
            raise HTTPException(400, "That does not look like a Hugging Face token (it should start with hf_).")
        config.save_hf_token(token)
        return {"ok": True, "has_token": True}

    @app.post("/api/setup/test-token")
    async def test_token():
        def check():
            token = config.get_hf_token()
            if not token:
                return {"ok": False, "message": "No token saved yet."}
            try:
                from huggingface_hub import hf_hub_download
                from huggingface_hub.utils import GatedRepoError, HfHubHTTPError, RepositoryNotFoundError
            except ImportError:
                return {"ok": False, "message": "huggingface_hub is not installed."}
            for repo in ("pyannote/speaker-diarization-3.1", "pyannote/segmentation-3.0"):
                try:
                    hf_hub_download(repo, "config.yaml", token=token)
                except GatedRepoError:
                    return {"ok": False, "message": f"Token is valid, but you have not accepted the terms for {repo}. "
                                                   f"Open https://huggingface.co/{repo} and accept them."}
                except (RepositoryNotFoundError, HfHubHTTPError) as e:
                    return {"ok": False, "message": f"Hugging Face rejected the request for {repo} ({type(e).__name__}). "
                                                   "Check that the token is valid and has read access."}
                except Exception as e:
                    return {"ok": False, "message": f"Could not reach Hugging Face: {e}"}
            return {"ok": True, "message": "Token works and both model agreements are accepted."}

        return await run_in_threadpool(check)

    # --- JSON API: projects / uploads / jobs ------------------------------------------------
    @app.put("/api/projects/{pid}/settings")
    async def save_settings(pid: str, request: Request):
        get_project_or_404(pid)
        s = clean_settings(await request.json())
        db().update_project(pid, settings=s)
        return s

    @app.post("/api/projects/{pid}/upload")
    async def upload(pid: str, request: Request, filename: str):
        """Raw-body upload (XHR `send(file)`): streamed straight to disk, no multipart temp copy."""
        get_project_or_404(pid)
        web.require_owner(pid)
        filename = safe_filename(filename)
        ext = Path(filename).suffix.lower()
        if ext not in MEDIA_EXTS:
            raise HTTPException(415, f"Unsupported file type '{ext or filename}'. Upload an audio or video file.")
        try:
            declared = int(request.headers.get("content-length") or 0)
        except ValueError:
            declared = 0
        mid = new_id()
        d = config.media_dir(pid, mid)
        d.mkdir(parents=True, exist_ok=True)
        if declared and shutil.disk_usage(d).free < declared * 2.5:  # original + extracted wav + headroom
            shutil.rmtree(d, ignore_errors=True)
            raise HTTPException(507, "Not enough free disk space for this file.")
        dest = d / f"original{ext}"
        size = 0
        try:
            with open(dest, "wb") as f:
                async for chunk in request.stream():
                    await run_in_threadpool(f.write, chunk)
                    size += len(chunk)
            info = await run_in_threadpool(audio.probe, dest)
            if not info["has_audio"]:
                raise audio.AudioError(f"{filename} has no audio track.")
        except audio.AudioError as e:
            shutil.rmtree(d, ignore_errors=True)
            raise HTTPException(422, str(e))
        except BaseException:  # client disconnected mid-upload, etc.
            shutil.rmtree(d, ignore_errors=True)
            raise
        db().create_media(mid, pid, filename, ext)
        db().update_media(mid, size=size, duration=info["duration"])
        app.state.bus.publish({"type": "media", "media_id": mid, "project_id": pid, "status": "uploaded",
                               "stage": "", "progress": 0, "message": ""})
        return {"id": mid, "filename": filename}

    @app.post("/api/projects/{pid}/transcribe")
    async def transcribe_project(pid: str, request: Request):
        p = get_project_or_404(pid)
        web.require_owner(pid)
        body = await request.json() if request.headers.get("content-length", "0") != "0" else {}
        settings = clean_settings(body.get("settings") or p["settings"])
        ids = body.get("media_ids")
        started = []
        for m in db().list_media(pid):
            if m["kind"] or (ids is not None and m["id"] not in ids):  # there is nothing to transcribe in an import
                continue
            if ids is None and m["status"] not in ("uploaded", "failed", "cancelled"):
                continue
            if app.state.jobs.enqueue(m["id"], settings) is not None:
                started.append(m["id"])
        return {"queued": started}

    @app.post("/api/media/{mid}/cancel")
    def cancel_media(mid: str):
        get_media_or_404(mid)
        app.state.jobs.cancel(mid)
        return {"ok": True}

    @app.delete("/api/media/{mid}")
    def delete_media(mid: str):
        m = get_media_or_404(mid)
        web.require_owner(m["project_id"])
        app.state.jobs.cancel(mid)
        db().delete_media(mid)
        shutil.rmtree(config.media_dir(m["project_id"], mid), ignore_errors=True)
        return {"ok": True}

    # --- live progress (SSE) ------------------------------------------------------------------
    @app.get("/events")
    async def events(request: Request):
        q = app.state.bus.subscribe()

        async def gen():
            try:
                yield "retry: 2000\n\n"
                while True:
                    try:
                        ev = await asyncio.wait_for(q.get(), 15)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
                        continue
                    yield f"data: {json.dumps(ev)}\n\n"
            finally:
                app.state.bus.unsubscribe(q)

        return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        if request.url.path.startswith(("/api/", "/events")) or "application/json" in request.headers.get("accept", ""):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        html = templates.get_template("error.html").render(request=request, status=exc.status_code,
                                                           detail=exc.detail, version=__version__,
                                                           **nav_ctx({}))
        return HTMLResponse(html, status_code=exc.status_code)

    routes_review.register(web)
    routes_library.register(web)
    routes_codes.register(web)
    routes_coding.register(web)
    routes_share.register(web)
    routes_excerpts.register(web)
    routes_imports.register(web)
    routes_themes.register(web)
    routes_search.register(web)

    @app.exception_handler(ShareError)
    async def share_error(request: Request, exc: ShareError):
        return JSONResponse({"detail": str(exc)}, status_code=400)
    return app
