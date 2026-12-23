"""Reading transcripts made elsewhere (TXT, DOCX, VTT, SRT) and survey answers (CSV) so they can be coded."""
from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass, field

from .model import Segment, Transcript

TRANSCRIPT_EXTS = (".txt", ".docx", ".vtt", ".srt")
MAX_BYTES = 10 * 1024 * 1024
MAX_SEGMENTS = 20000
MAX_ANSWERS = 5000
ROLES = ("id", "question", "attribute", "skip")

_TIME = r"(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?"
_CUE = re.compile(rf"^\s*{_TIME}\s*-->\s*{_TIME}")
_STAMP = re.compile(rf"^\s*[\[(]?{_TIME}(?:\s*(?:-|–|-->)\s*{_TIME})?[\])]?\s*[-–|]?\s*")
_LABEL = re.compile(r"^([^\W\d_][\w .’'\-]{0,39}?|SPEAKER_\d+|[A-Z]\d{1,3})\s*:\s+(?=\S)")
_HEADER = re.compile(rf"^([^\W\d_][\w .’'\-]{{0,39}}?)\s{{2,}}[\[(]?{_TIME}[\])]?\s*$")  # "Ana Silva  0:05"
_NOT_SPEAKERS = {"note", "http", "https", "ps", "nb"}


class ImportError_(ValueError):
    pass


@dataclass
class Line:
    text: str
    speaker: str = ""
    start: float | None = None
    end: float | None = None


def _seconds(h, m, s, ms) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + (int(ms.ljust(3, "0")) / 1000 if ms else 0)


