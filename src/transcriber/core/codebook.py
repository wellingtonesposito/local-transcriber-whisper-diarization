"""The codebook of a project: a tree of codes and subcodes, plus named sets that cut across it.

A code with no color of its own shows its parent's, so coloring a parent colors the whole group.
"""
from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field

# Distinct in light and dark, and none close to the yellow that marks the word being played.
PALETTE = ["#D85A30", "#1D9E75", "#7F77DD", "#378ADD", "#D4537E", "#639922", "#8B5E3C", "#5E6C84"]
NO_COLOR = "#878787"
PATH_SEP = ">"
MAX_NAME = 100
MAX_TEXT = 4000
TEXT_FIELDS = ("definition", "include_when", "exclude_when", "example", "memo")
_COLOR = re.compile(r"#[0-9A-Fa-f]{6}")


class CodebookError(ValueError):
    """A change that cannot be applied (duplicate name, a code moved into itself, ...)."""


def new_id() -> str:
    return str(uuid.uuid4())  # also a valid REFI-QDA GUID, and never collides between two people


@dataclass
class Code:
    id: str
    name: str
    parent_id: str | None = None
    color: str | None = None  # None: the parent's color
    definition: str = ""
    include_when: str = ""
    exclude_when: str = ""
    example: str = ""
    memo: str = ""
    created_by: str = ""
    created_at: float = 0.0
    updated_by: str = ""
    updated_at: float = 0.0
    position: int = 0  # order among its siblings; equal positions fall back to the alphabet


@dataclass
class CodeSet:
    id: str
    name: str
    code_ids: list[str] = field(default_factory=list)
    created_by: str = ""
    created_at: float = 0.0


@dataclass
class ImportCode:
    """A code read from a file, placed by its path of names from the top."""

    path: tuple[str, ...]
    guid: str | None = None
    color: str | None = None
    fields: dict[str, str] = field(default_factory=dict)


@dataclass
class ImportSet:
    name: str
    guid: str | None = None
    members: list[tuple[str, ...]] = field(default_factory=list)  # code paths


def clean_name(name: str) -> str:
    name = " ".join(str(name or "").split())
    if not name:
        raise CodebookError("Give the code a name.")
    if PATH_SEP in name:
        raise CodebookError("Names can't contain the > sign; it separates a code from its subcode.")
    return name[:MAX_NAME]


def clean_color(color) -> str | None:
    if color in (None, ""):
        return None
    if not _COLOR.fullmatch(str(color)):
        raise CodebookError("A color must look like #1D9E75.")
    return str(color).upper()


