"""Searching every transcript in a project (from the Transcripts screen), and coding what is found."""
from __future__ import annotations

from urllib.parse import urlencode

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from .. import config
from ..core import search
from ..core.codebook import new_id
from ..core.revision import RevisionError
from . import documents
from .routes_codes import body_of
from .web import Web

SHOWN = 300  # matches listed at once
MOST = 2000  # matches coded at once
# which transcripts each filter of the Transcripts screen keeps (survey answers are coded, not reviewed)
FILTERS = {"all": lambda m: True, "todo": lambda m: m["kind"] != "survey" and not m["reviewed"],
           "reviewed": lambda m: m["kind"] != "survey" and bool(m["reviewed"]),
           "tocode": lambda m: not m["coded"], "coded": lambda m: bool(m["coded"])}


def register(web: Web) -> None:
    app = web.app

    def transcripts(pid: str) -> list[dict]:
        return sorted((m for m in web.db.list_media(pid) if m["status"] == "done"), key=lambda m: m["filename"].lower())

    @app.get("/projects/{pid}/search")
    def old_search_page(request: Request, pid: str):
        """Search lives on the Transcripts screen now; keep earlier addresses working."""
        web.get_project_or_404(pid)
        query = urlencode(dict(request.query_params))
        return RedirectResponse(f"/projects/{pid}/transcripts" + (f"?{query}" if query else ""), status_code=303)

    @app.get("/api/projects/{pid}/search")
    def run_search(pid: str, q: str = "", case: bool = False, whole: bool = True, filter: str = "all"):
        """Matches grouped by transcript. `filter` is the one chosen on the Transcripts screen."""
        web.get_project_or_404(pid)
        if filter not in FILTERS:
            raise HTTPException(400, "That request is not valid.")
        book = web.db.load_codebook(pid)
        codes = [{"id": c.id, "name": c.name, "depth": depth, "path": list(book.path(c)), "color": book.shown_color(c)}
                 for c, depth in book.tree()]
        out = {"codes": codes, "total": 0, "found_in": 0, "shown": 0, "groups": []}
        if not q.strip():
            return out
        for m in transcripts(pid):
            if not FILTERS[filter](m):
                continue
            rev = documents.load_revision(m)
            if rev is None:
                continue
            try:
                hits = search.find(rev, q, case, whole)
            except RevisionError as e:
                raise HTTPException(400, str(e))
            if not hits:
                continue
            out["total"] += len(hits)
            out["found_in"] += 1
            code_of = {r["id"]: r["code_id"] for r in web.db.list_codings(m["id"])}
            timed = m["meta"].get("timed", True)
            listed = [{**hit, "media_id": m["id"], "start": hit["start"] if timed else None,
                       "codes": list(dict.fromkeys(code_of[c] for c in hit["codings"] if c in code_of))}
                      for hit in hits[:max(0, SHOWN - out["shown"])]]
            out["shown"] += len(listed)
            if listed:
                survey = m["kind"] == "survey"
                out["groups"].append({"id": m["id"], "name": m["filename"], "count": len(hits), "coded": bool(m["coded"]),
                                      "state": None if survey else documents.review_state(m, rev), "hits": listed})
        return out

    @app.post("/api/projects/{pid}/search/code")
    async def code_matches(pid: str, request: Request):
        """Put one code on many passages. Each transcript is changed in one step, so one Undo there takes it back."""
        body = await body_of(request)
        web.get_project_or_404(pid)
        code_id = str(body.get("code_id") or "")
        hits = body.get("hits")
        code = next((c for c in web.db.load_codebook(pid).codes if c.id == code_id), None)
        if code is None:
            raise HTTPException(400, "That code no longer exists. Reload the page.")
        if not isinstance(hits, list) or not 0 < len(hits) <= MOST:
            raise HTTPException(400, "Choose between 1 and 2000 matches.")
        wanted: dict[str, list[tuple[int, int]]] = {}
        try:
            for hit in hits:
                wanted.setdefault(str(hit["media_id"]), []).append((int(hit["first"]), int(hit["last"])))
        except (KeyError, TypeError, ValueError):
            raise HTTPException(400, "That request is not valid.")

        def run():
            added = skipped = 0
            files = {m["id"]: m for m in transcripts(pid)}
            for mid, spans in wanted.items():
                m = files.get(mid)
                rev = documents.load_revision(m) if m else None
                if rev is None:
                    skipped += len(spans)
                    continue
                words = [w for w, _ in search.spoken(rev)]
                at = {w.id: i for i, w in enumerate(words)}
                have = {tuple(r["words"]) for r in web.db.list_codings(mid) if r["placed"] and r["code_id"] == code_id}
                done = 0
                for first, last in spans:
                    span = words[at[first]:at[last] + 1] if first in at and last in at else []
                    ids = tuple(w.id for w in span)
                    if not ids or ids in have:  # gone since the search, or coded already
                        skipped += 1
                        continue
                    have.add(ids)
                    cid = new_id()
                    web.db.add_coding(cid, pid, mid, code_id, config.get_user_name())
                    rev.mark(cid, span)
                    done += 1
                if done:
                    documents.save_revision(m, rev)
                    web.db.refresh_codings(mid, rev.coding_spans())
                    web.db.log(pid, config.get_user_name(), "coded_search", media=mid, code=code.name, count=done)
                    added += done
            return {"added": added, "skipped": skipped}

        return await run_in_threadpool(run)
