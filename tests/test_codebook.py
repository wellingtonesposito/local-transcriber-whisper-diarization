import csv
import io
import sqlite3
import uuid
import xml.etree.ElementTree as ET

import pytest

from transcriber.core import codebook_files as files
from transcriber.core.codebook import PALETTE, Codebook, CodebookError


@pytest.fixture
def book():
    b = Codebook()
    barriers = b.add("Barriers", by="ana")
    b.add("Time", barriers.id, "ana", definition="Not enough time.", include_when="It stopped something.")
    b.add("Cost", barriers.id, "ana")
    helps = b.add("Enablers", by="ana")
    b.add("Routine", helps.id, "ana")
    b.add_set("Money and time", [b.codes[1].id, b.codes[2].id], "ana")
    return b


def code(book, *path):
    found = book._find(tuple(path))
    assert found, path
    return found


def test_colors_come_from_the_parent_unless_overridden(book):
    barriers, time = code(book, "Barriers"), code(book, "Barriers", "Time")
    assert barriers.color in PALETTE and code(book, "Enablers").color != barriers.color
    assert time.color is None and book.shown_color(time) == barriers.color
    book.update(time.id, {"color": "#123abc"})
    assert book.shown_color(time) == "#123ABC"
    book.update(barriers.id, {"color": "#000000"})
    assert book.shown_color(code(book, "Barriers", "Cost")) == "#000000" and book.shown_color(time) == "#123ABC"
    with pytest.raises(CodebookError):
        book.update(time.id, {"color": "red"})


def test_names_are_unique_among_siblings_and_trees_never_loop(book):
    barriers, time = code(book, "Barriers"), code(book, "Barriers", "Time")
    with pytest.raises(CodebookError):
        book.add("time", barriers.id)
    book.add("Time")  # fine at another level
    for bad in ("", "  ", "a > b"):
        with pytest.raises(CodebookError):
            book.add(bad)
    with pytest.raises(CodebookError):
        book.move(barriers.id, time.id)
    with pytest.raises(CodebookError):
        book.move(barriers.id, barriers.id)


def test_moving_takes_the_new_groups_color_and_leaving_keeps_it(book):
    time, helps = code(book, "Barriers", "Time"), code(book, "Enablers")
    had = book.shown_color(time)
    book.move(time.id, None)
    assert time.color == had and book.path(time) == ("Time",)
    book.move(time.id, helps.id)
    assert time.color is None and book.shown_color(time) == helps.color


def test_delete_moves_subcodes_up(book):
    barriers = code(book, "Barriers")
    color = barriers.color
    time_id = code(book, "Barriers", "Time").id
    book.delete(barriers.id)
    time = book.get(time_id)
    assert time.parent_id is None and time.color == color
    assert time_id in book.sets[0].code_ids


def test_merge_moves_subcodes_sets_and_notes(book):
    barriers, helps = code(book, "Barriers"), code(book, "Enablers")
    with pytest.raises(CodebookError):
        book.merge(barriers.id, code(book, "Barriers", "Time").id)
    time, cost = code(book, "Barriers", "Time"), code(book, "Barriers", "Cost")
    book.merge(time.id, cost.id, "ana")
    assert book.sets[0].code_ids == [cost.id] and "Not enough time." in cost.memo
    book.merge(barriers.id, helps.id, "ana")
    assert book.path(cost) == ("Enablers", "Cost") and len([c for c in book.codes if c.parent_id is None]) == 1


@pytest.mark.parametrize("writer,reader", [(files.to_qdc, files.read_qdc), (files.to_csv, files.read_csv)])
def test_export_then_import_gives_the_same_codebook(book, writer, reader):
    book.add("Deeper", code(book, "Barriers", "Time").id, memo="Line one\nLine two", example="“quoted”, with; punctuation")
    book.update(code(book, "Enablers", "Routine").id, {"color": "#112233", "definition": "=2+2 is not a formula"})
    copy = Codebook()
    codes, sets = reader(writer(book))
    report = copy.merge_import(codes, sets, "bo")
    assert len(report["added"]) == len(book.codes)

    def shape(b):
        return [(b.path(c), b.shown_color(c), c.definition, c.include_when, c.example, c.memo) for c, _ in b.tree()]

    assert shape(copy) == shape(book)
    assert [(s.name, sorted(copy.path(copy.get(i)) for i in s.code_ids)) for s in copy.sets] == \
           [(s.name, sorted(book.path(book.get(i)) for i in s.code_ids)) for s in book.sets]
    again = copy.merge_import(codes, sets, "bo")  # importing twice changes nothing
    assert again["added"] == [] and again["updated"] == [] and again["sets"] == []


