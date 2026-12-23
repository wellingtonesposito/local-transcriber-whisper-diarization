"""Looking across coded passages: which ones answer a question, and how codes spread over transcripts and speakers.

A *passage* is one coding: a code on some words. Two passages are *together* when they share words ("overlap") or
touch the same speaker turn ("turn"); a turn is what the screen shows as one block.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .codebook import Codebook
from .revision import Revision

UNITS = ("overlap", "turn")
CONTEXT = 12  # words shown either side of a passage


@dataclass
class Turn:
    speaker: str  # display name
    start: float
    end: float
    first: int  # position of its first word in the transcript
    last: int
    attrs: dict = field(default_factory=dict)  # survey answers: role, group...


@dataclass
class Passage:
    id: str
    code_id: str
    media_id: str
    memo: str
    by: str
    at: float  # when it was coded
    words: list[int]  # positions in the transcript
    turns: list[int]
    speakers: list[str]
    start: float
    end: float
    quote: str


@dataclass
class Doc:
    id: str
    name: str
    words: list[str]
    turns: list[Turn]
    passages: list[Passage]
    timed: bool = True  # False for imports without times
    _together: dict = field(default_factory=dict, repr=False)

    def together(self, unit: str) -> dict[str, set[str]]:
        """For each passage, the ids of those together with it (itself included)."""
        if unit not in self._together:
            sets = [(p.id, set(p.words if unit == "overlap" else p.turns)) for p in self.passages]
            self._together[unit] = {a: {b for b, other in sets if mine & other} for a, mine in sets}
        return self._together[unit]


def build_doc(media_id: str, name: str, rev: Revision, codings: list[dict], meta: dict | None = None) -> Doc:
    """A transcript as analysis sees it. `codings` are database rows; unplaced ones are left out."""
    meta = meta or {}
    attributes = meta.get("attributes") or {}
    words: list[str] = []
    turns: list[Turn] = []
    turn_of: list[int] = []
    where: dict[int, int] = {}
    previous = None
    for x in rev.excerpts:
        if x.deleted or not x.words:
            continue
        if x.speaker != previous:
            turns.append(Turn(rev.speakers.get(x.speaker) or x.speaker, x.start, x.end, len(words), len(words),
                              attributes.get(x.speaker) or {}))
            previous = x.speaker
        for w in x.words:
            where[w.id] = len(words)
            words.append(w.w.strip())
            turn_of.append(len(turns) - 1)
        turns[-1].end, turns[-1].last = x.end, len(words) - 1
    passages = []
    for row in codings:
        at = sorted(where[i] for i in row["words"] if i in where)
        if not row["placed"] or not at:
            continue
        touched = sorted({turn_of[i] for i in at})
        passages.append(Passage(
            row["id"], row["code_id"], media_id, row["memo"], row["created_by"], row["created_at"], at, touched,
            list(dict.fromkeys(turns[t].speaker for t in touched)), row["start_time"] or turns[touched[0]].start,
            row["end_time"] or turns[touched[-1]].end, row["quote"]))
    passages.sort(key=lambda p: (p.words[0], p.words[-1]))
    return Doc(media_id, name, words, turns, passages, meta.get("timed", True))


def attributes_of(doc: Doc, passage: Passage) -> list[dict]:
    return [doc.turns[t].attrs for t in passage.turns]


def family(book: Codebook, code_id: str) -> set[str]:
    """A code and everything under it."""
    out, found = {code_id}, True
    while found:
        more = {c.id for c in book.codes if c.parent_id in out} - out
        out |= more
        found = bool(more)
    return out


@dataclass
class Question:
    any: list[str] = field(default_factory=list)  # code ids; a code stands for its subcodes too
    all: list[str] = field(default_factory=list)
    none: list[str] = field(default_factory=list)
    unit: str = "overlap"
    media: str = ""
    speaker: str = ""
    coder: str = ""
    set: str = ""
    attrs: dict[str, str] = field(default_factory=dict)  # survey attributes to match, e.g. {"role": "lead"}


def _pool(doc: Doc, book: Codebook, q: Question) -> dict[str, Passage]:
    """The passages that count at all: known codes, and this coder's if one is chosen."""
    known = {c.id for c in book.codes}
    return {p.id: p for p in doc.passages if p.code_id in known and (not q.coder or p.by == q.coder)}


def _listed(doc: Doc, book: Codebook, q: Question, p: Passage) -> bool:
    chosen = next((s for s in book.sets if s.id == q.set), None)
    return ((not chosen or p.code_id in chosen.code_ids) and (not q.speaker or q.speaker in p.speakers)
            and all(any(a.get(k) == v for a in attributes_of(doc, p)) for k, v in q.attrs.items()))


def search(docs: list[Doc], book: Codebook, q: Question) -> list[tuple[Doc, list[Passage]]]:
    """Passages that answer the question, grouped where they are together."""
    any_of = set().union(*(family(book, c) for c in q.any)) if q.any else set()
    all_of = [family(book, c) for c in q.all]
    none_of = set().union(*(family(book, c) for c in q.none)) if q.none else set()
    wanted = any_of.union(*all_of)
    groups = []
    for doc in docs:
        if q.media and doc.id != q.media:
            continue
        pool, together = _pool(doc, book, q), doc.together(q.unit)
        matched = []
        for p in doc.passages:
            if p.id not in pool or not _listed(doc, book, q, p) or (wanted and p.code_id not in wanted):
                continue
            nearby = {pool[i].code_id for i in together[p.id] if i in pool}
            if (any_of and not nearby & any_of) or not all(nearby & f for f in all_of) or nearby & none_of:
                continue
            matched.append(p)
        groups += [(doc, group) for group in _connected(matched, together)]
    return groups


