"""Developing the analysis: themes, memos on them and on transcripts, the reflexive journal, and the history."""
from __future__ import annotations

import io
import time

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from .. import config
from ..core.analysis import family
from ..core.codebook import new_id
from ..core.render import fmt_ts
from . import documents
from .helpers import content_disposition, fmt_when, safe_filename
from .routes_codes import body_of
from .web import Web

STATUSES = ("candidate", "reviewed", "final")
NOTE_KINDS = ("journal", "positionality", "familiarisation", "theme")
PRIVATE = ("journal", "positionality")  # written for yourself: shared only if you say so
PROMPTS = ("What surprised you?", "What did you expect to find, and did you?", "What are you assuming here?",
           "How might your own position shape this reading?", "What has changed in how you see the data?",
           "What are you unsure about?")
_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def register(web: Web) -> None:
    app = web.app

    def project(pid: str) -> dict:
        return web.get_project_or_404(pid)

    def me() -> str:
        return config.get_user_name()

    def code_list(book) -> list[dict]:
        return [{"id": c.id, "name": c.name, "depth": depth, "path": list(book.path(c)), "color": book.shown_color(c)}
                for c, depth in book.tree()]

    def note_view(n: dict) -> dict:
        return {"id": n["id"], "text": n["text"], "links": n["links"], "by": n["created_by"], "at": n["created_at"],
                "when": fmt_when(n["created_at"]), "mine": bool(n["local"]), "target": n["target"]}

    def text_of(body: dict) -> str:
        text = str(body.get("text") or "").strip()[:20000]
        if not text:
            raise HTTPException(400, "Write something first.")
        return text

    # ---- themes -----------------------------------------------------------------------------
    def themed(pid: str) -> tuple[list[dict], object, list]:
        """Themes with their codes and how much material sits under each."""
        book = web.db.load_codebook(pid)
        docs = documents.load_docs(web.db, pid)
        known = {c.id for c in book.codes}
        notes = web.db.list_notes(pid, "theme")
        themes = []
        for t in web.db.list_themes(pid):
            codes = [c for c in t["code_ids"] if c in known]
            under = set().union(*(family(book, c) for c in codes)) if codes else set()
            passages = [p for d in docs for p in d.passages if p.code_id in under]
            themes.append({"id": t["id"], "name": t["name"], "concept": t["concept"], "status": t["status"],
                           "codes": codes, "passages": len(passages), "transcripts": len({p.media_id for p in passages}),
                           "notes": [note_view(n) for n in notes if n["target"] == t["id"]]})
        return themes, book, docs

    def board(pid: str) -> dict:
        themes, book, docs = themed(pid)
        codes = code_list(book)
        for c in codes:
            under = family(book, c["id"])
            c["uses"] = sum(p.code_id in under for d in docs for p in d.passages)
        return {"themes": themes, "codes": codes, "statuses": STATUSES}

    def theme_or_404(pid: str, tid: str) -> dict:
        theme = next((t for t in web.db.list_themes(pid) if t["id"] == tid), None)
        if theme is None:
            raise HTTPException(404, "That theme no longer exists. Reload the page.")
        return theme

    @app.get("/projects/{pid}/themes", response_class=HTMLResponse)
    def themes_page(request: Request, pid: str):
        return web.page(request, "themes.html", project=project(pid), nav_sub="themes")

    @app.get("/api/projects/{pid}/themes")
    def get_themes(pid: str):
        project(pid)
        return board(pid)

    @app.post("/api/projects/{pid}/themes")
    async def add_theme(pid: str, request: Request):
        project(pid)
        name = " ".join(str((await body_of(request)).get("name") or "").split())[:120] or "New theme"
        tid, now = new_id(), time.time()
        web.db.save_theme(pid, {"id": tid, "name": name, "concept": "", "status": "candidate",
                                "position": len(web.db.list_themes(pid)), "code_ids": [], "created_by": me(),
                                "created_at": now, "updated_by": me(), "updated_at": now})
        web.db.log(pid, me(), "theme_added", theme=name)
        return {**board(pid), "result": tid}

    @app.patch("/api/projects/{pid}/themes/{tid}")
    async def change_theme(pid: str, tid: str, request: Request):
        body = await body_of(request)
        project(pid)
        theme = theme_or_404(pid, tid)
        book = web.db.load_codebook(pid)
        names = {c.id: c.name for c in book.codes}
        events = []
        if "name" in body:
            name = " ".join(str(body["name"] or "").split())[:120]
            if name and name != theme["name"]:
                events.append(("theme_renamed", {"old": theme["name"], "new": name}))
                theme["name"] = name
        if "concept" in body:
            concept = str(body["concept"] or "").strip()[:4000]
            if concept != theme["concept"]:
                events.append(("theme_concept", {"theme": theme["name"]}))
                theme["concept"] = concept
        if "status" in body:
            if body["status"] not in STATUSES:
                raise HTTPException(400, "That request is not valid.")
            if body["status"] != theme["status"]:
                events.append(("theme_status", {"theme": theme["name"], "status": body["status"]}))
                theme["status"] = body["status"]
        if "add" in body:
            code = str(body["add"])
            if code not in names:
                raise HTTPException(400, "That code no longer exists. Reload the page.")
            if code not in theme["code_ids"]:
                theme["code_ids"].append(code)
                events.append(("theme_code_added", {"theme": theme["name"], "code": names[code]}))
        if "remove" in body:
            code = str(body["remove"])
            if code in theme["code_ids"]:
                theme["code_ids"].remove(code)
                events.append(("theme_code_removed", {"theme": theme["name"], "code": names.get(code, "")}))
        if events:
            web.db.save_theme(pid, {**theme, "updated_by": me(), "updated_at": time.time()})
            for action, detail in events:
                web.db.log(pid, me(), action, **detail)
        return board(pid)

    @app.delete("/api/projects/{pid}/themes/{tid}")
    def delete_theme(pid: str, tid: str):
        project(pid)
        theme = theme_or_404(pid, tid)
        web.db.delete_theme(pid, tid)
        web.db.log(pid, me(), "theme_deleted", theme=theme["name"])
        return board(pid)

    @app.get("/projects/{pid}/themes.docx")
    def themes_report(pid: str):
        """Each theme with its central concept, codes, memos and extracts."""
        from docx import Document

        p = project(pid)
        themes, book, docs = themed(pid)
        if not themes:
            raise HTTPException(409, "There are no themes to export yet.")
        out = Document()
        out.add_heading(f"Themes: {p['name']}", level=0)
        for t in themes:
            out.add_heading(t["name"], level=1)
            out.add_paragraph().add_run(f"{t['status'].capitalize()} · {t['passages']} passages in {t['transcripts']} transcripts").italic = True
            if t["concept"]:
                out.add_paragraph(t["concept"])
            for n in t["notes"]:
                memo = out.add_paragraph()
                memo.add_run(f"Memo ({n['by']}, {n['when']}): ").bold = True
                memo.add_run(n["text"])
            for code_id in t["codes"]:
                out.add_heading(" › ".join(book.path(book.get(code_id))), level=2)
                under = family(book, code_id)
                for d in docs:
                    for passage in (x for x in d.passages if x.code_id in under):
                        out.add_paragraph(f"“{passage.quote}”", style="List Bullet")
                        source = [", ".join(passage.speakers), d.name, fmt_ts(passage.start, 0) if d.timed else ""]
                        out.add_paragraph(" · ".join(s for s in source if s)).runs[0].italic = True
        buf = io.BytesIO()
        out.save(buf)
        name = f"{safe_filename(p['name'])} themes.docx"
        return Response(buf.getvalue(), media_type=_DOCX, headers={"Content-Disposition": content_disposition(name)})

    # ---- notes ------------------------------------------------------------------------------
    def check_target(pid: str, kind: str, target: str) -> None:
        if kind == "theme":
            theme_or_404(pid, target)
        elif kind == "familiarisation":
            if web.get_media_or_404(target)["project_id"] != pid:
                raise HTTPException(404, "File not found")
        elif target:
            raise HTTPException(400, "That request is not valid.")

    def clean_links(body: dict) -> dict:
        links = body.get("links") or {}
        if not isinstance(links, dict):
            raise HTTPException(400, "That request is not valid.")
        return {k: str(v)[:40] for k, v in links.items() if k in ("code", "media", "coding") and v}

    def mine_or_403(pid: str, nid: str) -> dict:
        note = web.db.get_note(pid, nid)
        if note is None:
            raise HTTPException(404, "That note no longer exists.")
        if not note["local"]:
            raise HTTPException(403, "Only the person who wrote a note can change it.")
        return note

    @app.get("/api/projects/{pid}/notes")
    def get_notes(pid: str, kind: str, target: str = ""):
        project(pid)
        return {"notes": [note_view(n) for n in web.db.list_notes(pid, kind, target)]}

    @app.post("/api/projects/{pid}/notes")
    async def add_note(pid: str, request: Request):
        body = await body_of(request)
        project(pid)
        kind, target = str(body.get("kind") or ""), str(body.get("target") or "")
        if kind not in NOTE_KINDS:
            raise HTTPException(400, "That request is not valid.")
        check_target(pid, kind, target)
        nid, now = new_id(), time.time()
        web.db.save_note(pid, {"id": nid, "kind": kind, "target": target, "text": text_of(body), "links": clean_links(body),
                               "created_by": me(), "created_at": now, "updated_at": now, "local": 1})
        return {"id": nid}

    @app.patch("/api/projects/{pid}/notes/{nid}")
    async def change_note(pid: str, nid: str, request: Request):
        body = await body_of(request)
        note = mine_or_403(pid, nid)
        web.db.save_note(pid, {**note, "text": text_of(body), "updated_at": time.time()})
        return {"id": nid}

    @app.delete("/api/projects/{pid}/notes/{nid}")
    def delete_note(pid: str, nid: str):
        mine_or_403(pid, nid)
        web.db.delete_note(pid, nid)
        return {"ok": True}

    # ---- the journal ------------------------------------------------------------------------
    def passages(pid: str) -> dict:
        """Every coded passage, for linking an entry to one and for showing what an entry is about."""
        out = {}
        for m in web.db.list_media(pid):
            for row in web.db.list_codings(m["id"]):
                if row["placed"]:
                    out[row["id"]] = {"id": row["id"], "quote": row["quote"][:160], "media_id": m["id"],
                                      "media": m["filename"], "code_id": row["code_id"]}
        return out

    @app.get("/projects/{pid}/journal", response_class=HTMLResponse)
    def journal_page(request: Request, pid: str):
        return web.page(request, "journal.html", project=project(pid), nav_sub="journal")

    @app.get("/api/projects/{pid}/journal")
    def get_journal(pid: str):
        p = project(pid)
        notes = web.db.list_notes(pid)
        return {"entries": [note_view(n) for n in reversed(notes) if n["kind"] == "journal"],
                "positionality": [note_view(n) for n in notes if n["kind"] == "positionality"],
                "codes": code_list(web.db.load_codebook(pid)), "passages": passages(pid),
                "transcripts": [{"id": m["id"], "name": m["filename"]} for m in web.db.list_media(pid) if m["status"] == "done"],
                "prompts": PROMPTS, "shared": bool(p["share"].get("journal")) if p["share"] else None}

    @app.get("/projects/{pid}/journal.docx")
    def journal_report(pid: str):
        """Your own positionality statement and entries."""
        from docx import Document

        p = project(pid)
        mine = [n for n in web.db.list_notes(pid) if n["kind"] in PRIVATE and n["local"]]
        if not mine:
            raise HTTPException(409, "There is nothing in your journal yet.")
        book, found = web.db.load_codebook(pid), passages(pid)
        names = {c.id: " › ".join(book.path(c)) for c in book.codes}
        files = {m["id"]: m["filename"] for m in web.db.list_media(pid)}
        out = Document()
        out.add_heading(f"Reflexive journal: {p['name']}", level=0)
        for n in mine:
            if n["kind"] == "positionality":
                out.add_heading("Positionality statement", level=1)
                out.add_paragraph(n["text"])
        for n in mine:
            if n["kind"] != "journal":
                continue
            out.add_heading(fmt_when(n["created_at"]), level=2)
            out.add_paragraph(n["text"])
            linked = found.get(n["links"].get("coding"))
            about = [names.get(n["links"].get("code"), ""), files.get(n["links"].get("media"), ""),
                     f"“{linked['quote']}” ({linked['media']})" if linked else ""]
            if any(about):
                out.add_paragraph().add_run("About: " + " · ".join(a for a in about if a)).italic = True
        buf = io.BytesIO()
        out.save(buf)
        name = f"{safe_filename(p['name'])} journal.docx"
        return Response(buf.getvalue(), media_type=_DOCX, headers={"Content-Disposition": content_disposition(name)})

    # ---- history ----------------------------------------------------------------------------
    def describe(e: dict, files: dict, quotes: dict) -> str:
        d = e["detail"]
        where = files.get(d.get("media"), "a deleted transcript")
        quote = quotes.get(d.get("coding"))
        what = f"“{quote['quote'][:60]}”" if quote else "a passage"
        text = {
            "code_added": "added the code {name}", "code_renamed": "renamed the code {old} to {new}",
            "code_moved": "moved the code {name}", "code_deleted": "deleted the code {name}",
            "code_merged": "merged the code {old} into {new}", "codes_imported": "brought in {count} codes",
            "coded": "coded {what} in {where} as {code}", "recoded": "changed {what} in {where} from {old} to {new}",
            "uncoded": "removed the code {code} from a passage in {where}", "undo": "undid the last change in {where}",
            "coded_search": "coded {count} search results in {where} as {code}",
            "theme_added": "started the theme {theme}", "theme_renamed": "renamed the theme {old} to {new}",
            "theme_deleted": "deleted the theme {theme}", "theme_status": "marked the theme {theme} as {status}",
            "theme_concept": "rewrote the central concept of {theme}",
            "theme_code_added": "put the code {code} in the theme {theme}",
            "theme_code_removed": "took the code {code} out of the theme {theme}",
            "round": "started coding round {number}",
        }.get(e["action"], e["action"])
        return text.format_map(_Blank({**d, "what": what, "where": where}))

    @app.get("/api/projects/{pid}/history")
    def get_history(pid: str, code: str = ""):
        p = project(pid)
        files = {m["id"]: m["filename"] for m in web.db.list_media(pid)}
        quotes = passages(pid)
        events = web.db.list_history(pid)
        if code:
            events = [e for e in events if code in (e["detail"].get(k) for k in ("code", "name", "old", "new"))]
        return {"round": p["round"], "total": len(events),
                "codes": sorted({c.name for c in web.db.load_codebook(pid).codes}, key=str.lower),
                "events": [{"id": e["id"], "by": e["who"], "when": fmt_when(e["at"]), "round": e["round"],
                            "text": describe(e, files, quotes)} for e in events[:500]]}

    @app.post("/api/projects/{pid}/round")
    def new_round(pid: str):
        """Mark a fresh pass through the data, so the history can be read pass by pass."""
        p = project(pid)
        web.db.update_project(pid, round=p["round"] + 1)
        web.db.log(pid, me(), "round", number=p["round"] + 1)
        return {"round": p["round"] + 1}


class _Blank(dict):
    """Leaves a gap, not an error, for anything an event from elsewhere does not say."""

    def __missing__(self, key):
        return ""
