"""Bringing in transcripts made elsewhere and survey answers. They are coded like any transcript, without audio."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from .. import config
from ..core import imports
from ..core.model import Transcript
from . import documents
from .db import new_id
from .helpers import safe_filename
from .web import Web


def register(web: Web) -> None:
    app = web.app

    @app.get("/api/media/{mid}/survey")
    def survey_answers(mid: str):
        """The answers to one question, each with who gave it and their attributes."""
        m = web.get_media_or_404(mid)
        rev = documents.load_revision(m) if m["kind"] == "survey" else None
        if rev is None:
            raise HTTPException(404, "That is not a survey question.")
        attributes = m["meta"].get("attributes") or {}
        return {"rows": [{"id": x.id, "who": rev.speakers.get(x.speaker) or x.speaker,
                          "attrs": attributes.get(x.speaker) or {}, "words": [{"id": w.id, "t": w.w.strip()} for w in x.words]}
                         for x in rev.excerpts if not x.deleted]}

    async def read_body(request: Request) -> bytes:
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > imports.MAX_BYTES:
                raise HTTPException(413, "That file is too large.")
        return bytes(data)

    def keep(pid: str, filename: str, ext: str, kind: str, transcript: Transcript, meta: dict) -> str:
        """Store an imported transcript. The file it came from is not kept: it may hold columns left out on purpose."""
        mid = new_id()
        folder = config.media_dir(pid, mid)
        folder.mkdir(parents=True, exist_ok=True)
        try:
            text = json.dumps(transcript.to_dict(), ensure_ascii=False)
            (folder / documents.ORIGINAL).write_text(text, encoding="utf-8")
            web.db.create_media(mid, pid, filename, ext)
            web.db.update_media(mid, status="done", kind=kind, meta=meta, size=len(text.encode("utf-8")))
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return mid

    def check(pid: str) -> None:
        web.get_project_or_404(pid)
        web.require_owner(pid)

    @app.post("/api/projects/{pid}/import/transcript")
    async def import_transcript(pid: str, request: Request, filename: str, apply: bool = False):
        check(pid)
        name = safe_filename(filename)
        ext = Path(name).suffix.lower()
        data = await read_body(request)

        def run():
            lines = imports.read_transcript(data, ext)
            found = {"lines": len(lines), "timed": imports.timed(lines),
                     "speakers": [s for s in imports.speakers_of(lines) if s][:50],
                     "sample": [{"speaker": x.speaker, "start": x.start, "text": x.text[:200]} for x in lines[:4]]}
            if not apply:
                return found
            transcript = imports.to_transcript(lines, name, ext[1:])
            return {**found, "id": keep(pid, name, ext, "import", transcript, {"timed": found["timed"]})}

        try:
            return await run_in_threadpool(run)
        except imports.ImportError_ as e:
            raise HTTPException(400, str(e))

    @app.post("/api/projects/{pid}/import/survey")
    async def import_survey(pid: str, request: Request, roles: str = ""):
        """Without `roles`: what the columns look like. With them (a JSON list): import one item per question."""
        check(pid)
        data = await read_body(request)

        def run():
            header, rows = imports.read_table(data)
            if not roles:
                guessed = imports.guess_roles(header, rows)
                columns = [{"name": h, "role": r, "samples": list(dict.fromkeys(x[i] for x in rows if x[i]))[:3]}
                           for i, (h, r) in enumerate(zip(header, guessed))]
                return {"columns": columns, "rows": len(rows)}
            try:
                chosen = json.loads(roles)
                assert isinstance(chosen, list)
            except (ValueError, AssertionError):
                raise imports.ImportError_("Say what each column is.")
            ids, answers = [], 0
            for question in imports.questions(header, rows, chosen):
                transcript, attributes = imports.survey_transcript(question)
                title = safe_filename(question.text.replace("/", "-").replace("\\", "-")[:150])
                transcript.media["filename"] = title
                ids.append(keep(pid, title, ".csv", "survey", transcript, {"timed": False, "attributes": attributes}))
                answers += len(question.answers)
            return {"ids": ids, "answers": answers}

        try:
            return await run_in_threadpool(run)
        except imports.ImportError_ as e:
            raise HTTPException(400, str(e))