def _connected(passages: list[Passage], together: dict[str, set[str]]) -> list[list[Passage]]:
    """Split passages into runs that are linked to one another, keeping transcript order."""
    left = {p.id: p for p in passages}
    groups = []
    for p in passages:
        if p.id not in left:
            continue
        group, queue = [], [left.pop(p.id)]
        while queue:
            one = queue.pop()
            group.append(one)
            queue += [left.pop(i) for i in together[one.id] if i in left]
        groups.append(sorted(group, key=lambda x: (x.words[0], x.words[-1])))
    return groups


def card(doc: Doc, book: Codebook, q: Question, group: list[Passage]) -> dict:
    """One result as the screen shows it: the words around the passage, with the coded ones marked."""
    marked = {i for p in group for i in p.words}
    turns = sorted({t for p in group for t in p.turns})
    low = max(min(marked) - CONTEXT, doc.turns[turns[0]].first)
    high = min(max(marked) + CONTEXT, doc.turns[turns[-1]].last)
    pieces: list[dict] = []
    for i in range(low, high + 1):
        on = i in marked
        if pieces and pieces[-1]["on"] == on:
            pieces[-1]["t"] += " " + doc.words[i]
        else:
            pieces.append({"t": doc.words[i], "on": on})
    matched = {p.id for p in group}
    # other codes on the same words are part of the picture too
    also = [p for p in _pool(doc, book, q).values()
            if p.id not in matched and marked & set(p.words) and _listed(doc, book, q, p)]
    attrs = {k: v for t in turns for k, v in doc.turns[t].attrs.items()}
    return {"media_id": doc.id, "media": doc.name, "at": group[0].id, "attrs": attrs,
            "start": min(p.start for p in group) if doc.timed else None,
            "speakers": list(dict.fromkeys(s for p in group for s in p.speakers)),
            "before": low > doc.turns[turns[0]].first, "after": high < doc.turns[turns[-1]].last, "pieces": pieces,
            "codes": list(dict.fromkeys(p.code_id for p in [*group, *also])),
            "coders": list(dict.fromkeys(p.by for p in [*group, *also] if p.by)),
            "memos": [{"code_id": p.code_id, "memo": p.memo, "by": p.by} for p in [*group, *also] if p.memo]}


def spread(docs: list[Doc], book: Codebook, q: Question, by: str) -> dict:
    """Coded passages per code (subcodes included): in each transcript (by="media"), for each speaker, or for
    each value of a survey attribute (by="attr:role")."""
    chosen = next((s for s in book.sets if s.id == q.set), None)
    pool, where = [], {}
    for d in docs:
        if not q.media or d.id == q.media:
            for p in _pool(d, book, q).values():
                if _listed(d, book, q, p):
                    pool.append(p)
                    where[p.id] = d
    if by.startswith("attr:"):
        key = by[5:]
        values = sorted({t.attrs[key] for d in docs for t in d.turns if key in t.attrs})
        columns = [{"key": v, "name": v} for v in values]
        keys = lambda p: {a.get(key) for a in attributes_of(where[p.id], p)}  # noqa: E731
    elif by == "media":
        columns = [{"key": d.id, "name": d.name} for d in docs if not q.media or d.id == q.media]
        keys = lambda p: [p.media_id]  # noqa: E731
    else:
        names = sorted({t.speaker for d in docs for t in d.turns if not q.media or d.id == q.media})
        columns = [{"key": n, "name": n} for n in names if not q.speaker or n == q.speaker]
        keys = lambda p: p.speakers  # noqa: E731
    rows = []
    for code, depth in book.tree():
        below = family(book, code.id)
        if chosen and not below & set(chosen.code_ids):
            continue
        mine = [p for p in pool if p.code_id in below]
        rows.append({"id": code.id, "depth": depth, "cells": [sum(c["key"] in keys(p) for p in mine) for c in columns],
                     "total": len(mine), "transcripts": len({p.media_id for p in mine})})
    return {"columns": columns, "rows": rows}


def crossing(docs: list[Doc], book: Codebook, q: Question) -> dict:
    """How often each pair of codes is found together: the number of results "All of A and B" gives.

    A code and its own subcode are not a pair (None).
    """
    present = {p.code_id for d in docs if not q.media or d.id == q.media
               for p in _pool(d, book, q).values() if _listed(d, book, q, p)}
    codes = [(c, depth) for c, depth in book.tree() if family(book, c.id) & present]
    kin = {c.id: family(book, c.id) for c, _ in codes}
    cells: list[list[int | None]] = [[None] * len(codes) for _ in codes]
    base = dict(unit=q.unit, media=q.media, speaker=q.speaker, coder=q.coder, set=q.set, attrs=q.attrs)
    for i, (a, _) in enumerate(codes):
        cells[i][i] = len(search(docs, book, Question(all=[a.id], **base)))
        for j in range(i + 1, len(codes)):
            b = codes[j][0]
            if b.id not in kin[a.id] and a.id not in kin[b.id]:
                cells[i][j] = cells[j][i] = len(search(docs, book, Question(all=[a.id, b.id], **base)))
    return {"codes": [{"id": c.id, "depth": depth} for c, depth in codes], "cells": cells}
