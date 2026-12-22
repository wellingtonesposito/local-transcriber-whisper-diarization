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

    def get_media_or_404(self, mid: str) -> dict:
        m = self.db.get_media(mid)
        if not m:
            raise HTTPException(404, "File not found")
        return m

    def nav_ctx(self, ctx: dict) -> dict:
        """What the sidebar needs on every page."""
        proj = ctx.get("project")
        return {"nav_projects": self.db.list_projects(), "nav_active": proj["id"] if proj else None,
                "nav_page": ctx.get("nav_page", ""), "nav_sub": ctx.get("nav_sub", "")}

    def page(self, request: Request, name: str, **ctx):
        return self.templates.TemplateResponse(request, name, {"version": __version__, **self.nav_ctx(ctx), **ctx})