def decode(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    if b"\x00" in data:
        raise ImportError_("That is not a text file.")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")  # what Windows programs often write


def _label(text: str) -> tuple[str, str]:
    m = _LABEL.match(text)
    if m and m.group(1).strip().lower() not in _NOT_SPEAKERS and len(m.group(1).split()) <= 4:
        return m.group(1).strip(), text[m.end():]
    return "", text


# ------------------------------------------------------------------ captions
def _captions(text: str) -> list[Line]:
    lines: list[Line] = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n")):
        rows = [r for r in block.split("\n") if r.strip()]
        at = next((i for i, r in enumerate(rows) if _CUE.match(r)), None)
        if at is None:
            continue
        times = _CUE.match(rows[at]).groups()
        start, end = _seconds(*times[:4]), _seconds(*times[4:])
        said, speaker = [], ""
        for row in rows[at + 1:]:
            voice = re.match(r"^\s*<v(?:\.[\w.-]+)?\s+([^>]+)>", row)
            if voice:
                speaker = voice.group(1).strip()
            said.append(re.sub(r"<[^>]*>", "", row).strip())
        body = " ".join(s for s in said if s)
        if not speaker:
            speaker, body = _label(body)
        if body:
            lines.append(Line(body, speaker, start, end))
    return lines


# ------------------------------------------------------------------ running text
def _prose(rows: list[str]) -> list[Line]:
    """One entry per paragraph or labelled line. A line without a label continues the speaker before it."""
    lines: list[Line] = []
    speaker, pending, fresh = "", None, True
    for raw in rows:
        row = raw.strip()
        if not row:
            fresh = True
            continue
        header = _HEADER.match(row)
        if header:
            speaker, pending, fresh = header.group(1).strip(), _seconds(*header.groups()[1:]), True
            continue
        start = end = None
        stamp = _STAMP.match(row)
        if stamp:
            g = stamp.groups()
            start = _seconds(*g[:4])
            end = _seconds(*g[4:]) if g[5] is not None else None
            row = row[stamp.end():]
        name, body = _label(row)
        if name:
            speaker, fresh = name, True
        if not body:  # a time on a line of its own belongs to what follows
            pending = start if start is not None else pending
            continue
        if start is None and pending is not None:
            start = pending
        pending = None
        if fresh or start is not None or not lines:
            lines.append(Line(body, speaker, start, end))
        else:
            lines[-1].text += " " + body
        fresh = False
    return lines


def _docx(data: bytes) -> list[Line]:
    from docx import Document

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > 100 * 1024 * 1024:
                raise ImportError_("That document is too large.")
        doc = Document(io.BytesIO(data))
    except ImportError_:
        raise
    except Exception:
        raise ImportError_("That is not a Word document the app can read.")
    for table in doc.tables:  # a table with a text column: the layout this app and NVivo use
        head = [c.text.strip().lower() for c in table.rows[0].cells]
        text = next((i for i, h in enumerate(head) if h in ("content", "text", "transcript")), None)
        who = next((i for i, h in enumerate(head) if h in ("speaker", "name")), None)
        when = next((i for i, h in enumerate(head) if h in ("timespan", "time", "timestamp", "start")), None)
        if text is None:
            continue
        lines = []
        for row in table.rows[1:]:
            cells = [c.text.strip() for c in row.cells]
            if not cells[text]:
                continue
            stamp = _STAMP.match(cells[when]) if when is not None else None
            g = stamp.groups() if stamp else None
            lines.append(Line(" ".join(cells[text].split()), cells[who] if who is not None else "",
                              _seconds(*g[:4]) if g else None, _seconds(*g[4:]) if g and g[5] is not None else None))
        if lines:
            return lines
    rows: list[str] = []
    for p in doc.paragraphs:
        if p.style.name.startswith(("Heading", "Title")):
            continue
        rows += [*p.text.split("\n"), ""]
    return _prose(rows)


def read_transcript(data: bytes, ext: str) -> list[Line]:
    if len(data) > MAX_BYTES:
        raise ImportError_("That file is too large.")
    if ext not in TRANSCRIPT_EXTS:
        raise ImportError_("Choose a TXT, DOCX, VTT or SRT file.")
    if ext == ".docx":
        lines = _docx(data)
    elif ext in (".vtt", ".srt"):
        lines = _captions(decode(data))
    else:
        lines = _prose(decode(data).splitlines())
    if not lines:
        raise ImportError_("No text was found in that file.")
    if len(lines) > MAX_SEGMENTS:
        raise ImportError_("That file has too many lines.")
    return lines


def timed(lines: list[Line]) -> bool:
    return any(x.start is not None for x in lines)


def speakers_of(lines: list[Line]) -> list[str]:
    return list(dict.fromkeys(x.speaker for x in lines))


def to_transcript(lines: list[Line], filename: str, kind: str) -> Transcript:
    """The imported text as an Original transcript. Without times, everything sits at zero."""
    has_times = timed(lines)
    names = speakers_of(lines)
    ids = {name: f"SPEAKER_{n:02d}" for n, name in enumerate(names)}
    segments, clock = [], 0.0
    for i, x in enumerate(lines):
        start = x.start if x.start is not None else clock
        later = next((y.start for y in lines[i + 1:i + 20] if y.start is not None), None)
        end = x.end if x.end is not None else (later if later is not None and later >= start else start)
        clock = max(clock, end) if has_times else 0.0
        segments.append(Segment(i, start, max(start, end), ids[x.speaker], " ".join(x.text.split())))
    return Transcript({"filename": filename, "kind": kind, "timed": has_times}, None, "import", kind, {}, segments,
                      {ids[n]: {"name": n or None} for n in names})


# ------------------------------------------------------------------ survey answers
def read_table(data: bytes) -> tuple[list[str], list[list[str]]]:
    if len(data) > MAX_BYTES:
        raise ImportError_("That file is too large.")
    text = decode(data)
    first = text.split("\n", 1)[0]
    delimiter = max(",;\t", key=first.count)
    try:
        rows = [r for r in csv.reader(io.StringIO(text), delimiter=delimiter) if any(c.strip() for c in r)]
    except csv.Error:
        raise ImportError_("This CSV file could not be read.")
    if len(rows) < 2:
        raise ImportError_("The file needs a header row and at least one answer.")
    if len(rows) - 1 > MAX_ANSWERS:
        raise ImportError_(f"That is more than {MAX_ANSWERS} rows. Split the file.")
    header = [h.strip() or f"Column {i + 1}" for i, h in enumerate(rows[0])]
    return header, [[*(c.strip() for c in r), *[""] * len(header)][:len(header)] for r in rows[1:]]


def guess_roles(header: list[str], rows: list[list[str]]) -> list[str]:
    """A starting point the user corrects. Anything that looks like it identifies someone is left out."""
    roles: list[str] = []
    for i, name in enumerate(header):
        values = [r[i] for r in rows if r[i]]
        low = name.lower()
        words = set(re.findall(r"[a-z]+", low))
        length = sum(map(len, values)) / len(values) if values else 0
        if words & {"email", "mail", "name", "phone", "address", "ip"} or any("@" in v for v in values[:50]):
            roles.append("skip")
        elif "id" not in roles and words & {"id", "pid", "participant", "respondent"}:
            roles.append("id")
        elif "?" in name or length > 30:
            roles.append("question")
        elif values and len(set(values)) <= max(12, len(values) // 10) and length <= 30:
            roles.append("attribute")
        else:
            roles.append("skip")
    return roles


@dataclass
class Question:
    text: str
    answers: list[tuple[str, dict[str, str], str]] = field(default_factory=list)  # participant, attributes, answer


def questions(header: list[str], rows: list[list[str]], roles: list[str]) -> list[Question]:
    if len(roles) != len(header) or any(r not in ROLES for r in roles):
        raise ImportError_("Say what each column is.")
    asked = [i for i, r in enumerate(roles) if r == "question"]
    if not asked:
        raise ImportError_("Mark at least one column as a question.")
    who = next((i for i, r in enumerate(roles) if r == "id"), None)
    attributes = [i for i, r in enumerate(roles) if r == "attribute"]
    out = []
    for q in asked:
        item = Question(header[q])
        for n, row in enumerate(rows, 1):
            if row[q]:
                participant = (row[who] if who is not None else "") or f"R{n:02d}"
                item.answers.append((participant[:60], {header[a][:60]: row[a][:100] for a in attributes if row[a]},
                                     row[q]))
        if item.answers:
            out.append(item)
    if not out:
        raise ImportError_("Those columns have no answers.")
    return out


def survey_transcript(question: Question) -> tuple[Transcript, dict[str, dict[str, str]]]:
    """A question as a transcript with one "speaker" per answer, and each answer's attributes."""
    segments, speakers, attributes = [], {}, {}
    for i, (participant, attrs, answer) in enumerate(question.answers):
        spk = f"R{i:04d}"
        segments.append(Segment(i, 0.0, 0.0, spk, " ".join(answer.split())))
        speakers[spk] = {"name": participant}
        attributes[spk] = attrs
    t = Transcript({"filename": question.text, "kind": "survey", "timed": False}, None, "import", "survey", {},
                   segments, speakers)
    return t, attributes
