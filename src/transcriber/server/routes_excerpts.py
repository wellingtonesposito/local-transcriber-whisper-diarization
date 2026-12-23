"""The Excerpts screen (coded passages and comparison tables) and the exports of coded material."""
from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from ..core import analysis, coded_export
from . import documents
from .helpers import content_disposition, safe_filename
from .web import Web

CARDS = 200  # results shown at once; narrowing the question shows the rest
_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
TYPES = {"csv": "text/csv", "json": "application/json", "docx": _DOCX}


def register(web: Web) -> None:
    app = web.app

    def doc_of(m: dict) -> analysis.Doc | None:
        rev = documents.load_revision(m) if m["status"] == "done" else None
        if rev is None:
            return None
        return analysis.build_doc(m["id"], m["filename"], rev, web.db.list_codings(m["id"]), m["meta"])

    def docs_of(pid: str) -> list[analysis.Doc]:
        found = (doc_of(m) for m in sorted(web.db.list_media(pid), key=lambda m: m["filename"].lower()))
        return [d for d in found if d is not None]

    def question(request: Request) -> analysis.Question:
        q = request.query_params
        unit = q.get("unit") or "overlap"
        if unit not in analysis.UNITS:
            raise HTTPException(400, "That request is not valid.")
        ids = lambda key: [i for i in (q.get(key) or "").split(",") if i]  # noqa: E731
        return analysis.Question(any=ids("any"), all=ids("all"), none=ids("none"), unit=unit,
                                 media=q.get("media") or "", speaker=q.get("speaker") or "",
                                 coder=q.get("coder") or "", set=q.get("set") or "",
                                 attrs={k[2:]: v for k, v in q.items() if k.startswith("a.") and v})

    def download(data: bytes, media_type: str, name: str) -> Response:
        return Response(data, media_type=media_type,
                        headers={"Content-Disposition": content_disposition(safe_filename(name))})

    def passages_of(docs, book, q) -> list:
        return [(doc, p) for doc, group in analysis.search(docs, book, q) for p in group]

    # ---- the screen -------------------------------------------------------------------------
    @app.get("/projects/{pid}/excerpts", response_class=HTMLResponse)
    def excerpts_page(request: Request, pid: str):
        return web.page(request, "excerpts.html", project=web.get_project_or_404(pid), nav_sub="excerpts")

    @app.get("/api/projects/{pid}/excerpts")
    def excerpts(request: Request, pid: str, view: str = "passages", by: str = ""):
        web.get_project_or_404(pid)
        book, docs, q = web.db.load_codebook(pid), docs_of(pid), question(request)
        codes = [{"id": c.id, "name": c.name, "depth": depth, "path": list(book.path(c)), "color": book.shown_color(c)}
                 for c, depth in book.tree()]
        out = {"codes": codes, "sets": [{"id": s.id, "name": s.name} for s in book.sets],
               "transcripts": [{"id": d.id, "name": d.name} for d in docs],
               "speakers": sorted({t.speaker for d in docs for t in d.turns}),
               "coders": sorted({p.by for d in docs for p in d.passages if p.by}),
               "coded": sum(len(d.passages) for d in docs),
               "attributes": {k: sorted({t.attrs[k] for d in docs for t in d.turns if k in t.attrs})
                              for k in sorted({k for d in docs for t in d.turns for k in t.attrs})}}
        if view == "passages":
            groups = analysis.search(docs, book, q)
            out["total"] = len(groups)
            out["passages"] = [analysis.card(doc, book, q, group) for doc, group in groups[:CARDS]]
        elif view in ("media", "speaker"):
            out["table"] = analysis.spread(docs, book, q, view)
        elif view == "attribute":
            out["table"] = analysis.spread(docs, book, q, "attr:" + (by or next(iter(out["attributes"]), "")))
        elif view == "together":
            out["matrix"] = analysis.crossing(docs, book, q)
        else:
            raise HTTPException(400, "That request is not valid.")
        return out

    # ---- exports ----------------------------------------------------------------------------
    @app.get("/api/projects/{pid}/excerpts/export")
    def export_passages(request: Request, pid: str, format: str = "csv"):
        """The passages the current question finds."""
        p = web.get_project_or_404(pid)
        if format not in TYPES:
            raise HTTPException(400, "Unknown format")
        book = web.db.load_codebook(pid)
        chosen = passages_of(docs_of(pid), book, question(request))
        if format == "csv":
            data = coded_export.to_csv(coded_export.rows(book, chosen))
        elif format == "json":
            data = coded_export.passages_json(p["name"], book, chosen)
        else:
            data = coded_export.passages_docx(f"{p['name']}: coded passages", book, chosen)
        return download(data, TYPES[format], f"{p['name']} passages.{format}")

    @app.get("/api/media/{mid}/coded-export")
    def export_transcript(mid: str, format: str = "docx"):
        """One transcript with its coding."""
        m = web.get_media_or_404(mid)
        if format not in TYPES:
            raise HTTPException(400, "Unknown format")
        doc = doc_of(m)
        if doc is None:
            raise HTTPException(404, "No transcript yet")
        book = web.db.load_codebook(m["project_id"])
        known = {c.id for c in book.codes}
        doc.passages = [p for p in doc.passages if p.code_id in known]
        if format == "csv":
            data = coded_export.to_csv(coded_export.rows(book, [(doc, p) for p in doc.passages]))
        elif format == "json":
            data = coded_export.transcript_json(book, doc)
        else:
            data = coded_export.transcript_docx(book, doc)
        stem = documents.stem(m)
        return download(data, TYPES[format], f"{stem} coded.{format}")

    @app.get("/api/projects/{pid}/export.qdpx")
    def export_project(pid: str):
        p = web.get_project_or_404(pid)
        try:
            data = coded_export.to_qdpx(p["name"], web.db.load_codebook(pid), docs_of(pid))
        except coded_export.ExportError as e:
            raise HTTPException(400, str(e))
        return download(data, "application/zip", f"{p['name']}.qdpx")
