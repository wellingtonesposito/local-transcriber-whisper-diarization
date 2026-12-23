"""Asking questions of coded passages, the comparison tables, and exporting coded material."""
import csv
import io
import json
import zipfile
import xml.etree.ElementTree as ET

import pytest
from docx import Document

from transcriber.core import coded_export
from transcriber.core.analysis import Question, build_doc, card, crossing, search, spread
from transcriber.core.codebook import Codebook
from transcriber.core.model import Word
from transcriber.core.revision import Excerpt, Revision

from test_server import _TagBalance, client, transcribed, video  # noqa: F401  (fixtures)


def study():
    """Ana: "Zoë one two 😀 four" / Bo: "five six seven" / Ana: "eight nine"."""
    said = [("S0", "Zoë one two 😀 four"), ("S1", "five six seven"), ("S0", "eight nine")]
    excerpts, n = [], 0
    for i, (speaker, text) in enumerate(said):
        words = [Word(w, n + k, n + k + 1, None, n + k) for k, w in enumerate(text.split())]
        excerpts.append(Excerpt(i, words[0].start, words[-1].end, speaker, text, words))
        n += len(words)
    rev = Revision({"S0": "Ana", "S1": "Bo"}, excerpts, len(excerpts), next_word_id=n)
    book = Codebook()
    barriers = book.add("Barriers")
    time = book.add("Time", barriers.id)
    enablers = book.add("Enablers")

    def row(cid, code, words, by="ana", memo=""):
        return {"id": cid, "code_id": code.id, "words": words, "placed": 1, "memo": memo, "created_by": by,
                "created_at": 1_700_000_000, "start_time": float(words[0]), "end_time": float(words[-1] + 1),
                "quote": " ".join(w.w for x in excerpts for w in x.words if w.id in words)}

    rows = [row("c1", time, [0, 1], memo="=a memo"), row("c2", enablers, [1, 2, 3]), row("c3", barriers, [5], by="bo"),
            row("c4", enablers, [7]), row("c5", time, [8, 9])]
    doc = build_doc("m1", "P01.wav", rev, rows)
    return book, [doc], {"barriers": barriers.id, "time": time.id, "enablers": enablers.id}


def ids(groups):
    return [[p.id for p in group] for _, group in groups]


def test_any_all_and_none():
    book, docs, code = study()
    ask = lambda **k: ids(search(docs, book, Question(**k)))  # noqa: E731
    assert ask() == [["c1", "c2"], ["c3"], ["c4"], ["c5"]]  # passages sharing words are one result
    assert ask(any=[code["barriers"]]) == [["c1"], ["c3"], ["c5"]]  # a code includes its subcodes
    assert ask(any=[code["time"], code["enablers"]]) == [["c1", "c2"], ["c4"], ["c5"]]
    both = [code["barriers"], code["enablers"]]
    assert ask(all=both) == [["c1", "c2"]]
    assert ask(all=both, unit="turn") == [["c1", "c2"], ["c3", "c4"]]
    assert ask(any=[code["barriers"]], none=[code["enablers"]]) == [["c3"], ["c5"]]
    assert ask(any=[code["barriers"]], none=[code["enablers"]], unit="turn") == [["c5"]]
    assert ask(speaker="Bo") == [["c3"], ["c4"]]
    assert ask(coder="bo") == [["c3"]] and ask(all=both, coder="bo", unit="turn") == []
    assert ask(media="other") == []


def test_a_result_shows_the_words_around_the_passage():
    book, docs, code = study()
    q = Question(any=[code["time"]])
    (doc, group), _ = search(docs, book, q)
    shown = card(doc, book, q, group)
    assert [(p["t"], p["on"]) for p in shown["pieces"]] == [("Zoë one", True), ("two 😀 four", False)]
    assert shown["codes"] == [code["time"], code["enablers"]]  # other codes on the same words are listed too
    assert shown["speakers"] == ["Ana"] and not shown["before"] and shown["memos"][0]["memo"] == "=a memo"
    q = Question(any=[code["time"]], none=[code["enablers"]])
    ((doc, group),) = search(docs, book, q)
    assert card(doc, book, q, group)["codes"] == [code["time"]]


def test_tables():
    book, docs, code = study()
    by_file = spread(docs, book, Question(), "media")
    assert [c["name"] for c in by_file["columns"]] == ["P01.wav"]
    assert {r["id"]: r["cells"] for r in by_file["rows"]} == {code["barriers"]: [3], code["time"]: [2], code["enablers"]: [2]}
    by_speaker = spread(docs, book, Question(), "speaker")
    assert [c["name"] for c in by_speaker["columns"]] == ["Ana", "Bo"]
    assert {r["id"]: r["cells"] for r in by_speaker["rows"]}[code["barriers"]] == [2, 1]

    for unit in ("overlap", "turn"):
        m = crossing(docs, book, Question(unit=unit))
        order = [c["id"] for c in m["codes"]]
        for i, a in enumerate(order):
            for j, b in enumerate(order):
                if m["cells"][i][j] is not None and i != j:  # each number is what that question finds
                    assert m["cells"][i][j] == len(search(docs, book, Question(all=[a, b], unit=unit)))
        assert m["cells"][order.index(code["barriers"])][order.index(code["time"])] is None  # its own subcode
    turn = crossing(docs, book, Question(unit="turn"))
    order = [c["id"] for c in turn["codes"]]
    assert turn["cells"][order.index(code["barriers"])][order.index(code["enablers"])] == 2


