"""Coded material as files: passages and coded transcripts (CSV, DOCX, JSON) and whole projects (REFI-QDA .qdpx)."""
from __future__ import annotations

import csv
import io
import json
import re
import time
import uuid
import zipfile
import xml.etree.ElementTree as ET

from .analysis import Doc, Passage, attributes_of
from .codebook import Codebook
from .codebook_files import describe, safe_cell
from .render import fmt_ts

PROJECT_NAMESPACE = "urn:QDA-XML:project:1.0"
_GUIDS = uuid.UUID("6f0f5a3e-2b0e-4d63-9a57-6c0f4a1d9b21")  # for turning the app's short ids into GUIDs
_NOT_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
COLUMNS = ("transcript", "code", "speaker", "start", "end", "quote", "memo", "coded_by", "coded_on")


class ExportError(ValueError):
    pass


def _clean(text: str) -> str:
    """Drop the control characters that Word and XML files cannot hold."""
    return _NOT_XML.sub("", text)


def _path(book: Codebook, code_id: str, separator: str = " > ") -> str:
    return separator.join(book.path(book.get(code_id)))


def _time(doc: Doc, seconds: float, digits: int = 1) -> str:
    return fmt_ts(seconds, digits) if doc.timed else ""


def _attributes(doc: Doc, p: Passage) -> dict[str, str]:
    return {k: v for a in attributes_of(doc, p) for k, v in a.items()}


def rows(book: Codebook, chosen: list[tuple[Doc, Passage]]) -> list[dict]:
    """One record per coded passage, in the words a person would use."""
    return [{"transcript": doc.name, "code": _path(book, p.code_id), "speaker": ", ".join(p.speakers),
             "start": _time(doc, p.start), "end": _time(doc, p.end), "quote": p.quote, "memo": p.memo, "coded_by": p.by,
             "coded_on": time.strftime("%Y-%m-%d", time.localtime(p.at)) if p.at else "",
             "attributes": _attributes(doc, p)} for doc, p in chosen]


