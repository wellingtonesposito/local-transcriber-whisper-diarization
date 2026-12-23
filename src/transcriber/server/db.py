"""Small SQLite store: projects, media files, jobs. One connection guarded by a lock."""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ..core.codebook import Code, Codebook, CodeSet

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT DEFAULT '',
    settings TEXT DEFAULT '{}', created_at REAL NOT NULL,
    pinned INTEGER NOT NULL DEFAULT 0, archived INTEGER NOT NULL DEFAULT 0, share TEXT NOT NULL DEFAULT '', round INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS media (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    filename TEXT NOT NULL, ext TEXT NOT NULL, size INTEGER DEFAULT 0, duration REAL,
    status TEXT NOT NULL DEFAULT 'uploaded', stage TEXT DEFAULT '', progress REAL DEFAULT 0,
    message TEXT DEFAULT '', error TEXT DEFAULT '', created_at REAL NOT NULL,
    reviewed INTEGER NOT NULL DEFAULT 0, summary TEXT NOT NULL DEFAULT '',
    pinned INTEGER NOT NULL DEFAULT 0, opened_at REAL, bookmark INTEGER, coded INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT '', meta TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS exports (
    id TEXT PRIMARY KEY, media_id TEXT NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    created_at REAL NOT NULL, version TEXT NOT NULL, formats TEXT NOT NULL, digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS codes (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE, id TEXT NOT NULL, parent_id TEXT,
    name TEXT NOT NULL, color TEXT, definition TEXT NOT NULL DEFAULT '', include_when TEXT NOT NULL DEFAULT '',
    exclude_when TEXT NOT NULL DEFAULT '', example TEXT NOT NULL DEFAULT '', memo TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_by TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL, position INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (project_id, id)
);
CREATE TABLE IF NOT EXISTS code_sets (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE, id TEXT NOT NULL, name TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, PRIMARY KEY (project_id, id)
);
CREATE TABLE IF NOT EXISTS code_set_members (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE, set_id TEXT NOT NULL, code_id TEXT NOT NULL,
    position INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (project_id, set_id, code_id)
);
CREATE TABLE IF NOT EXISTS codings (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    media_id TEXT NOT NULL REFERENCES media(id) ON DELETE CASCADE, code_id TEXT NOT NULL,
    memo TEXT NOT NULL DEFAULT '', created_by TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL,
    words TEXT NOT NULL DEFAULT '[]', quote TEXT NOT NULL DEFAULT '', start_time REAL, end_time REAL,
    speaker TEXT NOT NULL DEFAULT '', placed INTEGER NOT NULL DEFAULT 1, lost INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS themes (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE, id TEXT NOT NULL, name TEXT NOT NULL,
    concept TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'candidate', position INTEGER NOT NULL DEFAULT 0,
    code_ids TEXT NOT NULL DEFAULT '[]', created_by TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL, PRIMARY KEY (project_id, id)
);
CREATE TABLE IF NOT EXISTS notes (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE, id TEXT NOT NULL, kind TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '', text TEXT NOT NULL, links TEXT NOT NULL DEFAULT '{}',
    created_by TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL,
    local INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (project_id, id)
);
CREATE TABLE IF NOT EXISTS history (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE, id TEXT NOT NULL, at REAL NOT NULL,
    who TEXT NOT NULL DEFAULT '', action TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '{}',
    round INTEGER NOT NULL DEFAULT 1, PRIMARY KEY (project_id, id)
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, media_id TEXT NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    status TEXT NOT NULL, settings TEXT NOT NULL, created_at REAL NOT NULL,
    started_at REAL, finished_at REAL, error TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_media_project ON media(project_id);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_exports_media ON exports(media_id);
CREATE INDEX IF NOT EXISTS idx_codings_media ON codings(media_id);
CREATE INDEX IF NOT EXISTS idx_codings_code ON codings(project_id, code_id);
"""


TABLES = re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", SCHEMA)
CODE_COLUMNS = ("id", "parent_id", "name", "color", "definition", "include_when", "exclude_when", "example",
                "memo", "created_by", "created_at", "updated_by", "updated_at", "position")
FLAG = "INTEGER NOT NULL DEFAULT 0"
NEW_COLUMNS = {
    "projects": (("pinned", FLAG), ("archived", FLAG), ("share", "TEXT NOT NULL DEFAULT ''"),
                 ("round", "INTEGER NOT NULL DEFAULT 1")),
    "codes": (("position", FLAG),),
    "media": (("reviewed", FLAG), ("summary", "TEXT NOT NULL DEFAULT ''"), ("pinned", FLAG),
              ("opened_at", "REAL"), ("bookmark", "INTEGER"), ("coded", FLAG),
              ("kind", "TEXT NOT NULL DEFAULT ''"), ("meta", "TEXT NOT NULL DEFAULT ''")),
}


def backup(data_dir: Path, conn: sqlite3.Connection) -> Path:
    """Copy the database and every transcript file (not the media) to backups/<date-time>/."""
    dest = data_dir / "backups" / time.strftime("%Y-%m-%d_%H%M%S")
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    copy = sqlite3.connect(dest / "app.db")
    conn.backup(copy)
    copy.close()
    for name in ("transcript.json", "edits.json", "revision.json"):
        for f in data_dir.glob(f"projects/*/media/*/{name}"):
            target = dest / f.relative_to(data_dir)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, target)
    return dest


def new_id() -> str:
    return uuid.uuid4().hex[:12]


class DB:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._c = sqlite3.connect(path, check_same_thread=False)
        self._c.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._c.execute("PRAGMA journal_mode=WAL")
            self._c.execute("PRAGMA foreign_keys=ON")
            self._migrate(path.parent)

    def _migrate(self, data_dir: Path) -> None:
        """Create or update the layout, backing the data up before any change to an existing database."""
        had = {r["name"] for r in self._c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        missing = []  # columns introduced by later releases
        for table, columns in NEW_COLUMNS.items():
            if table in had:
                have = {r["name"] for r in self._c.execute(f"PRAGMA table_info({table})")}
                missing += [(table, name, ddl) for name, ddl in columns if name not in have]
        outdated = bool(missing) or not set(TABLES) <= had
        if outdated and "media" in had and self._c.execute("SELECT COUNT(*) FROM media").fetchone()[0]:
            backup(data_dir, self._c)
        self._c.executescript(SCHEMA)
        for table, name, ddl in missing:
            self._c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
        self._c.commit()

    def _q(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._c.execute(sql, args).fetchall()]

    def _x(self, sql: str, args: tuple = ()) -> int:
        with self._lock:
            cur = self._c.execute(sql, args)
            self._c.commit()
            return cur.lastrowid or cur.rowcount

    # projects ---------------------------------------------------------------------------
    def create_project(self, name: str, description: str = "") -> dict:
        pid = new_id()
        self.insert_project(pid, name, description)
        return self.get_project(pid)

    def insert_project(self, pid: str, name: str, description: str = "") -> None:
        self._x("INSERT INTO projects(id,name,description,created_at) VALUES (?,?,?,?)",
                (pid, name.strip(), description.strip(), time.time()))

    def get_project(self, pid: str) -> dict | None:
        rows = self._q("SELECT * FROM projects WHERE id=?", (pid,))
        return self._project(rows[0]) if rows else None

    def list_projects(self) -> list[dict]:
        rows = self._q("""SELECT p.*, (SELECT COUNT(*) FROM media m WHERE m.project_id=p.id AND m.kind='') AS n_files,
                          (SELECT COUNT(*) FROM media m WHERE m.project_id=p.id AND m.status='done' AND m.kind='') AS n_done,
                          (SELECT COUNT(*) FROM media m WHERE m.project_id=p.id AND m.status='done') AS n_transcripts,
                          (SELECT COALESCE(SUM(duration), 0) FROM media m WHERE m.project_id=p.id) AS total_duration,
                          (SELECT COUNT(*) FROM codes c WHERE c.project_id=p.id) AS n_codes
                          FROM projects p ORDER BY created_at DESC""")
        return [self._project(r) for r in rows]

    @staticmethod
    def _project(r: dict) -> dict:
        r["settings"] = json.loads(r.get("settings") or "{}")
        r["share"] = json.loads(r.get("share") or "null")  # None, or {repo, owner, me, last, synced_at, ...}
        if r["share"]:  # "source": this computer shared the project, so its recordings and transcripts are the originals
            r["share"].setdefault("source", r["share"]["me"] == r["share"]["owner"])
        return r

    def update_project(self, pid: str, **fields: Any) -> None:
        if "settings" in fields:
            fields["settings"] = json.dumps(fields["settings"])
        if "share" in fields:
            fields["share"] = json.dumps(fields["share"]) if fields["share"] else ""
        cols = ", ".join(f"{k}=?" for k in fields)
        self._x(f"UPDATE projects SET {cols} WHERE id=?", (*fields.values(), pid))

    def delete_project(self, pid: str) -> None:
        self._x("DELETE FROM projects WHERE id=?", (pid,))

    # media ------------------------------------------------------------------------------
    def create_media(self, mid: str, project_id: str, filename: str, ext: str) -> None:
        self._x("INSERT INTO media(id,project_id,filename,ext,created_at) VALUES (?,?,?,?,?)",
                (mid, project_id, filename, ext, time.time()))

    def get_media(self, mid: str) -> dict | None:
        rows = self._q("SELECT * FROM media WHERE id=?", (mid,))
        return self._media(rows[0]) if rows else None

    def list_media(self, project_id: str) -> list[dict]:
        return [self._media(r) for r in
                self._q("SELECT * FROM media WHERE project_id=? ORDER BY created_at, filename", (project_id,))]

    @staticmethod
    def _media(r: dict) -> dict:
        r["meta"] = json.loads(r.get("meta") or "{}")  # imported files: whether there are times, survey attributes
        return r

    def update_media(self, mid: str, **fields: Any) -> None:
        if "meta" in fields:
            fields["meta"] = json.dumps(fields["meta"], ensure_ascii=False) if fields["meta"] else ""
        cols = ", ".join(f"{k}=?" for k in fields)
        self._x(f"UPDATE media SET {cols} WHERE id=?", (*fields.values(), mid))

    def delete_media(self, mid: str) -> None:
        self._x("DELETE FROM notes WHERE kind='familiarisation' AND target=?", (mid,))  # notes on it go with it
        self._x("DELETE FROM media WHERE id=?", (mid,))

    # codebook --------------------------------------------------------------------------
    def load_codebook(self, pid: str) -> Codebook:
        with self._lock:
            codes = [Code(**{k: r[k] for k in CODE_COLUMNS}) for r in self._q("SELECT * FROM codes WHERE project_id=?", (pid,))]
            members: dict[str, list[str]] = {}
            for r in self._q("SELECT set_id, code_id FROM code_set_members WHERE project_id=? ORDER BY position", (pid,)):
                members.setdefault(r["set_id"], []).append(r["code_id"])
            sets = [CodeSet(r["id"], r["name"], members.get(r["id"], []), r["created_by"], r["created_at"])
                    for r in self._q("SELECT * FROM code_sets WHERE project_id=? ORDER BY created_at", (pid,))]
        return Codebook(codes, sets)

    @contextmanager
    def editing_codebook(self, pid: str) -> Iterator[Codebook]:
        """Change a codebook: it is saved, all at once, only if the block finishes without an error."""
        with self._lock:
            book = self.load_codebook(pid)
            yield book
            columns = ",".join(("project_id", *CODE_COLUMNS))
            marks = ",".join("?" * (len(CODE_COLUMNS) + 1))
            with self._c:  # one transaction
                for table in ("code_set_members", "code_sets", "codes"):
                    self._c.execute(f"DELETE FROM {table} WHERE project_id=?", (pid,))
                self._c.executemany(f"INSERT INTO codes({columns}) VALUES ({marks})",
                                    [(pid, *(getattr(c, k) for k in CODE_COLUMNS)) for c in book.codes])
                self._c.executemany("INSERT INTO code_sets(project_id,id,name,created_by,created_at) VALUES (?,?,?,?,?)",
                                    [(pid, s.id, s.name, s.created_by, s.created_at) for s in book.sets])
                self._c.executemany("INSERT INTO code_set_members(project_id,set_id,code_id,position) VALUES (?,?,?,?)",
                                    [(pid, s.id, c, n) for s in book.sets for n, c in enumerate(s.code_ids)])

    # codings (which code is on which words; the words themselves are marked in revision.json) ----
    def list_codings(self, mid: str) -> list[dict]:
        rows = self._q("SELECT * FROM codings WHERE media_id=? ORDER BY start_time, created_at", (mid,))
        return [{**r, "words": json.loads(r["words"])} for r in rows]

    def add_coding(self, cid: str, pid: str, mid: str, code_id: str, by: str) -> None:
        now = time.time()
        self._x("INSERT INTO codings(id,project_id,media_id,code_id,created_by,created_at,updated_by,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?)", (cid, pid, mid, code_id, by, now, by, now))

    def update_coding(self, cid: str, **fields: Any) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        self._x(f"UPDATE codings SET {cols} WHERE id=?", (*fields.values(), cid))

    def put_coding(self, cid: str, pid: str, mid: str, values: dict) -> None:
        """Add or replace a coding received from a shared project (never one belonging to another file)."""
        names = list(values)
        self._x(f"INSERT INTO codings(id,project_id,media_id,{','.join(names)}) VALUES (?,?,?,{','.join('?' * len(names))}) "
                f"ON CONFLICT(id) DO UPDATE SET {','.join(f'{n}=excluded.{n}' for n in names)}, placed=1, lost=0 "
                "WHERE codings.media_id=excluded.media_id", (cid, pid, mid, *values.values()))

    def delete_coding(self, cid: str) -> None:
        self._x("DELETE FROM codings WHERE id=?", (cid,))

    def refresh_codings(self, mid: str, spans: dict[str, dict]) -> None:
        """Bring the stored quote, times and word ids up to date after the revised transcript changed."""
        with self._lock:
            for row in self.list_codings(mid):
                s = spans.get(row["id"])
                if s:
                    self.update_coding(row["id"], words=json.dumps(s["words"]), quote=s["quote"], start_time=s["start"],
                                       end_time=s["end"], speaker=s["speaker"], placed=1, lost=0)
                elif row["placed"]:  # keep the last quote: Undo or "Restore" can bring the words back
                    self.update_coding(row["id"], placed=0)

    def lose_codings(self, mid: str) -> None:
        """The transcript these were on is going away: keep them, with their quotes, as unplaced."""
        self._x("UPDATE codings SET placed=0, lost=1 WHERE media_id=? AND placed=1", (mid,))

    def coding_counts(self, pid: str, by: str = "code_id") -> dict[str, int]:
        """Coded passages per code, or per file with by="media_id"."""
        assert by in ("code_id", "media_id")
        rows = self._q(f"SELECT {by} AS k, COUNT(*) AS n FROM codings WHERE project_id=? AND placed=1 GROUP BY {by}", (pid,))
        return {r["k"]: r["n"] for r in rows}

    def delete_codings_of(self, pid: str, code_id: str) -> None:
        self._x("DELETE FROM codings WHERE project_id=? AND code_id=?", (pid, code_id))

    def reassign_codings(self, pid: str, code_id: str, into: str) -> None:
        with self._lock:
            self._x("UPDATE codings SET code_id=? WHERE project_id=? AND code_id=?", (into, pid, code_id))
            # the same code twice on the same words is one coding
            self._x("DELETE FROM codings WHERE project_id=? AND code_id=? AND rowid NOT IN "
                    "(SELECT MIN(rowid) FROM codings WHERE project_id=? AND code_id=? GROUP BY media_id, words, CASE WHEN placed = 1 THEN 0 ELSE rowid END)",
                    (pid, into, pid, into))

    # themes -----------------------------------------------------------------------------
    def list_themes(self, pid: str) -> list[dict]:
        rows = self._q("SELECT * FROM themes WHERE project_id=? ORDER BY position, created_at", (pid,))
        return [{**r, "code_ids": json.loads(r["code_ids"])} for r in rows]

    def save_theme(self, pid: str, theme: dict) -> None:
        names = ("id", "name", "concept", "status", "position", "code_ids", "created_by", "created_at", "updated_by",
                 "updated_at")
        values = {**theme, "code_ids": json.dumps(list(dict.fromkeys(theme["code_ids"])))}
        self._x(f"INSERT OR REPLACE INTO themes(project_id,{','.join(names)}) VALUES (?,{','.join('?' * len(names))})",
                (pid, *(values[n] for n in names)))

    def delete_theme(self, pid: str, tid: str) -> None:
        self._x("DELETE FROM themes WHERE project_id=? AND id=?", (pid, tid))
        self._x("DELETE FROM notes WHERE project_id=? AND kind='theme' AND target=?", (pid, tid))

    def replace_theme_code(self, pid: str, code_id: str, into: str | None) -> None:
        """A code was merged into another, or deleted."""
        with self._lock:
            for t in self.list_themes(pid):
                if code_id in t["code_ids"]:
                    t["code_ids"] = [into if c == code_id else c for c in t["code_ids"] if into or c != code_id]
                    self.save_theme(pid, t)

    # notes: theme memos, familiarisation notes, the journal -----------------------------
    def list_notes(self, pid: str, kind: str | None = None, target: str | None = None) -> list[dict]:
        where, args = "project_id=?", [pid]
        for column, value in (("kind", kind), ("target", target)):
            if value is not None:
                where += f" AND {column}=?"
                args.append(value)
        rows = self._q(f"SELECT * FROM notes WHERE {where} ORDER BY created_at", tuple(args))
        return [{**r, "links": json.loads(r["links"])} for r in rows]

    def get_note(self, pid: str, nid: str) -> dict | None:
        return next((n for n in self.list_notes(pid) if n["id"] == nid), None)

    def save_note(self, pid: str, note: dict) -> None:
        names = ("id", "kind", "target", "text", "links", "created_by", "created_at", "updated_at", "local")
        values = {**note, "links": json.dumps(note["links"])}
        self._x(f"INSERT OR REPLACE INTO notes(project_id,{','.join(names)}) VALUES (?,{','.join('?' * len(names))})",
                (pid, *(values[n] for n in names)))

    def delete_note(self, pid: str, nid: str) -> None:
        self._x("DELETE FROM notes WHERE project_id=? AND id=?", (pid, nid))

    # history ----------------------------------------------------------------------------
    def log(self, pid: str, who: str, action: str, **detail: Any) -> None:
        """Note a change to the analysis. Ids and names only, never quoted text."""
        project = self.get_project(pid)
        self.put_history(pid, {"id": uuid.uuid4().hex, "at": time.time(), "who": who, "action": action,
                               "detail": detail, "round": project["round"] if project else 1})

    def put_history(self, pid: str, event: dict) -> None:
        self._x("INSERT OR IGNORE INTO history(project_id,id,at,who,action,detail,round) VALUES (?,?,?,?,?,?,?)",
                (pid, event["id"], event["at"], event["who"], event["action"], json.dumps(event["detail"]), event["round"]))

    def list_history(self, pid: str, limit: int = -1) -> list[dict]:
        rows = self._q("SELECT * FROM history WHERE project_id=? ORDER BY at DESC, rowid DESC LIMIT ?", (pid, limit))
        return [{**r, "detail": json.loads(r["detail"])} for r in rows]

    # sidebar shortcuts ------------------------------------------------------------------
    def _transcripts_where(self, condition: str, order: str, limit: int = -1) -> list[dict]:
        """Transcribed files outside archived projects, for the sidebar."""
        return self._q(f"""SELECT m.*, p.name AS project_name FROM media m JOIN projects p ON p.id = m.project_id
                           WHERE p.archived = 0 AND m.status = 'done' AND {condition} ORDER BY {order} LIMIT ?""", (limit,))

    def pinned_transcripts(self) -> list[dict]:
        return self._transcripts_where("m.pinned = 1", "m.filename COLLATE NOCASE")

    def unfinished_transcripts(self, limit: int = 5) -> list[dict]:
        return self._transcripts_where("m.bookmark IS NOT NULL", "m.opened_at DESC", limit)

    def recent_transcripts(self, limit: int = 5) -> list[dict]:
        return self._transcripts_where("m.opened_at IS NOT NULL", "m.opened_at DESC", limit)

    def export_counts(self, project_id: str) -> dict[str, int]:
        rows = self._q("""SELECT e.media_id, COUNT(*) AS n FROM exports e JOIN media m ON m.id = e.media_id
                          WHERE m.project_id = ? GROUP BY e.media_id""", (project_id,))
        return {r["media_id"]: r["n"] for r in rows}

    # saved text copies of exports ------------------------------------------------------
    def list_exports(self, mid: str) -> list[dict]:
        return self._q("SELECT * FROM exports WHERE media_id=? ORDER BY created_at DESC", (mid,))

    def find_export(self, mid: str, version: str, digest: str) -> dict | None:
        rows = self._q("SELECT * FROM exports WHERE media_id=? AND version=? AND digest=?", (mid, version, digest))
        return rows[0] if rows else None

    def add_export(self, mid: str, version: str, formats: str, digest: str) -> str:
        eid = new_id()
        self._x("INSERT INTO exports(id,media_id,created_at,version,formats,digest) VALUES (?,?,?,?,?,?)",
                (eid, mid, time.time(), version, formats, digest))
        return eid

    def update_export(self, eid: str, formats: str) -> None:
        self._x("UPDATE exports SET formats=?, created_at=? WHERE id=?", (formats, time.time(), eid))

    # jobs -------------------------------------------------------------------------------
    def enqueue(self, media_id: str, settings: dict) -> int:
        jid = self._x("INSERT INTO jobs(media_id,status,settings,created_at) VALUES (?,?,?,?)",
                      (media_id, "queued", json.dumps(settings), time.time()))
        self.update_media(media_id, status="queued", stage="", progress=0, message="Waiting in queue", error="")
        return jid

    def next_queued(self) -> dict | None:
        rows = self._q("SELECT * FROM jobs WHERE status='queued' ORDER BY id LIMIT 1")
        return rows[0] if rows else None

    def update_job(self, jid: int, **fields: Any) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        self._x(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), jid))

    def get_job(self, jid: int) -> dict | None:
        rows = self._q("SELECT * FROM jobs WHERE id=?", (jid,))
        return rows[0] if rows else None

    def active_job_for_media(self, mid: str) -> dict | None:
        rows = self._q("SELECT * FROM jobs WHERE media_id=? AND status IN ('queued','running') ORDER BY id DESC LIMIT 1", (mid,))
        return rows[0] if rows else None

    def recover_interrupted(self) -> None:
        """After a crash/restart: running jobs become failed(interrupted); queued ones stay queued."""
        for j in self._q("SELECT id, media_id FROM jobs WHERE status='running'"):
            self.update_job(j["id"], status="failed", error="Interrupted (app restarted). Retry to resume.")
            self.update_media(j["media_id"], status="failed", error="Interrupted (app restarted). Retry to resume.", message="")
