"""Review page, the Transcripts screen, edits to the revised transcript, and exports."""
from __future__ import annotations

import io
import json
import logging
import time
import zipfile
from pathlib import Path
from urllib.parse import urlencode

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from .. import config
from ..core.revision import Revision, RevisionError
from ..exporters import get_exporters, render as render_export
from . import documents, sharing
from .helpers import VIDEO_EXTS, content_disposition, export_options, export_version, fmt_when, safe_filename
from .summary import transcript_summary
from .web import Web


log = logging.getLogger(__name__)


def register(web: Web) -> None:
    app = web.app

    def readonly(pid: str) -> bool:
        share = web.db.get_project(pid)["share"]
        return bool(share and not share["source"])

    # ---- the document the review page shows -------------------------------------------------
    def document(m: dict, version: str = "revised") -> dict:
        original = documents.load_original(m)
        if original is None:
            raise HTTPException(404, "No transcript yet")
        rev = Revision.from_transcript(original) if version == "original" else documents.load_revision(m)
        rows = [{"id": x.id, "start": x.start, "end": x.end, "speaker": x.speaker, "text": x.text,
                 "edited": x.edited, "added": x.added, "deleted": x.deleted,
                 "words": [[w.w.strip(), round(w.start, 2), round(w.end, 2), w.id] for w in x.words]}
                for x in rev.excerpts]
        return {"media": {"id": m["id"], "filename": m["filename"], "duration": m["duration"],
                          "language": original.language, "engine": original.engine, "model": original.model},
                "version": version, "speakers": [{"id": s, "name": n} for s, n in rev.speakers.items()], "rows": rows,
                "bookmark": m["bookmark"], "reviewed": bool(m["reviewed"]), "coded": bool(m["coded"]), "can_undo": documents.can_undo(m),
                "readonly": readonly(m["project_id"]), "silent": bool(m["kind"]), "timed": m["meta"].get("timed", True)}

    def change(mid: str, apply) -> dict:
        """Load the revision, apply one change, save it (keeping the previous state for Undo)."""
        m = web.get_media_or_404(mid)
        web.require_owner(m["project_id"])
        rev = documents.load_revision(m)
        if rev is None:
            raise HTTPException(404, "No transcript yet")
        before = rev.to_dict()
        try:
            result = apply(rev)
        except RevisionError as e:
            raise HTTPException(400, str(e))
        except (KeyError, TypeError, ValueError):
            raise HTTPException(400, "That change is not valid.")
        if rev.to_dict() != before:
            documents.save_revision(m, rev)
            web.db.refresh_codings(mid, rev.coding_spans())  # codes follow the words that moved or changed
        return {**document(m), "result": result}

    @app.get("/api/media/{mid}/transcript")
    def get_transcript(mid: str, request: Request):
        return document(web.get_media_or_404(mid), export_version(request.query_params))

    @app.put("/api/media/{mid}/speakers")
    async def rename_speakers(mid: str, request: Request):
        names = await request.json()
        return change(mid, lambda rev: rev.rename_speakers(names))

    @app.put("/api/media/{mid}/segments/{sid}")
    async def edit_excerpt(mid: str, sid: int, request: Request):
        body = await request.json()

        def apply(rev: Revision):
            if "text" in body:
                rev.set_text(sid, body["text"])
            if "speaker" in body:
                rev.set_speaker(sid, body["speaker"])
            if "deleted" in body:
                rev.set_deleted(sid, body["deleted"])

        return change(mid, apply)

    @app.post("/api/media/{mid}/segments")
    async def add_excerpt(mid: str, request: Request):
        body = await request.json()

        def apply(rev: Revision):
            after = body.get("after_id")
            return rev.add(str(body.get("speaker") or ""), float(body.get("start") or 0), str(body.get("text") or ""),
                           None if after is None else int(after)).id

        return change(mid, apply)

    @app.post("/api/media/{mid}/assign")
    async def assign_words(mid: str, request: Request):
        b = await request.json()
        return change(mid, lambda rev: rev.assign_words(int(b["start_id"]), int(b["start_word"]), int(b["end_id"]),
                                                         int(b["end_word"]), str(b["speaker"])))

    @app.post("/api/media/{mid}/replace")
    async def replace_term(mid: str, request: Request):
        b = await request.json()

        def apply(rev: Revision):
            only = b.get("id")
            occurrence = b.get("occurrence")
            return rev.replace(str(b.get("find") or ""), str(b.get("replace") or "")[:500], bool(b.get("match_case")),
                               bool(b.get("whole_word", True)), None if only is None else int(only),
                               None if occurrence is None else int(occurrence))

        return change(mid, apply)

    @app.post("/api/media/{mid}/undo")
    def undo(mid: str):
        m = web.get_media_or_404(mid)
        if not documents.undo(m):
            raise HTTPException(409, "Nothing to undo")
        earlier = documents.recoded(m)  # the last change may have been "change code"
        if earlier:
            known = {c.id for c in web.db.load_codebook(m["project_id"]).codes}
            now = {row["id"]: row["code_id"] for row in web.db.list_codings(mid)}
            for cid, code_id in earlier.items():
                if cid in now and code_id in known:
                    web.db.update_coding(cid, code_id=code_id, updated_by=config.get_user_name(), updated_at=time.time())
            documents.set_recoded(m, {cid: now[cid] for cid in earlier if cid in now})  # so Undo again redoes it
        web.db.refresh_codings(mid, documents.load_revision(m).coding_spans())
        if web.db.list_codings(mid):  # worth noting only where there is coding it could have touched
            web.db.log(m["project_id"], config.get_user_name(), "undo", media=mid)
        return document(m)

    @app.put("/api/media/{mid}/bookmark")
    async def set_bookmark(mid: str, request: Request):
        """Where the revision stopped (one per transcript); null clears it."""
        body = await request.json()
        m = web.get_media_or_404(mid)
        excerpt = body.get("id")
        if excerpt is not None:
            rev = documents.load_revision(m)
            if rev is None or all(x.id != excerpt for x in rev.excerpts):
                raise HTTPException(404, "Excerpt not found")
        web.db.update_media(mid, bookmark=excerpt, **({"reviewed": 0} if excerpt is not None else {}))
        return {"bookmark": excerpt}

    @app.put("/api/media/{mid}/reviewed")
    async def set_reviewed(mid: str, request: Request):
        web.get_media_or_404(mid)
        reviewed = bool((await request.json()).get("reviewed"))
        # A finished revision has no "stopped here" point.
        web.db.update_media(mid, reviewed=int(reviewed), **({"bookmark": None} if reviewed else {}))
        return {"reviewed": reviewed}

    @app.put("/api/media/{mid}/coded")
    async def set_coded(mid: str, request: Request):
        web.get_media_or_404(mid)
        coded = bool((await request.json()).get("coded"))
        web.db.update_media(mid, coded=int(coded))
        return {"coded": coded}

    # ---- screens ----------------------------------------------------------------------------
    def transcript_items(pid: str) -> list[dict]:
        """One entry per transcribed recording, with the facts the Transcripts screen shows."""
        items = []
        for m in web.db.list_media(pid):
            if m["status"] != "done":
                continue
            info = json.loads(m["summary"]) if m["summary"] else None
            if not info:  # transcripts made before summaries existed: build once, then remember
                try:
                    info = transcript_summary(config.media_dir(pid, m["id"]) / "transcript.json")
                    web.db.update_media(m["id"], summary=json.dumps(info))
                except Exception:
                    info = {}
            rev = documents.load_revision(m)
            changes = rev.change_count() if rev else 0
            names = [name or spk for spk, name in rev.speakers.items()] if rev else []
            started = changes or m["bookmark"] is not None or (rev and any(rev.speakers.values()))
            state = "reviewed" if m["reviewed"] else ("in_review" if started else "to_review")
            items.append({**m, "info": info, "edits": changes, "state": state, "speaker_names": names})
        return items

    def transcripts_ctx(p: dict) -> dict:
        items = transcript_items(p["id"])
        texts = [i for i in items if i["kind"] != "survey"]  # survey answers are coded, not revised
        stats = {"total": len(items), "reviewed": sum(i["state"] == "reviewed" for i in texts)}
        stats["to_review"] = len(texts) - stats["reviewed"]
        stats["coded"] = sum(bool(i["coded"]) for i in items)
        stats["to_code"] = stats["total"] - stats["coded"]
        return {"project": p, "items": items, "tstats": stats, "exporters": get_exporters().values(),
                "done_ids": [i["id"] for i in items], "nav_sub": "transcripts",
                "coded_counts": web.db.coding_counts(p["id"], by="media_id")}

    @app.get("/projects/{pid}/transcripts", response_class=HTMLResponse)
    def transcripts_page(request: Request, pid: str):
        return web.page(request, "transcripts.html", **transcripts_ctx(web.get_project_or_404(pid)))

    @app.get("/projects/{pid}/transcripts/list", response_class=HTMLResponse)
    def transcripts_fragment(request: Request, pid: str):
        return web.page(request, "_transcripts.html", **transcripts_ctx(web.get_project_or_404(pid)))

    @app.get("/media/{mid}", response_class=HTMLResponse)
    def review_page(request: Request, mid: str):
        m = web.get_media_or_404(mid)
        if m["status"] != "done":
            return RedirectResponse(f"/projects/{m['project_id']}", status_code=303)
        web.db.update_media(mid, opened_at=time.time())  # for "Recent" in the sidebar
        path = sharing.playable_path(m)
        page = "survey.html" if m["kind"] == "survey" else "review.html"
        return web.page(request, page, media=m, project=web.get_project_or_404(m["project_id"]),
                        exporters=get_exporters().values(), nav_sub="transcripts", has_recording=path is not None,
                        is_video=path == sharing.recording_path(m) and m["ext"] in VIDEO_EXTS)

    @app.get("/media/{mid}/file")
    def media_file(mid: str):
        m = web.get_media_or_404(mid)
        path = sharing.playable_path(m)
        if not path:
            raise HTTPException(404, "Media file missing")
        return FileResponse(path)  # Starlette serves HTTP Range requests, so seeking works

    # ---- exports ----------------------------------------------------------------------------
    def file_name(m: dict, ex, version: str) -> str:
        tag = "_original" if version == "original" else ""
        return f"{documents.stem(m)}{ex.suffix}{tag}.{ex.ext}"

    def keep_copy(m: dict, t, version: str, formats: list[str], opts) -> None:
        try:
            documents.save_copy(web.db, m, t, version, formats, opts)
        except OSError:  # a full disk must not stop the download itself
            log.warning("Could not keep a text copy of the export for %s", m["id"], exc_info=True)

    @app.get("/media/{mid}/export/{fmt}")
    def export_media(mid: str, fmt: str, request: Request):
        m = web.get_media_or_404(mid)
        if fmt not in get_exporters():
            raise HTTPException(404, "Unknown export format")
        version = export_version(request.query_params)
        t = documents.load_version(m, version)
        if t is None:
            raise HTTPException(409, "This file has not been transcribed yet")
        opts = export_options(request.query_params)
        data, ex = render_export(fmt, t, None, opts)
        keep_copy(m, t, version, [fmt], opts)
        return Response(data, media_type=ex.mime,
                        headers={"Content-Disposition": content_disposition(file_name(m, ex, version))})

    @app.get("/projects/{pid}/export.zip")
    def export_project(pid: str, request: Request):
        p = web.get_project_or_404(pid)
        formats = [f for f in (request.query_params.get("formats") or "txt").split(",") if f in get_exporters()]
        if not formats:
            raise HTTPException(400, "Choose at least one format")
        version = export_version(request.query_params)
        opts = export_options(request.query_params)
        only = {i for i in (request.query_params.get("media") or "").split(",") if i}
        buf = io.BytesIO()
        stems: list[str] = []
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            used: set[str] = set()
            for m in web.db.list_media(pid):
                if only and m["id"] not in only:
                    continue
                t = documents.load_version(m, version) if m["status"] == "done" else None
                if t is None:
                    continue
                stems.append(documents.stem(m))
                for fmt in formats:
                    data, ex = render_export(fmt, t, None, opts)
                    name = file_name(m, ex, version)
                    stem, i = name.rsplit(".", 1)[0], 1
                    while name in used:
                        i += 1
                        name = f"{stem} ({i}).{ex.ext}"
                    used.add(name)
                    z.writestr(name, data)
                keep_copy(m, t, version, formats, opts)
        if not stems:
            raise HTTPException(409, "No transcribed files to export yet")
        archive = f"{stems[0]}.zip" if len(stems) == 1 else f"{safe_filename(p['name'])}_transcripts.zip"
        return Response(buf.getvalue(), media_type="application/zip",
                        headers={"Content-Disposition": content_disposition(archive)})

    # ---- reading a transcript as text: now, or as it was at an earlier export ----------------
    def version_label(version: str) -> str:
        return "Original" if version == "original" else "Revised"

    def saved_copies(mid: str) -> list[dict]:
        exporters = get_exporters()
        return [{**c, "when": fmt_when(c["created_at"]), "version_label": version_label(c["version"]),
                 "formats_label": ", ".join(exporters[f].label for f in c["formats"].split(",") if f in exporters)}
                for c in web.db.list_exports(mid)]

    @app.get("/media/{mid}/text", response_class=HTMLResponse)
    def text_page(request: Request, mid: str):
        m = web.get_media_or_404(mid)
        q = request.query_params
        copies = saved_copies(mid)
        current = m["status"] == "done" and documents.load_original(m) is not None
        ctx = {"media": m, "project": web.get_project_or_404(m["project_id"]), "copies": copies,
               "current": current, "exporters": get_exporters().values(), "nav_sub": "transcripts"}
        if q.get("copy"):
            copy = next((c for c in copies if c["id"] == q["copy"]), None)
            if copy is None or not documents.copy_path(m, copy["id"]).exists():
                raise HTTPException(404, "That saved copy no longer exists")
            ctx.update(shown=copy["id"], text=documents.copy_path(m, copy["id"]).read_text(encoding="utf-8"),
                       heading=f"{copy['version_label']}, as exported on {copy['when']}",
                       download=f"/media/{mid}/exports/{copy['id']}.txt")
        elif current:
            version, opts = export_version(q), export_options(q)
            data, _ = render_export("txt", documents.load_version(m, version), None, opts)
            params = {"version": version, "timestamps": int(opts.timestamps), "precision": opts.ts_precision,
                      "speaker_style": opts.speaker_style, "merge_turns": int(opts.merge_turns)}
            ctx.update(shown=version, text=data.decode("utf-8"), heading=f"{version_label(version)}, as it is now",
                       download=f"/media/{mid}/export/txt?{urlencode(params)}")
        elif copies:
            return RedirectResponse(f"/media/{mid}/text?copy={copies[0]['id']}", status_code=303)
        else:
            return RedirectResponse(f"/projects/{m['project_id']}", status_code=303)
        return web.page(request, "text.html", **ctx)

    @app.get("/media/{mid}/exports/{eid}.txt")
    def saved_copy(mid: str, eid: str):
        m = web.get_media_or_404(mid)
        copy = next((c for c in web.db.list_exports(mid) if c["id"] == eid), None)
        if copy is None or not documents.copy_path(m, eid).exists():
            raise HTTPException(404, "That saved copy no longer exists")
        day = fmt_when(copy["created_at"]).split(" at ")[0]
        name = f"{documents.stem(m)} ({version_label(copy['version'])}, {day}).txt"
        return Response(documents.copy_path(m, eid).read_bytes(), media_type="text/plain",
                        headers={"Content-Disposition": content_disposition(name)})