@dataclass
class Codebook:
    codes: list[Code] = field(default_factory=list)
    sets: list[CodeSet] = field(default_factory=list)

    # ---- lookups --------------------------------------------------------------------------
    def get(self, code_id: str) -> Code:
        for c in self.codes:
            if c.id == code_id:
                return c
        raise CodebookError("That code no longer exists. Reload the page.")

    def get_set(self, set_id: str) -> CodeSet:
        for s in self.sets:
            if s.id == set_id:
                return s
        raise CodebookError("That set no longer exists. Reload the page.")

    def children(self, parent_id: str | None) -> list[Code]:
        return sorted((c for c in self.codes if c.parent_id == parent_id), key=lambda c: (c.position, c.name.casefold()))

    def tree(self) -> list[tuple[Code, int]]:
        """Every code with its depth, each parent directly before its subcodes."""
        out: list[tuple[Code, int]] = []

        def walk(parent: str | None, depth: int) -> None:
            for c in self.children(parent):
                out.append((c, depth))
                walk(c.id, depth + 1)

        walk(None, 0)
        return out

    def ancestors(self, code: Code) -> list[Code]:
        """Parent first, then grandparent, and so on."""
        out: list[Code] = []
        seen = {code.id}
        while code.parent_id and code.parent_id not in seen:
            code = self.get(code.parent_id)
            seen.add(code.id)
            out.append(code)
        return out

    def path(self, code: Code) -> tuple[str, ...]:
        return tuple(c.name for c in reversed(self.ancestors(code))) + (code.name,)

    def shown_color(self, code: Code) -> str:
        return next((c.color for c in [code, *self.ancestors(code)] if c.color), NO_COLOR)

    # ---- changing codes -------------------------------------------------------------------
    def _free_name(self, name: str, parent_id: str | None, ignore: str | None = None) -> bool:
        return all(c.id == ignore or c.name.casefold() != name.casefold() for c in self.children(parent_id))

    def _unused_name(self, name: str, parent_id: str | None, ignore: str) -> str:
        n, candidate = 1, name
        while not self._free_name(candidate, parent_id, ignore):
            n += 1
            candidate = f"{name} ({n})"
        return candidate

    def _end(self, parent_id: str | None) -> int:
        return max((c.position for c in self.codes if c.parent_id == parent_id), default=-1) + 1

    def _next_color(self) -> str:
        used = [c.color for c in self.codes if c.parent_id is None]
        return min(PALETTE, key=lambda p: (used.count(p), PALETTE.index(p)))

    def add(self, name: str, parent_id: str | None = None, by: str = "", color: str | None = None,
            code_id: str | None = None, **fields: str) -> Code:
        name = clean_name(name)
        if parent_id:
            self.get(parent_id)
        if not self._free_name(name, parent_id or None):
            raise CodebookError(f"There is already a code called “{name}” here.")
        color = clean_color(color)
        if color is None and not parent_id:
            color = self._next_color()
        now = time.time()
        code = Code(code_id or new_id(), name, parent_id or None, color, created_by=by, created_at=now,
                    updated_by=by, updated_at=now, position=self._end(parent_id or None))
        for key in TEXT_FIELDS:
            setattr(code, key, str(fields.get(key) or "").strip()[:MAX_TEXT])
        self.codes.append(code)
        return code

    def update(self, code_id: str, changes: dict, by: str = "") -> Code:
        code = self.get(code_id)
        if "name" in changes:
            name = clean_name(changes["name"])
            if not self._free_name(name, code.parent_id, code.id):
                raise CodebookError(f"There is already a code called “{name}” here.")
            code.name = name
        if "color" in changes:
            color = clean_color(changes["color"])
            code.color = color or (None if code.parent_id else self._next_color())
        for key in TEXT_FIELDS:
            if key in changes:
                setattr(code, key, str(changes[key] or "").strip()[:MAX_TEXT])
        code.updated_by, code.updated_at = by, time.time()
        return code

    def move(self, code_id: str, parent_id: str | None, by: str = "") -> None:
        code = self.get(code_id)
        parent_id = parent_id or None
        if parent_id == code.parent_id:
            return
        if parent_id:
            parent = self.get(parent_id)
            if parent.id == code.id or code in self.ancestors(parent):
                raise CodebookError("A code can't go inside itself or its own subcodes.")
        if not self._free_name(code.name, parent_id, code.id):
            raise CodebookError(f"There is already a code called “{code.name}” there.")
        # Joining a group takes its color; leaving every group keeps the color it had.
        code.color = None if parent_id else self.shown_color(code)
        code.position = self._end(parent_id)
        code.parent_id = parent_id
        code.updated_by, code.updated_at = by, time.time()

    def place(self, code_id: str, parent_id: str | None, before: str | None = None, by: str = "") -> None:
        """Put a code inside `parent_id` (None: top level), just before the code `before` (None: last)."""
        self.move(code_id, parent_id, by)
        code = self.get(code_id)
        siblings = [c for c in self.children(code.parent_id) if c is not code]
        at = len(siblings)
        if before and before != code_id:
            target = self.get(before)
            if target not in siblings:
                raise CodebookError("The codes have changed. Reload the page.")
            at = siblings.index(target)
        elif before == code_id:
            return
        siblings.insert(at, code)
        for position, sibling in enumerate(siblings):
            sibling.position = position
        code.updated_by, code.updated_at = by, time.time()

    def delete(self, code_id: str, by: str = "") -> None:
        """Remove one code. Its subcodes move up a level and keep their look."""
        code = self.get(code_id)
        color = self.shown_color(code)
        children = self.children(code.id)
        order = [s for c in self.children(code.parent_id) for s in (children if c is code else [c])]
        for child in children:
            if not code.parent_id and not child.color:
                child.color = color
            child.name = self._unused_name(child.name, code.parent_id, child.id)
            child.parent_id = code.parent_id
            child.updated_by, child.updated_at = by, time.time()
        self.codes.remove(code)
        for position, sibling in enumerate(order):  # the subcodes take its place in the list
            sibling.position = position
        for s in self.sets:
            s.code_ids = [c for c in s.code_ids if c != code_id]

    def merge(self, source_id: str, into_id: str, by: str = "") -> None:
        """Fold `source` into `into`: subcodes, set memberships and notes move across."""
        source, into = self.get(source_id), self.get(into_id)
        if source is into:
            raise CodebookError("Choose a different code to merge into.")
        if source in self.ancestors(into):
            raise CodebookError("A code can't be merged into its own subcode.")
        for child in self.children(source.id):
            child.name = self._unused_name(child.name, into.id, child.id)
            child.position = self._end(into.id)
            child.parent_id = into.id
            child.updated_by, child.updated_at = by, time.time()
        for s in self.sets:
            if source.id in s.code_ids:
                s.code_ids = [c for c in s.code_ids if c != source.id]
                if into.id not in s.code_ids:
                    s.code_ids.append(into.id)
        note = [f"Merged from “{source.name}”."]
        note += [f"{label}: {text}" for label, text in (("Definition", source.definition), ("Memo", source.memo)) if text]
        into.memo = "\n".join(filter(None, [into.memo, *note]))[:MAX_TEXT]
        into.updated_by, into.updated_at = by, time.time()
        self.codes.remove(source)

    # ---- sets ------------------------------------------------------------------------------
    def add_set(self, name: str, code_ids: list[str] | None = None, by: str = "", set_id: str | None = None) -> CodeSet:
        name = self._set_name(name)
        s = CodeSet(set_id or new_id(), name, [], by, time.time())
        self.sets.append(s)
        self._set_members(s, code_ids or [])
        return s

    def update_set(self, set_id: str, changes: dict) -> None:
        s = self.get_set(set_id)
        if "name" in changes:
            s.name = self._set_name(changes["name"], s.id)
        if "code_ids" in changes:
            self._set_members(s, list(changes["code_ids"]))

    def delete_set(self, set_id: str) -> None:
        self.sets.remove(self.get_set(set_id))

    def _set_name(self, name: str, ignore: str | None = None) -> str:
        name = " ".join(str(name or "").split()).replace(";", ",")[:MAX_NAME]
        if not name:
            raise CodebookError("Give the set a name.")
        if any(s.id != ignore and s.name.casefold() == name.casefold() for s in self.sets):
            raise CodebookError(f"There is already a set called “{name}”.")
        return name

    def _set_members(self, s: CodeSet, code_ids: list[str]) -> None:
        for code_id in code_ids:
            self.get(code_id)
        s.code_ids = list(dict.fromkeys(code_ids))

    # ---- importing ------------------------------------------------------------------------
    def _find(self, path: tuple[str, ...]) -> Code | None:
        parent = None
        for name in path:
            parent_id = parent.id if parent else None
            parent = next((c for c in self.children(parent_id) if c.name.casefold() == name.casefold()), None)
            if parent is None:
                return None
        return parent

    def merge_import(self, codes: list[ImportCode], sets: list[ImportSet], by: str = "") -> dict:
        """Add what is new; for codes you already have, only fill in what you left empty. Returns a report."""
        added: list[str] = []
        updated: list[str] = []
        unchanged = 0
        placed: dict[tuple[str, ...], Code] = {}
        for item in sorted(codes, key=lambda i: len(i.path)):  # parents before their subcodes
            path = tuple(clean_name(p) for p in item.path)
            by_guid = next((c for c in self.codes if c.id == item.guid), None) if item.guid else None
            existing = by_guid or self._find(path)
            if existing is None:
                parent = None
                for depth in range(1, len(path)):  # create any missing parents on the way down
                    step = self._find(path[:depth])
                    if step is None:
                        step = self.add(path[depth - 1], parent.id if parent else None, by)
                        added.append(" › ".join(self.path(step)))
                    parent = step
                guid = item.guid if item.guid and all(c.id != item.guid for c in self.codes) else None
                color = clean_color(item.color)
                if parent and color == self.shown_color(parent):
                    color = None
                code = self.add(path[-1], parent.id if parent else None, by, color, guid, **item.fields)
                added.append(" › ".join(self.path(code)))
            else:
                code = existing
                missing = {k: v for k, v in item.fields.items() if k in TEXT_FIELDS and v and not getattr(code, k)}
                if missing:
                    self.update(code.id, missing, by)
                    updated.append(" › ".join(self.path(code)))
                else:
                    unchanged += 1
            placed[path] = code
        new_sets: list[str] = []
        for item in sets:
            members = [c.id for p in item.members if (c := placed.get(p) or self._find(p))]
            existing = next((s for s in self.sets
                             if s.id == item.guid or s.name.casefold() == " ".join(item.name.split()).casefold()), None)
            if existing is None:
                guid = item.guid if item.guid else None
                new_sets.append(self.add_set(item.name, members, by, guid).name)
            else:
                extra = [m for m in members if m not in existing.code_ids]
                if extra:
                    self._set_members(existing, existing.code_ids + extra)
                    new_sets.append(existing.name)
        return {"added": added, "updated": updated, "unchanged": unchanged, "sets": new_sets}

    def as_import(self) -> tuple[list[ImportCode], list[ImportSet]]:
        """This codebook in the form `merge_import` takes, for copying it into another project."""
        codes = [ImportCode(self.path(c), c.id, self.shown_color(c), {k: getattr(c, k) for k in TEXT_FIELDS})
                 for c, _ in self.tree()]
        by_id = {c.id: self.path(c) for c in self.codes}
        return codes, [ImportSet(s.name, s.id, [by_id[c] for c in s.code_ids if c in by_id]) for s in self.sets]
