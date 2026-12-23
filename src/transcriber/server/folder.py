"""Sharing through a folder instead of GitHub: OneDrive, Box, Dropbox, a network drive.

It stands where the repository does in Get and Send. The folder keeps no history, so this computer keeps a copy of
what it last saw there, to tell your changes from your colleagues'. A folder is someone else's input too: only the
expected files are read, never links, and only what the app itself would write is written.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

from ..core.share import PATHS, dump
from .hub import MAX_RECORD, ShareError

_DERIVED = ("README.md",)  # written beside the records, for people reading the folder
_RECORD_FOLDERS = ("codebook", "transcripts", "themes", "notes", "history")


def digest(records: dict) -> str | None:
    if not records:
        return None
    h = hashlib.sha256()
    for path in sorted(records):
        h.update(path.encode("utf-8") + b"\0" + dump(records[path]))
    return h.hexdigest()[:40]


def _write(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(f".{target.name}.part")
    part.write_bytes(data)
    os.replace(part, target)


class Folder:
    def __init__(self, path: Path, local: Path) -> None:
        self.path, self.local = path, local

    def ensure(self) -> None:
        if not self.path.is_dir():
            raise ShareError("The shared folder is not there. Is it still syncing, or was it moved?")
        self.local.mkdir(parents=True, exist_ok=True)

    def read(self) -> dict:
        self.ensure()
        records = {}
        for file in self.path.rglob("*.json"):
            name = file.relative_to(self.path).as_posix()
            if not PATHS.fullmatch(name) or file.is_symlink() or not file.resolve().is_relative_to(self.path.resolve()):
                continue
            try:
                if file.stat().st_size > MAX_RECORD:
                    raise ShareError(f"{name} in the shared folder is too large.")
                value = json.loads(file.read_bytes())
            except (OSError, ValueError):
                raise ShareError(f"{name} in the shared folder could not be read. Wait for it to finish syncing.")
            if not isinstance(value, dict):
                raise ShareError(f"{name} in the shared folder is damaged.")
            records[name] = value
        return records

    def conflicted(self) -> list[str]:
        """Copies a sync service makes when two people write one file. The app ignores them, so say they exist."""
        found = []
        for top in _RECORD_FOLDERS:
            for file in (self.path / top).rglob("*.json"):
                name = file.relative_to(self.path).as_posix()
                if not PATHS.fullmatch(name) and not file.name.startswith("."):
                    found.append(name)
        return sorted(found)[:5]

    def _keep(self, records: dict) -> str | None:
        mark = digest(records)
        if mark:
            self.local.mkdir(parents=True, exist_ok=True)
            _write(self.local / f"snap-{mark}.json", json.dumps(records, ensure_ascii=False).encode("utf-8"))
            for old in sorted(self.local.glob("snap-*.json"), key=lambda p: p.stat().st_mtime_ns)[:-4]:
                old.unlink()
        return mark

    def fetch(self) -> str | None:
        return self._keep(self.read())

    def records(self, mark: str | None) -> dict:
        try:
            return json.loads((self.local / f"snap-{mark}.json").read_text(encoding="utf-8")) if mark else {}
        except (OSError, ValueError):
            return {}  # lost: differences will be asked about rather than guessed

    def send(self, files: dict[str, bytes], message: str, author: str, onto: str | None) -> str | None:
        if digest(self.read()) != onto:
            raise ShareError("The folder changed while sending. Try again.")
        before = self.records(onto)
        allowed = {n for n in files if PATHS.fullmatch(n) or n in _DERIVED or n.endswith("/text.txt")}
        for name in allowed:
            target = self.path / name
            if target.is_symlink():
                raise ShareError(f"{name} in the shared folder is a link. Remove it and try again.")
            if not target.exists() or target.read_bytes() != files[name]:
                _write(target, files[name])
        # only remove what was there when we looked: files still arriving from others are left alone
        for name in set(before) - set(files):
            (self.path / name).unlink(missing_ok=True)
            if name.endswith("/revision.json"):
                (self.path / name).with_name("text.txt").unlink(missing_ok=True)
        return self._keep({n: json.loads(files[n]) for n in allowed if PATHS.fullmatch(n)})

    def private(self) -> bool:
        return True  # who can see the folder is set where it lives

    # ---- audio, as files in audio/ ----
    def audio_names(self) -> set[str]:
        return {p.name for p in (self.path / "audio").glob("*.m4a") if not p.is_symlink()}

    def audio_upload(self, name: str, source: Path) -> None:
        _write(self.path / "audio" / name, source.read_bytes())

    def audio_download(self, name: str, target: Path) -> None:
        file = self.path / "audio" / name
        if file.is_symlink() or not file.is_file():
            raise ShareError("The audio has not arrived in the folder yet.")
        shutil.copyfile(file, target)

    def audio_delete(self, name: str) -> None:
        (self.path / "audio" / name).unlink(missing_ok=True)
