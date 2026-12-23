"""What every route module needs: the app's services, lookups and page rendering."""
from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.templating import Jinja2Templates

from .. import __version__
from .db import DB
from .jobs import JobManager


class Web:
    def __init__(self, app: FastAPI, templates: Jinja2Templates) -> None:
        self.app, self.templates = app, templates

    @property
    def db(self) -> DB:
        return self.app.state.db

    @property
    def jobs(self) -> JobManager:
        return self.app.state.jobs

    def get_project_or_404(self, pid: str) -> dict:
        p = self.db.get_project(pid)
        if not p:
            raise HTTPException(404, "Project not found")
        return p

    def require_owner(self, pid: str) -> None:
        """In a shared project recordings and transcripts change only on the computer that shared it."""
        share = (self.db.get_project(pid) or {}).get("share")
        if share and not share["source"]:
            raise HTTPException(403, f"Transcripts can only be changed on the computer {share['owner']} shared this project from.")

    def get_media_or_404(self, mid: str) -> dict:
        m = self.db.get_media(mid)
        if not m:
            raise HTTPException(404, "File not found")
        return m

    def nav_ctx(self, ctx: dict) -> dict:
        """What the sidebar needs on every page."""
        proj = ctx.get("project")
        projects = self.db.list_projects()
        active = [p for p in projects if not p["archived"]]
        return {"nav_projects": active, "nav_archived": len(projects) - len(active),
                "nav_active": proj["id"] if proj else None,
                "nav_archived_open": next((p for p in projects if proj and p["id"] == proj["id"] and p["archived"]), None),
                "nav_work": self.nav_work(active),
                "nav_page": ctx.get("nav_page", ""), "nav_sub": ctx.get("nav_sub", "")}

    def nav_work(self, projects: list[dict]) -> list[dict]:
        """The shortcut sections above the project list. Empty sections are left out."""
        def transcript(m: dict, icon: str) -> dict:
            return {"href": f"/media/{m['id']}", "name": m["filename"], "icon": icon,
                    "hint": f"{m['filename']} · {m['project_name']}"}

        # Pinned shows everything you pinned; the other two keep to the five latest.
        pinned = [{"href": f"/projects/{p['id']}", "name": p["name"], "icon": "folder", "hint": p["name"]}
                  for p in projects if p["pinned"]]
        pinned += [transcript(m, "doc") for m in self.db.pinned_transcripts()]
        sections = [("pinned", "Pinned", pinned),
                    ("progress", "In progress", [transcript(m, "flag") for m in self.db.unfinished_transcripts()]),
                    ("recent", "Recent", [transcript(m, "doc") for m in self.db.recent_transcripts()])]
        return [{"key": k, "title": t, "items": items} for k, t, items in sections if items]

    def page(self, request: Request, name: str, **ctx):
        return self.templates.TemplateResponse(request, name, {"version": __version__, **self.nav_ctx(ctx), **ctx})
