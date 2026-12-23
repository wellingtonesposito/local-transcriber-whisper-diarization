"""The revised transcript: a full, editable copy of the original.

`transcript.json` (the Original) is never modified. The first time a transcript is opened for revision it
is copied into a `Revision`, which the user can change freely: correct text, split a sentence, hand part of it
to another speaker, add an excerpt, replace a term everywhere.

Invariant: every excerpt has exactly one timed word per whitespace-separated token of its text. All
operations keep it, so word highlighting and splitting at any word stay accurate after edits.

Every word also has an id that it keeps for life (a corrected word keeps the id of the one it replaced),
so that codes can follow the words they were put on.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from typing import Any

from .model import Edits, Segment, Transcript, Word, strip_unset

REVISION_VERSION = 1
MAX_NAME = 80


class RevisionError(ValueError):
    """A change that cannot be applied (unknown excerpt, empty text, ...)."""


@dataclass
class Excerpt:
    id: int
    start: float
    end: float
    speaker: str
    text: str
    words: list[Word] = field(default_factory=list)
    orig: str | None = None   # text before the first correction
    moved: bool = False       # speaker changed by the user
    added: bool = False       # written by the user, not in the original
    deleted: bool = False

    @property
    def edited(self) -> bool:
        return self.moved or (self.orig is not None and self.orig != self.text)


@dataclass
class Revision:
    speakers: dict[str, str] = field(default_factory=dict)  # speaker id -> display name ("" = unnamed)
    excerpts: list[Excerpt] = field(default_factory=list)   # in time order
    next_id: int = 0
    version: int = REVISION_VERSION
    next_word_id: int = 0

    # ---- storage -------------------------------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        for x in d["excerpts"]:
            strip_unset(x["words"])
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Revision":
        excerpts = [Excerpt(**{**x, "words": [Word(**w) for w in x.get("words", [])]}) for x in d["excerpts"]]
        rev = cls(dict(d.get("speakers", {})), excerpts, d.get("next_id", 0), d.get("version", REVISION_VERSION),
                  d.get("next_word_id", 0))
        rev.number_words()  # copies made before words had ids
        return rev

    def number_words(self) -> bool:
        """Give every word that has no id a new one. True if any were given."""
        unnumbered = [w for x in self.excerpts for w in x.words if w.id is None]
        for w in unnumbered:
            w.id = self.next_word_id
            self.next_word_id += 1
        return bool(unnumbered)

    @classmethod
    def from_transcript(cls, t: Transcript, edits: Edits | None = None) -> "Revision":
        """Start revising. `edits` carries over corrections made before revisions existed."""
        edits = edits or Edits()
        rev = cls(speakers={s: (t.speakers.get(s, {}).get("name") or "") for s in t.speaker_ids()})
        for seg in t.segments:
            x = Excerpt(seg.id, seg.start, seg.end, seg.speaker, seg.text, list(seg.words))
            if len(x.words) != len(tokens(x.text)):
                x.words = align_words(x.words, x.text, x.start, x.end)
            e = edits.segments.get(str(seg.id), {})
            if e.get("text"):
                _rewrite(x, e["text"])
            x.deleted = bool(e.get("deleted"))
            rev.excerpts.append(x)
        for spk, name in edits.speakers.items():
            rev.speakers[spk] = name
        rev.next_id = max((x.id for x in rev.excerpts), default=-1) + 1
        rev.number_words()
        return rev

    def to_transcript(self, original: Transcript) -> Transcript:
        """The revised text in the shape exporters expect (removed excerpts left out)."""
        segments = [Segment(x.id, x.start, x.end, x.speaker, x.text, x.words) for x in self.excerpts if not x.deleted]
        return Transcript(
            media=dict(original.media), language=original.language, engine=original.engine, model=original.model,
            params=original.params, segments=segments,
            speakers={s: {"name": n or None} for s, n in self.speakers.items()},
        )

    # ---- lookups ------------------------------------------------------------------------
    def index(self, excerpt_id: int) -> int:
        for i, x in enumerate(self.excerpts):
            if x.id == excerpt_id:
                return i
        raise RevisionError("That excerpt no longer exists. Reload the page.")

    def get(self, excerpt_id: int) -> Excerpt:
        return self.excerpts[self.index(excerpt_id)]

    def change_count(self) -> int:
        return sum(1 for x in self.excerpts if x.edited or x.added or x.deleted)

    # ---- speakers -----------------------------------------------------------------------
    def rename_speakers(self, names: dict[str, str]) -> None:
        for spk, name in names.items():
            if spk in self.speakers:
                self.speakers[spk] = str(name).strip()[:MAX_NAME]

    def new_speaker(self) -> str:
        n = 0
        while f"SPEAKER_{n:02d}" in self.speakers:
            n += 1
        spk = f"SPEAKER_{n:02d}"
        self.speakers[spk] = ""
        return spk

    def resolve_speaker(self, speaker: str) -> str:
        if speaker == "new":
            return self.new_speaker()
        if speaker not in self.speakers:
            raise RevisionError("Unknown speaker.")
        return speaker

    def set_speaker(self, excerpt_id: int, speaker: str) -> None:
        x = self.get(excerpt_id)
        speaker = self.resolve_speaker(speaker)
        if x.speaker != speaker:
            x.speaker, x.moved = speaker, True

    def assign_words(self, start_id: int, start_word: int, end_id: int, end_word: int, speaker: str) -> None:
        """Give the words from (start_id, start_word) to (end_id, end_word), inclusive, to `speaker`,
        splitting excerpts so that only the selected words move."""
        i, j = self.index(start_id), self.index(end_id)
        if i > j or (i == j and start_word > end_word):
            i, j, start_id, end_id, start_word, end_word = j, i, end_id, start_id, end_word, start_word
        first, last = self.excerpts[i], self.excerpts[j]
        if not (0 <= start_word < len(tokens(first.text)) and 0 <= end_word < len(tokens(last.text))):
            raise RevisionError("That selection is out of date. Reload the page.")
        speaker = self.resolve_speaker(speaker)
        if end_word < len(tokens(last.text)) - 1:  # split the tail first: it does not move indices before it
            self.split(end_id, end_word + 1)
        if start_word > 0:
            tail = self.split(start_id, start_word)
            i += 1
            j += 1
            if start_id == end_id:
                end_id = tail.id
        for x in self.excerpts[i:j + 1]:
            if x.speaker != speaker and not x.deleted:
                x.speaker, x.moved = speaker, True

    # ---- excerpts -----------------------------------------------------------------------
    def split(self, excerpt_id: int, word: int) -> Excerpt:
        """Split before token `word`; returns the new second part."""
        i = self.index(excerpt_id)
        x = self.excerpts[i]
        toks = tokens(x.text)
        if not 0 < word < len(toks):
            raise RevisionError("Nothing to split there.")
        tail = Excerpt(self.next_id, x.words[word].start, x.end, x.speaker, " ".join(toks[word:]), x.words[word:],
                       moved=x.moved, added=x.added, deleted=x.deleted)
        self.next_id += 1
        head_end = x.words[word - 1].end
        if x.orig is not None and x.orig != x.text:  # keep the "edited" marker on both halves
            tail.orig = ""
            x.orig = ""
        x.text, x.words, x.end = " ".join(toks[:word]), x.words[:word], max(x.start, head_end)
        self.excerpts.insert(i + 1, tail)
        return tail

    def set_text(self, excerpt_id: int, text: str) -> None:
        text = " ".join(str(text).split())
        if not text:
            raise RevisionError("An excerpt can't be empty. Remove it instead.")
        x = self.get(excerpt_id)
        if text != x.text:
            _rewrite(x, text)
            self.number_words()

    def set_deleted(self, excerpt_id: int, deleted: bool) -> None:
        self.get(excerpt_id).deleted = bool(deleted)

    def add(self, speaker: str, start: float, text: str, after_id: int | None = None) -> Excerpt:
        text = " ".join(str(text).split())
        if not text:
            raise RevisionError("Type what was said.")
        speaker = self.resolve_speaker(speaker)
        start = max(0.0, float(start))
        if after_id is None:
            at = sum(1 for x in self.excerpts if x.start <= start)
        else:
            at = self.index(after_id) + 1
        # Excerpts stay in time order (playback follows them), so keep the start between the neighbours.
        if at > 0:
            start = max(start, self.excerpts[at - 1].start)
        following = self.excerpts[at].start if at < len(self.excerpts) else None
        if following is not None:
            start = min(start, following)
        end = start + max(1.0, 0.35 * len(text.split()))
        if following is not None and following > start:
            end = min(end, following)
        x = Excerpt(self.next_id, round(start, 2), round(end, 2), speaker, text, align_words([], text, start, end), added=True)
        self.next_id += 1
        self.excerpts.insert(at, x)
        self.number_words()
        return x

    # ---- codes on words --------------------------------------------------------------------
    def span(self, start_id: int, start_word: int, end_id: int, end_word: int) -> list[Word]:
        """The words from (start_id, start_word) to (end_id, end_word), inclusive, leaving out removed excerpts."""
        i, j = self.index(start_id), self.index(end_id)
        if i > j or (i == j and start_word > end_word):
            i, j, start_word, end_word = j, i, end_word, start_word
        if not (0 <= start_word < len(self.excerpts[i].words) and 0 <= end_word < len(self.excerpts[j].words)):
            raise RevisionError("That selection is out of date. Reload the page.")
        out: list[Word] = []
        for k in range(i, j + 1):
            x = self.excerpts[k]
            if not x.deleted:
                out += x.words[start_word if k == i else 0:end_word + 1 if k == j else len(x.words)]
        if not out:
            raise RevisionError("Select some words to code.")
        return out

    def mark(self, coding_id: str, words: list[Word]) -> None:
        for w in words:
            if coding_id not in w.codes:
                w.codes.append(coding_id)

    def unmark(self, coding_id: str) -> None:
        for x in self.excerpts:
            for w in x.words:
                if coding_id in w.codes:
                    w.codes.remove(coding_id)

    def coding_spans(self) -> dict[str, dict[str, Any]]:
        """Where each coding is now: its word ids, the quoted text, its times and who was speaking."""
        spans: dict[str, dict[str, Any]] = {}
        position = 0
        for x in self.excerpts:
            if x.deleted:
                continue
            for w in x.words:
                for coding_id in w.codes:
                    s = spans.get(coding_id)
                    if s is None:
                        s = spans[coding_id] = {"words": [], "quote": "", "start": w.start, "end": w.end,
                                                "speaker": x.speaker, "last": position - 1}
                    gap = "" if not s["quote"] else " " if s["last"] == position - 1 else " … "
                    s["quote"] += gap + w.w.strip()
                    s["words"].append(w.id)
                    s["end"] = max(s["end"], w.end)
                    s["last"] = position
                position += 1
        for s in spans.values():
            del s["last"]
        return spans

    # ---- find and replace ------------------------------------------------------------------
    def replace(self, find: str, repl: str, match_case: bool = False, whole_word: bool = True,
                only_id: int | None = None, occurrence: int | None = None) -> int:
        """Replace `find` in the excerpts that are not removed. With `only_id`/`occurrence`, just that one match."""
        pattern = search_pattern(find, match_case, whole_word)
        done = 0
        for x in self.excerpts:
            if x.deleted or (only_id is not None and x.id != only_id):
                continue
            seen = -1

            def sub(m: re.Match) -> str:
                nonlocal seen, done
                seen += 1
                if occurrence is not None and seen != occurrence:
                    return m.group(0)
                done += 1
                return repl

            text = " ".join(pattern.sub(sub, x.text).split())
            if text == x.text:
                continue
            if text:
                _rewrite(x, text)
            else:
                x.deleted = True
        self.number_words()
        return done


def search_pattern(find: str, match_case: bool, whole_word: bool) -> re.Pattern:
    if not find.strip():
        raise RevisionError("Type the word or phrase to find.")
    body = re.escape(find.strip())
    if whole_word:
        body = rf"(?<!\w){body}(?!\w)"
    return re.compile(body, 0 if match_case else re.IGNORECASE)


def tokens(text: str) -> list[str]:
    return text.split()


def _rewrite(x: Excerpt, text: str) -> None:
    if x.orig is None:
        x.orig = x.text
    x.words = align_words(x.words, text, x.start, x.end)
    x.text = " ".join(tokens(text))


def _spread(toks: list[str], start: float, end: float) -> list[Word]:
    """Time `toks` across [start, end] in proportion to their length."""
    total = sum(len(t) + 1 for t in toks) or 1
    out, acc, span = [], 0, max(0.0, end - start)
    for t in toks:
        a = start + span * acc / total
        acc += len(t) + 1
        out.append(Word(t, round(a, 3), round(start + span * acc / total, 3)))
    return out


def align_words(old: list[Word], text: str, start: float, end: float) -> list[Word]:
    """Word timings for `text`, keeping the exact times of words that did not change.

    Ids and codes carry over too: unchanged words keep theirs, replacements take over the ids of the words they
    replace and all their codes, and a word typed in the middle of a coded passage gets that code.
    """
    new = tokens(text)
    if not old:
        return _spread(new, start, end)
    old_toks = [w.w.strip() for w in old]
    out: list[Word] = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, old_toks, new, autojunk=False).get_opcodes():
        if tag == "equal":
            out += [Word(new[j1 + k], old[i1 + k].start, old[i1 + k].end, old[i1 + k].p, old[i1 + k].id,
                         list(old[i1 + k].codes)) for k in range(i2 - i1)]
        elif tag == "replace":
            replaced = _spread(new[j1:j2], old[i1].start, old[i2 - 1].end)
            for w, before in zip(replaced, old[i1:i2]):
                w.id = before.id
            codes = list(dict.fromkeys(c for w in old[i1:i2] for c in w.codes))
            for w in replaced:
                w.codes = list(codes)
            out += replaced
        elif tag == "insert":  # squeeze into the pause before the next word (or after the last one)
            left = old[i1 - 1].end if i1 else start
            right = old[i1].start if i1 < len(old) else max(end, left)
            inserted = _spread(new[j1:j2], left, max(left, right))
            if 0 < i1 < len(old):
                around = [c for c in old[i1 - 1].codes if c in old[i1].codes]
                for w in inserted:
                    w.codes = list(around)
            out += inserted
    return out