def to_csv(records: list[dict]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    extra = sorted({k for r in records for k in r.get("attributes", {})})  # one column per survey attribute
    w.writerow([safe_cell(k) for k in (*COLUMNS, *extra)])
    for r in records:
        w.writerow([safe_cell(str(r[k])) for k in COLUMNS] + [safe_cell(r.get("attributes", {}).get(k, "")) for k in extra])
    return buf.getvalue().encode("utf-8-sig")  # BOM so Excel detects UTF-8


def _codes(book: Codebook, used: set[str]) -> list[dict]:
    wanted = set(used)
    for code_id in used:
        wanted |= {c.id for c in book.ancestors(book.get(code_id))}
    return [{"code": _path(book, c.id), "color": book.shown_color(c), "definition": c.definition}
            for c, _ in book.tree() if c.id in wanted]


def passages_json(project: str, book: Codebook, chosen: list[tuple[Doc, Passage]]) -> bytes:
    out = {"project": project, "codes": _codes(book, {p.code_id for _, p in chosen}),
           "passages": rows(book, chosen)}
    return json.dumps(out, ensure_ascii=False, indent=2).encode("utf-8")


def transcript_json(book: Codebook, doc: Doc) -> bytes:
    """The transcript turn by turn, and every coding with where it sits (word positions, counted from 0)."""
    turns = [{"speaker": t.speaker, "start": t.start if doc.timed else None, "end": t.end if doc.timed else None,
              "first_word": t.first, "text": " ".join(doc.words[t.first:t.last + 1]),
              **({"attributes": t.attrs} if t.attrs else {})} for t in doc.turns]
    codings = [{"code": _path(book, p.code_id), "words": p.words, "start": p.start if doc.timed else None,
                "end": p.end if doc.timed else None, "quote": p.quote, "memo": p.memo, "coded_by": p.by}
               for p in doc.passages]
    out = {"transcript": doc.name, "codes": _codes(book, {p.code_id for p in doc.passages}), "turns": turns,
           "codings": codings}
    return json.dumps(out, ensure_ascii=False, indent=2).encode("utf-8")


# ------------------------------------------------------------------ DOCX
def _underline(run, color: str) -> None:
    from docx.oxml.ns import qn

    run.underline = True
    run._r.get_or_add_rPr().find(qn("w:u")).set(qn("w:color"), color[1:])


def _swatch(paragraph, book: Codebook, code_id: str) -> None:
    from docx.shared import RGBColor

    paragraph.add_run("■ ").font.color.rgb = RGBColor.from_string(book.shown_color(book.get(code_id))[1:])


def _document(title: str, landscape: bool):
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.shared import Pt

    doc = Document()
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(10.5)
    if landscape:
        page = doc.sections[0]
        page.orientation = WD_ORIENT.LANDSCAPE
        page.page_width, page.page_height = page.page_height, page.page_width
    doc.add_heading(_clean(title), level=1)
    return doc


def _bytes(doc) -> bytes:
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def transcript_docx(book: Codebook, doc: Doc) -> bytes:
    """Time · Speaker · Text · Codes. Coded words are underlined and numbered to match the codes beside them."""
    from docx.shared import Inches

    out = _document(doc.name, landscape=True)
    table = out.add_table(rows=1, cols=4)
    table.style = "Table Grid"
    widths = (Inches(0.8), Inches(1.0), Inches(4.7), Inches(2.5))
    for cell, label in zip(table.rows[0].cells, ("Time", "Speaker", "Text", "Codes")):
        cell.text = label
        cell.paragraphs[0].runs[0].bold = True
    number = {p.id: i for i, p in enumerate(doc.passages, 1)}
    for turn in doc.turns:
        here = [p for p in doc.passages if any(turn.first <= i <= turn.last for i in p.words)]
        cells = table.add_row().cells
        cells[0].text = _time(doc, turn.start)
        cells[1].text = _clean(turn.speaker + "".join(f"\n{k}: {v}" for k, v in turn.attrs.items()))
        text = cells[2].paragraphs[0]
        for i in range(turn.first, turn.last + 1):
            on = [p for p in here if i in p.words]
            run = text.add_run(_clean(doc.words[i]))
            if on:
                _underline(run, book.shown_color(book.get(on[0].code_id)))
            for p in on:
                if i == max(w for w in p.words if w <= turn.last):  # its last word in this turn
                    text.add_run(str(number[p.id])).font.superscript = True
            if i < turn.last:
                text.add_run(" ")
        first = True
        for p in here:
            para = cells[3].paragraphs[0] if first else cells[3].add_paragraph()
            first = False
            para.add_run(f"{number[p.id]} ").bold = True
            _swatch(para, book, p.code_id)
            para.add_run(_clean(_path(book, p.code_id, " › ")) + (f" ({_clean(p.by)})" if p.by else ""))
            if p.memo:
                para.add_run("\n" + _clean(p.memo)).italic = True
    for row in table.rows:
        for cell, width in zip(row.cells, widths):
            cell.width = width
    return _bytes(out)


def passages_docx(title: str, book: Codebook, chosen: list[tuple[Doc, Passage]]) -> bytes:
    """The passages under each code, with where each came from."""
    out = _document(title, landscape=False)
    for code, depth in book.tree():
        mine = [(d, p) for d, p in chosen if p.code_id == code.id]
        if not mine:
            continue
        heading = out.add_heading(level=2)
        _swatch(heading, book, code.id)
        heading.add_run(_clean(_path(book, code.id, " › ")))
        for doc, p in mine:
            out.add_paragraph(_clean(f"“{p.quote}”"))
            where = [", ".join(p.speakers), *(f"{k}: {v}" for k, v in _attributes(doc, p).items()), doc.name,
                     _time(doc, p.start), f"coded by {p.by}" if p.by else ""]
            source = " · ".join(w for w in where if w)
            out.add_paragraph().add_run(_clean(source)).italic = True
            if p.memo:
                memo = out.add_paragraph()
                memo.add_run("Memo: ").bold = True
                memo.add_run(_clean(p.memo))
    return _bytes(out)


# ------------------------------------------------------------------ REFI-QDA project
def _guid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return str(uuid.uuid5(_GUIDS, value))


def _when(seconds: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds or 0))


def _plain_text(doc: Doc) -> tuple[str, list[tuple[int, int]]]:
    """The transcript as one text, and where each word begins and ends in it (end is the last character)."""
    parts: list[str] = []
    places: list[tuple[int, int]] = []
    length = 0

    def add(piece: str) -> None:
        nonlocal length
        parts.append(piece)
        length += len(piece)  # Python counts Unicode code points, as REFI-QDA does

    for n, turn in enumerate(doc.turns):
        stamp = f"[{fmt_ts(turn.start, 0)}] " if doc.timed else ""
        add(("\n" if n else "") + f"{stamp}{_clean(turn.speaker)}: ")
        for i in range(turn.first, turn.last + 1):
            if i > turn.first:
                add(" ")
            word = _clean(doc.words[i])
            places.append((length, length + max(len(word), 1) - 1))
            add(word)
    return "".join(parts), places


