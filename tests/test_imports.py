"""Transcripts made elsewhere and survey answers: reading them, coding them, and what comes out again."""
import csv
import io
import json

import pytest
from docx import Document

from transcriber import config
from transcriber.core import imports

from test_server import _TagBalance, client, new_project  # noqa: F401  (fixtures)


def read(text, ext):
    return [(x.speaker, x.start, x.text) for x in imports.read_transcript(text.encode("utf-8"), ext)]


def test_captions():
    vtt = """WEBVTT

1
00:00:01.000 --> 00:00:03.500
<v Ana Silva>I started <i>in March</i>.</v>

00:04.000 --> 00:06.000 align:start
Bo: And how was it?
"""
    assert read(vtt, ".vtt") == [("Ana Silva", 1.0, "I started in March."), ("Bo", 4.0, "And how was it?")]
    srt = "1\r\n00:00:01,500 --> 00:00:02,000\r\nHello there.\r\n\r\n2\r\n00:00:03,000 --> 00:00:04,000\r\nBye: really\r\n"
    assert read(srt, ".srt") == [("", 1.5, "Hello there."), ("Bye", 3.0, "really")]


def test_running_text():
    txt = """Interviewer: How was it?
P01: Hard at first.
It got better.

Note: this stays part of the answer.

[00:01:05] Interviewer: And now?
00:01:09 - P01: Fine.
Ana Silva  1:20
Much better.
"""
    assert read(txt, ".txt") == [
        ("Interviewer", None, "How was it?"), ("P01", None, "Hard at first. It got better."),
        ("P01", None, "Note: this stays part of the answer."), ("Interviewer", 65.0, "And now?"), ("P01", 69.0, "Fine."),
        ("Ana Silva", 80.0, "Much better.")]
    lines = imports.read_transcript("Just some notes.\n\nMore notes.".encode("cp1252"), ".txt")
    assert [x.text for x in lines] == ["Just some notes.", "More notes."] and not imports.timed(lines)
    t = imports.to_transcript(lines, "n.txt", "txt")
    assert t.media["timed"] is False and {s.start for s in t.segments} == {0.0}


def docx_bytes(build):
    doc = Document()
    build(doc)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_word_documents():
    def paragraphs(doc):
        doc.add_heading("Interview 1", level=1)
        doc.add_paragraph("Ana: Hello.")
        doc.add_paragraph("Bo: Hi.")

    def table(doc):
        t = doc.add_table(rows=2, cols=3)
        for cell, value in zip(t.rows[0].cells, ("Timespan", "Speaker", "Content")):
            cell.text = value
        for cell, value in zip(t.rows[1].cells, ("00:00:02.0-00:00:04.0", "Ana", "Hello.")):
            cell.text = value

    got = imports.read_transcript(docx_bytes(paragraphs), ".docx")
    assert [(x.speaker, x.text) for x in got] == [("Ana", "Hello."), ("Bo", "Hi.")]
    (line,) = imports.read_transcript(docx_bytes(table), ".docx")
    assert (line.speaker, line.start, line.end, line.text) == ("Ana", 2.0, 4.0, "Hello.")
    for data, ext in ((b"not a zip", ".docx"), (b"", ".txt"), (b"\x00\x01", ".txt"), (b"a", ".pdf")):
        with pytest.raises(imports.ImportError_):
            imports.read_transcript(data, ext)


SURVEY = """participant id,role,hardest,email,What helped?
P1,staff,Paying for faster internet out of my own pocket.,a@x.org,Routines
P2,lead,"Honestly, not seeing anyone all day.",b@x.org,
P2,lead,Meetings that left no time for the actual work.,c@x.org,A desk
"""


def test_survey_columns_are_guessed_and_identifying_ones_left_out():
    header, rows = imports.read_table(SURVEY.encode("utf-8-sig"))
    roles = imports.guess_roles(header, rows)
    assert roles == ["id", "attribute", "question", "skip", "question"]
    asked = imports.questions(header, rows, roles)
    assert [(q.text, len(q.answers)) for q in asked] == [("hardest", 3), ("What helped?", 2)]
    assert asked[0].answers[0][:2] == ("P1", {"role": "staff"}) and "@" not in repr(asked)
    with pytest.raises(imports.ImportError_):
        imports.questions(header, rows, ["skip"] * 5)


def load(client, pid, kind, name, data, **params):
    return client.post(f"/api/projects/{pid}/import/{kind}", params={"filename": name, **params}, content=data)


