"""Reading and writing codebooks: REFI-QDA (.qdc), CSV and a printable DOCX.

`.qdc` is the codebook exchange format of the REFI-QDA standard, which other qualitative analysis tools read.
"""
from __future__ import annotations

import csv
import io
import re
import uuid
import xml.etree.ElementTree as ET

from .codebook import PATH_SEP, TEXT_FIELDS, Code, Codebook, CodebookError, ImportCode, ImportSet, clean_color

NAMESPACE = "urn:QDA-XML:codebook:1.0"
# A .qdc has only one text field per code, so the others travel inside it under these headings.
HEADINGS = {"include_when": "Include when:", "exclude_when": "Exclude when:", "example": "Example:", "memo": "Memo:"}
CSV_COLUMNS = ["code", "color", *TEXT_FIELDS, "sets"]
_ALIASES = {"name": "code", "path": "code", "description": "definition", "include": "include_when",
            "exclude": "exclude_when", "set": "sets", "colour": "color"}
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


# ------------------------------------------------------------------ REFI-QDA (.qdc)
def _describe(code: Code) -> str:
    parts = [code.definition] if code.definition else []
    parts += [f"{heading}\n{getattr(code, key)}" for key, heading in HEADINGS.items() if getattr(code, key)]
    return "\n\n".join(parts)


def _read_description(text: str) -> dict[str, str]:
    fields: dict[str, list[str]] = {key: [] for key in TEXT_FIELDS}
    current = "definition"
    by_heading = {heading.casefold(): key for key, heading in HEADINGS.items()}
    for line in text.replace("\r\n", "\n").split("\n"):
        key = by_heading.get(line.strip().casefold())
        if key:
            current = key
        else:
            fields[current].append(line)
    return {key: "\n".join(lines).strip() for key, lines in fields.items()}


def to_qdc(book: Codebook) -> bytes:
    if not book.codes:
        raise CodebookError("There are no codes to export yet.")
    root = ET.Element("CodeBook", {"xmlns": NAMESPACE, "origin": "Transcriber"})
    codes = ET.SubElement(root, "Codes")

    def write(parent_el: ET.Element, parent_id: str | None) -> None:
        for c in book.children(parent_id):
            el = ET.SubElement(parent_el, "Code", guid=c.id, name=c.name, isCodable="true", color=book.shown_color(c))
            description = _describe(c)
            if description:
                ET.SubElement(el, "Description").text = description  # must come before the subcodes
            write(el, c.id)

    write(codes, None)
    if book.sets:
        sets = ET.SubElement(root, "Sets")
        for s in book.sets:
            el = ET.SubElement(sets, "Set", guid=s.id, name=s.name)
            for code_id in s.code_ids:
                ET.SubElement(el, "MemberCode", guid=code_id)
    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _local(el: ET.Element) -> str:
    return el.tag.rsplit("}", 1)[-1]


def _guid(value: str | None) -> str | None:
    try:
        return str(uuid.UUID(str(value).strip("{}")))
    except ValueError:
        return None


def read_qdc(data: bytes) -> tuple[list[ImportCode], list[ImportSet]]:
    # A document type declaration is never needed in a codebook and is how XML bombs are written.
    if re.search(rb"<!(DOCTYPE|ENTITY)", data, re.IGNORECASE) or b"\x00" in data[:200]:
        raise CodebookError("This file is not a codebook the app can read.")
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise CodebookError("This file is not a valid .qdc codebook.")
    if _local(root) != "CodeBook":
        raise CodebookError("This file is not a .qdc codebook.")
    codes: list[ImportCode] = []
    paths: dict[str, tuple[str, ...]] = {}

    def read(el: ET.Element, above: tuple[str, ...]) -> None:
        for child in (c for c in el if _local(c) == "Code"):
            name = " ".join((child.get("name") or "").split()).replace(PATH_SEP, "-") or "Unnamed code"
            path = above + (name,)
            text = next((d.text or "" for d in child if _local(d) == "Description"), "")
            try:
                color = clean_color(child.get("color"))
            except CodebookError:
                color = None  # e.g. the short #abc form; the app picks one
            codes.append(ImportCode(path, _guid(child.get("guid")), color, _read_description(text)))
            if child.get("guid"):
                paths[child.get("guid")] = path
            read(child, path)

    for el in root:
        if _local(el) == "Codes":
            read(el, ())
    if not codes:
        raise CodebookError("No codes were found in this file.")
    sets = [ImportSet(s.get("name") or "Unnamed set", _guid(s.get("guid")),
                      [paths[m.get("guid")] for m in s if _local(m) == "MemberCode" and m.get("guid") in paths])
            for el in root if _local(el) == "Sets" for s in el if _local(s) == "Set"]
    return codes, sets