def _runs(positions: list[int]) -> list[tuple[int, int]]:
    """Consecutive word positions as (first, last) pairs: an edited passage can be in pieces."""
    runs: list[list[int]] = []
    for i in positions:
        if runs and i == runs[-1][1] + 1:
            runs[-1][1] = i
        else:
            runs.append([i, i])
    return [(a, b) for a, b in runs]


def to_qdpx(name: str, book: Codebook, docs: list[Doc]) -> bytes:
    """A project other qualitative tools can open: codebook, sets, transcripts as plain text, codings and memos."""
    if not book.codes:
        raise ExportError("There are no codes to export yet.")
    if not docs:
        raise ExportError("There are no transcripts to export yet.")
    root = ET.Element("Project", {"xmlns": PROJECT_NAMESPACE, "name": _clean(name), "origin": "Transcriber",
                                  "creationDateTime": _when(time.time())})
    coders = sorted({p.by for d in docs for p in d.passages if p.by})
    if coders:
        users = ET.SubElement(root, "Users")
        for coder in coders:
            ET.SubElement(users, "User", guid=_guid("user:" + coder), name=_clean(coder))

    codes = ET.SubElement(ET.SubElement(root, "CodeBook"), "Codes")

    def write(parent_el: ET.Element, parent_id: str | None) -> None:
        for c in book.children(parent_id):
            el = ET.SubElement(parent_el, "Code", guid=_guid(c.id), name=_clean(c.name), isCodable="true",
                               color=book.shown_color(c))
            description = describe(c)
            if description:
                ET.SubElement(el, "Description").text = _clean(description)
            write(el, c.id)

    write(codes, None)

    sources = ET.SubElement(root, "Sources")
    notes: list[tuple[str, str]] = []
    texts: dict[str, bytes] = {}
    known = {c.id for c in book.codes}
    for doc in docs:
        text, places = _plain_text(doc)
        guid = _guid("source:" + doc.id)
        texts[f"sources/{guid}.txt"] = text.encode("utf-8")
        source = ET.SubElement(sources, "TextSource", guid=guid, name=_clean(doc.name),
                               plainTextPath=f"internal://{guid}.txt")
        selections: dict[tuple[int, int], list[Passage]] = {}
        for p in doc.passages:
            if p.code_id in known:
                for first, last in _runs(p.words):
                    selections.setdefault((places[first][0], places[last][1]), []).append(p)
        for (start, end), passages in sorted(selections.items()):
            selection = ET.SubElement(source, "PlainTextSelection", guid=_guid(f"selection:{doc.id}:{start}:{end}"),
                                      name=_clean(text[start:end + 1][:60]), startPosition=str(start),
                                      endPosition=str(end))
            for p in passages:
                coding = ET.SubElement(selection, "Coding", guid=_guid(f"coding:{p.id}:{start}"),
                                       creationDateTime=_when(p.at))
                if p.by:
                    coding.set("creatingUser", _guid("user:" + p.by))
                ET.SubElement(coding, "CodeRef", targetGUID=_guid(p.code_id))
                if p.memo:
                    note = _guid("memo:" + p.id)
                    ET.SubElement(coding, "NoteRef", targetGUID=note)
                    if (note, p.memo) not in notes:
                        notes.append((note, p.memo))
    if notes:
        el = ET.SubElement(root, "Notes")
        for guid, memo in notes:
            ET.SubElement(ET.SubElement(el, "Note", guid=guid, name="Memo"), "PlainTextContent").text = _clean(memo)
    if book.sets:
        sets = ET.SubElement(root, "Sets")
        for s in book.sets:
            el = ET.SubElement(sets, "Set", guid=_guid(s.id), name=_clean(s.name))
            for code_id in s.code_ids:
                if code_id in known:
                    ET.SubElement(el, "MemberCode", targetGUID=_guid(code_id))
    ET.indent(root)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("project.qde", ET.tostring(root, encoding="utf-8", xml_declaration=True))
        for path, data in texts.items():
            z.writestr(path, data)
    return out.getvalue()