def everything(book, docs):
    return [(d, p) for d, group in search(docs, book, Question()) for p in group]


def test_passage_and_transcript_files():
    book, docs, _ = study()
    records = coded_export.rows(book, everything(book, docs))
    assert records[0]["code"] == "Barriers > Time" and records[0]["quote"] == "Zoë one" and records[0]["speaker"] == "Ana"
    table = list(csv.DictReader(io.StringIO(coded_export.to_csv(records).decode("utf-8-sig"))))
    assert len(table) == 5 and table[0]["memo"] == "'=a memo" and table[0]["coded_by"] == "ana"  # no formulas
    whole = json.loads(coded_export.transcript_json(book, docs[0]))
    assert [t["speaker"] for t in whole["turns"]] == ["Ana", "Bo", "Ana"] and len(whole["codings"]) == 5
    assert whole["codings"][0]["words"] == [0, 1]
    assert len(json.loads(coded_export.passages_json("P", book, everything(book, docs)))["codes"]) == 3

    doc = Document(io.BytesIO(coded_export.transcript_docx(book, docs[0])))
    cells = [[c.text for c in row.cells] for row in doc.tables[0].rows]
    assert cells[0] == ["Time", "Speaker", "Text", "Codes"]
    assert cells[1][2] == "Zoë one1 two 😀2 four" and "Barriers › Time (ana)" in cells[1][3] and "=a memo" in cells[1][3]
    grouped = "\n".join(p.text for p in Document(io.BytesIO(coded_export.passages_docx("P", book, everything(book, docs)))).paragraphs)
    assert "Barriers › Time" in grouped and "“eight nine”" in grouped and "Memo: =a memo" in grouped


def test_project_file_points_at_the_right_words():
    book, docs, code = study()
    data = coded_export.to_qdpx("Study \x0b one", book, docs)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        ns = {"q": coded_export.PROJECT_NAMESPACE}
        root = ET.fromstring(z.read("project.qde"))
        source = root.find("q:Sources/q:TextSource", ns)
        text = z.read("sources/" + source.get("plainTextPath").removeprefix("internal://")).decode("utf-8")
    assert text.splitlines()[0] == "[00:00:00] Ana: Zoë one two 😀 four"
    quotes = [text[int(s.get("startPosition")):int(s.get("endPosition")) + 1]  # both ends included, in code points
              for s in source.findall("q:PlainTextSelection", ns)]
    assert quotes == ["Zoë one", "one two 😀", "five", "seven", "eight nine"]
    known = {c.get("guid") for c in root.iter(f"{{{ns['q']}}}Code")}
    assert {r.get("targetGUID") for r in root.iter(f"{{{ns['q']}}}CodeRef")} <= known and len(known) == 3
    notes = {n.get("guid") for n in root.findall("q:Notes/q:Note", ns)}
    assert {r.get("targetGUID") for r in root.iter(f"{{{ns['q']}}}NoteRef")} == notes and len(notes) == 1
    assert [u.get("name") for u in root.findall("q:Users/q:User", ns)] == ["ana", "bo"]
    with pytest.raises(coded_export.ExportError):
        coded_export.to_qdpx("P", Codebook(), docs)


def test_excerpts_screen_and_downloads(client, video):
    pid, mid = transcribed(client, video)
    url = f"/api/projects/{pid}/excerpts"
    assert client.get(url).json()["coded"] == 0
    code = client.post(f"/api/projects/{pid}/codes", json={"name": "Greeting"}).json()["result"]
    cid = client.post(f"/api/media/{mid}/codings",
                      json={"code_id": code, "start_id": 0, "start_word": 0, "end_id": 0, "end_word": 1}).json()["result"]
    found = client.get(url, params={"any": code}).json()
    assert found["total"] == 1 and found["passages"][0]["at"] == cid and found["passages"][0]["pieces"][0]["t"] == "Hello there."
    assert client.get(url, params={"view": "media"}).json()["table"]["rows"][0]["cells"] == [1]
    assert client.get(url, params={"view": "speaker"}).json()["table"]["rows"][0]["total"] == 1
    assert client.get(url, params={"view": "together"}).json()["matrix"]["cells"] == [[1]]
    assert client.get(url, params={"view": "nope"}).status_code == 400
    assert client.get(url, params={"unit": "nope"}).status_code == 400

    for page in (f"/projects/{pid}/excerpts", f"/media/{mid}", f"/projects/{pid}/codebook"):
        r = client.get(page)
        assert r.status_code == 200 and _TagBalance(r.text).errors == [], page
    assert "coded-export?format=docx" in client.get(f"/media/{mid}").text

    for fmt in ("csv", "json", "docx"):
        for address in (f"{url}/export?format={fmt}", f"/api/media/{mid}/coded-export?format={fmt}"):
            r = client.get(address)
            assert r.status_code == 200 and "attachment" in r.headers["content-disposition"], address
    assert b"Greeting" in client.get(f"{url}/export?format=csv&any={code}").content
    assert b"Greeting" not in client.get(f"{url}/export?format=csv&none={code}").content
    assert client.get(f"/api/media/{mid}/coded-export?format=exe").status_code == 400
    assert client.get(f"/api/projects/{pid}/export.qdpx").content[:2] == b"PK"