# ------------------------------------------------------------------ CSV
def _safe_cell(value: str) -> str:
    """Spreadsheets run cells that start like a formula; a quote mark stops that."""
    return "'" + value if value.startswith(_FORMULA_START) else value


def _read_cell(value: str) -> str:
    value = value.strip()
    return value[1:] if value.startswith("'") and value[1:].startswith(_FORMULA_START) else value


def to_csv(book: Codebook) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(CSV_COLUMNS)
    for c, _ in book.tree():
        sets = "; ".join(s.name for s in book.sets if c.id in s.code_ids)
        row = [f" {PATH_SEP} ".join(book.path(c)), book.shown_color(c), *(getattr(c, k) for k in TEXT_FIELDS), sets]
        w.writerow([_safe_cell(v) for v in row])
    return buf.getvalue().encode("utf-8-sig")  # BOM so Excel detects UTF-8


def read_csv(data: bytes) -> tuple[list[ImportCode], list[ImportSet]]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise CodebookError("Save the file as CSV with UTF-8 encoding and try again.")
    first = text.split("\n", 1)[0]
    delimiter = max(",;\t", key=first.count)  # Excel uses ; or tabs in some languages
    try:
        rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    except csv.Error:
        raise CodebookError("This CSV file could not be read.")
    if not rows:
        raise CodebookError("The file is empty.")
    header = [_ALIASES.get(h.strip().casefold().replace(" ", "_"), h.strip().casefold().replace(" ", "_")) for h in rows[0]]
    if "code" not in header:
        raise CodebookError("The first row must name the columns, including one called “code”.")
    codes: list[ImportCode] = []
    sets: dict[str, ImportSet] = {}
    for row in rows[1:]:
        cells = {name: _read_cell(value) for name, value in zip(header, row)}
        parts = [p for column in ("parent", "code") for p in cells.get(column, "").split(PATH_SEP)]
        path = tuple(" ".join(p.split()) for p in parts if p.strip())
        if not path or not cells.get("code"):
            continue
        try:
            color = clean_color(cells.get("color"))
        except CodebookError:
            color = None
        codes.append(ImportCode(path, None, color, {k: cells[k] for k in TEXT_FIELDS if cells.get(k)}))
        for name in filter(None, (s.strip() for s in cells.get("sets", "").split(";"))):
            sets.setdefault(name.casefold(), ImportSet(name)).members.append(path)
    if not codes:
        raise CodebookError("No codes were found in this file.")
    return codes, list(sets.values())


# ------------------------------------------------------------------ DOCX
def to_docx(book: Codebook, project_name: str) -> bytes:
    from docx import Document
    from docx.shared import RGBColor

    doc = Document()
    doc.add_heading(f"Codebook: {project_name}", level=0)
    labels = {"definition": "Definition", "include_when": "Include when", "exclude_when": "Exclude when",
              "example": "Example", "memo": "Memo"}
    for code, depth in book.tree():
        heading = doc.add_heading(level=min(depth + 1, 4))
        swatch = heading.add_run("■ ")
        swatch.font.color.rgb = RGBColor.from_string(book.shown_color(code)[1:])
        heading.add_run(code.name)
        for key, label in labels.items():
            if getattr(code, key):
                p = doc.add_paragraph()
                p.add_run(f"{label}: ").bold = True
                p.add_run(getattr(code, key))
    if book.sets:
        doc.add_heading("Sets", level=1)
        for s in book.sets:
            names = [" › ".join(book.path(book.get(c))) for c in s.code_ids]
            p = doc.add_paragraph()
            p.add_run(f"{s.name}: ").bold = True
            p.add_run(", ".join(names) or "no codes")
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()