def test_importing_and_coding_a_transcript(client):
    pid = new_project(client)
    text = "Ana: I started in March.\nBo: And then?"
    preview = load(client, pid, "transcript", "P01.txt", text.encode()).json()
    assert preview["speakers"] == ["Ana", "Bo"] and not preview["timed"] and client.app.state.db.list_media(pid) == []
    mid = load(client, pid, "transcript", "P01.txt", text.encode(), apply="true").json()["id"]
    doc = client.get(f"/api/media/{mid}/transcript").json()
    assert doc["silent"] and not doc["timed"] and [r["text"] for r in doc["rows"]] == ["I started in March.", "And then?"]

    page = client.get(f"/media/{mid}").text
    assert 'class="silent untimed"' in page and "Attach recording" not in page and f"/media/{mid}/file" not in page
    assert _TagBalance(page).errors == []
    assert "P01.txt" not in client.get(f"/projects/{pid}/files").text  # not on the Recordings screen
    listing = client.get(f"/projects/{pid}/transcripts").text
    assert "Imported TXT" in listing and "Delete transcript" not in listing and _TagBalance(listing).errors == []
    assert client.post(f"/api/projects/{pid}/transcribe", json={}).json() == {"queued": []}
    assert client.delete(f"/api/media/{mid}/transcript").status_code == 409

    code = client.post(f"/api/projects/{pid}/codes", json={"name": "Start"}).json()["result"]
    client.post(f"/api/media/{mid}/codings", json={"code_id": code, "start_id": 0, "start_word": 1, "end_id": 0, "end_word": 3})
    (card,) = client.get(f"/api/projects/{pid}/excerpts").json()["passages"]
    assert card["start"] is None and card["speakers"] == ["Ana"]
    (row,) = list(csv.DictReader(io.StringIO(client.get(f"/api/media/{mid}/coded-export?format=csv").content.decode("utf-8-sig"))))
    assert row["quote"] == "started in March." and row["start"] == "" and row["end"] == ""
    assert b"00:00" not in client.get(f"/media/{mid}/export/txt").content
    assert client.get(f"/media/{mid}/export/docx_table").status_code == 200

    assert load(client, pid, "transcript", "x.pdf", b"a").status_code == 400
    assert load(client, "nope", "transcript", "x.txt", b"a").status_code == 404


def test_importing_and_coding_a_survey(client):
    pid = new_project(client)
    preview = load(client, pid, "survey", "s.csv", SURVEY.encode()).json()
    assert preview["rows"] == 3 and [c["role"] for c in preview["columns"]] == ["id", "attribute", "question", "skip", "question"]
    got = load(client, pid, "survey", "s.csv", SURVEY.encode(), roles=json.dumps([c["role"] for c in preview["columns"]])).json()
    assert got["answers"] == 5 and len(got["ids"]) == 2
    mid, helped = got["ids"]
    answers = client.get(f"/api/media/{mid}/survey").json()["rows"]
    assert [(r["who"], r["attrs"]["role"]) for r in answers] == [("P1", "staff"), ("P2", "lead"), ("P2", "lead")]

    page = client.get(f"/media/{mid}").text
    assert "Find or create a code" in page and _TagBalance(page).errors == []
    listing = client.get(f"/projects/{pid}/transcripts/list").text  # the list itself, without the search results
    assert "Survey question · 3 answers" in listing and 'title="Open in Revise"' not in listing
    assert 'To review <span class="num">0</span>' in listing and 'To code <span class="num">2</span>' in listing
    stored = "".join(p.read_text(errors="ignore") for p in config.data_dir().rglob("*.json"))
    assert "@x.org" not in stored  # nothing from the skipped column is kept

    code = client.post(f"/api/projects/{pid}/codes", json={"name": "Cost"}).json()["result"]
    for row in (answers[0], answers[1]):
        client.post(f"/api/media/{mid}/codings", json={"code_id": code, "start_id": row["id"], "start_word": 0,
                                                      "end_id": row["id"], "end_word": len(row["words"]) - 1})
    url = f"/api/projects/{pid}/excerpts"
    found = client.get(url).json()
    assert found["attributes"] == {"role": ["lead", "staff"]} and found["total"] == 2
    lead = client.get(url, params={"a.role": "lead"}).json()
    assert lead["total"] == 1 and lead["passages"][0]["attrs"] == {"role": "lead"}
    table = client.get(url, params={"view": "attribute", "by": "role"}).json()["table"]
    assert [c["name"] for c in table["columns"]] == ["lead", "staff"] and table["rows"][0]["cells"] == [1, 1]
    out = client.get(f"{url}/export?format=csv&a.role=staff").content.decode("utf-8-sig")
    (row,) = list(csv.DictReader(io.StringIO(out)))
    assert row["role"] == "staff" and row["speaker"] == "P1" and row["transcript"] == "hardest"

    assert client.patch(f"/api/media/{helped}", json={"name": "What helped, e.g. tools?"}).json()["filename"] == "What helped, e.g. tools?"
    r = client.get(f"/api/media/{helped}/coded-export?format=csv")
    assert "What%20helped%2C%20e.g.%20tools%3F%20coded.csv" in r.headers["content-disposition"]
    assert client.get(f"/api/projects/{pid}/export.qdpx").status_code == 200
    assert client.delete(f"/api/media/{helped}").status_code == 200


def test_imports_are_not_counted_as_recordings(client):
    pid = new_project(client)
    load(client, pid, "transcript", "n.txt", b"Ana: Hello.", apply="true")
    home = client.get("/").text
    assert "No recordings yet" in home and "1 of 0" not in home
    (p,) = client.app.state.db.list_projects()
    assert (p["n_files"], p["n_done"], p["n_transcripts"]) == (0, 0, 1)
