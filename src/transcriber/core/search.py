"""Finding a word or phrase in every transcript, so that what is found can be coded."""
from __future__ import annotations

import bisect

from .analysis import CONTEXT
from .revision import Revision, search_pattern


def spoken(rev: Revision) -> list[tuple]:
    """Every word still in the transcript, in order: (word, the excerpt it is in)."""
    return [(w, x) for x in rev.excerpts if not x.deleted for w in x.words]


def find(rev: Revision, query: str, match_case: bool = False, whole_word: bool = True) -> list[dict]:
    """Matches within one speaker's turn. A phrase may run over a sentence break, but not into another speaker.

    Each hit gives the ids of its first and last word, the same for the whole sentence(s) around it, who said it
    and when, the words around it, and the codings already on the matched words.
    """
    pattern = search_pattern(query, match_case, whole_word)
    words = spoken(rev)
    turns: list[list[int]] = []  # first and last position of each turn
    for i, (_, x) in enumerate(words):
        if turns and words[i - 1][1].speaker == x.speaker:
            turns[-1][1] = i
        else:
            turns.append([i, i])
    hits = []
    for first, last in turns:
        starts, parts, length = [], [], 0
        for w, _ in words[first:last + 1]:
            starts.append(length)
            parts.append(w.w.strip())
            length += len(parts[-1]) + 1
        for match in pattern.finditer(" ".join(parts)):
            a = first + bisect.bisect_right(starts, match.start()) - 1
            b = first + bisect.bisect_right(starts, match.end() - 1) - 1
            begin, end = a, b
            while begin > first and words[begin - 1][1] is words[a][1]:
                begin -= 1
            while end < last and words[end + 1][1] is words[b][1]:
                end += 1
            low, high = max(first, a - CONTEXT), min(last, b + CONTEXT)
            text = lambda i, j: " ".join(words[k][0].w.strip() for k in range(i, j + 1))  # noqa: E731
            pieces = [{"t": text(low, a - 1), "on": False}] if a > low else []
            pieces.append({"t": text(a, b), "on": True})
            if b < high:
                pieces.append({"t": text(b + 1, high), "on": False})
            speaker = words[a][1].speaker
            hits.append({"first": words[a][0].id, "last": words[b][0].id, "sentence_first": words[begin][0].id,
                         "sentence_last": words[end][0].id, "speaker": rev.speakers.get(speaker) or speaker,
                         "start": words[a][0].start, "pieces": pieces, "before": low > first, "after": high < last,
                         "codings": list(dict.fromkeys(c for k in range(a, b + 1) for c in words[k][0].codes))})
    return hits