def test_import_fills_gaps_but_never_replaces_your_text(book):
    codes, sets = files.read_csv(b"code,definition,example\nbarriers > TIME,Theirs,An example\nNew > Child,Fresh,\n")
    report = book.merge_import(codes, sets)
    time = code(book, "Barriers", "Time")
    assert time.definition == "Not enough time." and time.example == "An example"
    assert report["updated"] == ["Barriers › Time"] and report["added"] == ["New", "New › Child"]


def test_qdc_follows_the_refi_layout(book):
    root = ET.fromstring(files.to_qdc(book))
    ns = "{urn:QDA-XML:codebook:1.0}"
    assert root.tag == ns + "CodeBook" and [c.tag for c in root] == [ns + "Codes", ns + "Sets"]
    for el in root.iter(ns + "Code"):
        uuid.UUID(el.get("guid"))
        assert el.get("name") and el.get("isCodable") == "true" and len(el.get("color")) == 7
        kinds = [child.tag for child in el]
        assert kinds == sorted(kinds, key=lambda t: t != ns + "Description")  # Description comes first
    for member in root.iter(ns + "MemberCode"):
        uuid.UUID(member.get("guid"))
    with pytest.raises(CodebookError):
        files.to_qdc(Codebook())


def test_csv_does_not_run_as_a_formula_in_a_spreadsheet(book):
    book.add("=HYPERLINK(1)", definition="@cmd")
    rows = list(csv.reader(io.StringIO(files.to_csv(book).decode("utf-8-sig"))))
    assert all(not cell.startswith(("=", "@", "+", "-")) for row in rows for cell in row)


@pytest.mark.parametrize("data", [
    b"not xml", b"<Other/>", b"<CodeBook xmlns='urn:QDA-XML:codebook:1.0'><Codes/></CodeBook>",
    b"<?xml version='1.0'?><!DOCTYPE CodeBook [<!ENTITY a 'aaaa'>]><CodeBook><Codes/></CodeBook>",
])
def test_unsafe_or_wrong_qdc_files_are_refused(data):
    with pytest.raises(CodebookError):
        files.read_qdc(data)


def test_docx_export_is_written(book):
    assert files.to_docx(book, "Study")[:2] == b"PK"


def names(book, *parent):
    return [c.name for c in book.children(code(book, *parent).id if parent else None)]


def test_codes_keep_the_order_you_give_them(book):
    assert names(book, "Barriers") == ["Time", "Cost"]  # new codes go to the end
    cost, time = code(book, "Barriers", "Cost"), code(book, "Barriers", "Time")
    book.place(cost.id, cost.parent_id, before=time.id)
    assert names(book, "Barriers") == ["Cost", "Time"]
    routine = code(book, "Enablers", "Routine")
    book.place(routine.id, time.parent_id, before=time.id)  # from another group, between the two
    assert names(book, "Barriers") == ["Cost", "Routine", "Time"] and routine.color is None
    book.place(routine.id, None, before=code(book, "Barriers").id)
    assert names(book) == ["Routine", "Barriers", "Enablers"]
    book.place(routine.id, None)  # no "before": last
    assert names(book) == ["Barriers", "Enablers", "Routine"]
    with pytest.raises(CodebookError):
        book.place(routine.id, None, before=cost.id)  # not at that level
    with pytest.raises(CodebookError):
        book.place(code(book, "Barriers").id, cost.id)

    for writer, reader in ((files.to_qdc, files.read_qdc), (files.to_csv, files.read_csv)):
        copy = Codebook()
        copy.merge_import(*reader(writer(book)))
        assert [copy.path(c) for c, _ in copy.tree()] == [book.path(c) for c, _ in book.tree()]


def test_deleting_leaves_the_subcodes_where_the_code_was(book):
    book.add("Last")
    book.delete(code(book, "Barriers").id)
    assert names(book) == ["Time", "Cost", "Enablers", "Last"]
