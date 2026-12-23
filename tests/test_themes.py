"""Themes, notes, the journal and the history of changes."""
import io

from docx import Document

from test_server import _TagBalance, client, transcribed, video  # noqa: F401  (fixtures)


def setup(client, video):
    pid, mid = transcribed(client, video)
    post = lambda url, **body: client.post(url, json=body).json()  # noqa: E731
    barriers = post(f"/api/projects/{pid}/codes", name="Barriers")["result"]
    time = post(f"/api/projects/{pid}/codes", name="Time", parent_id=barriers)["result"]
    cid = post(f"/api/media/{mid}/codings", code_id=time, start_id=0, start_word=0, end_id=0, end_word=1)["result"]
    return pid, mid, {"barriers": barriers, "time": time}, cid


def docx_text(data):
    return "\n".join(p.text for p in Document(io.BytesIO(data)).paragraphs)


def test_theme_board(client, video):
    pid, mid, code, _ = setup(client, video)
    url = f"/api/projects/{pid}/themes"
    tid = client.post(url, json={"name": "  Home swallows   the day "}).json()["result"]
    board = client.patch(f"{url}/{tid}", json={"add": code["barriers"], "concept": "Nothing marks where work stops.",
                                               "status": "reviewed"}).json()
    (theme,) = board["themes"]
    assert theme["name"] == "Home swallows the day" and theme["status"] == "reviewed"
    assert theme["passages"] == 1 and theme["transcripts"] == 1  # a code brings its subcodes
    assert [c["uses"] for c in board["codes"]] == [1, 1]
    assert client.patch(f"{url}/{tid}", json={"status": "done"}).status_code == 400
    assert client.patch(f"{url}/{tid}", json={"add": "nope"}).status_code == 400

    client.post(f"/api/projects/{pid}/notes", json={"kind": "theme", "target": tid, "text": "Or is it isolation?"})
    assert client.get(url).json()["themes"][0]["notes"][0]["text"] == "Or is it isolation?"
    report = docx_text(client.get(f"/projects/{pid}/themes.docx").content)
    for part in ("Home swallows the day", "Nothing marks where work stops.", "Or is it isolation?", "Barriers", "Hello there."):
        assert part in report

    # merging and deleting codes keeps themes consistent
    other = client.post(f"/api/projects/{pid}/codes", json={"name": "Limits"}).json()["result"]
    client.post(f"/api/projects/{pid}/codes/{code['barriers']}/merge", json={"into": other})
    assert client.get(url).json()["themes"][0]["codes"] == [other]
    client.delete(f"/api/projects/{pid}/codes/{other}")
    assert client.get(url).json()["themes"][0]["codes"] == []

    assert client.delete(f"{url}/{tid}").json()["themes"] == []
    assert client.app.state.db.list_notes(pid, "theme") == []


def test_notes_and_journal(client, video):
    pid, mid, code, cid = setup(client, video)
    notes = f"/api/projects/{pid}/notes"
    nid = client.post(notes, json={"kind": "familiarisation", "target": mid, "text": "Talks fast about mornings."}).json()["id"]
    assert client.get(notes, params={"kind": "familiarisation", "target": mid}).json()["notes"][0]["mine"]
    client.post(notes, json={"kind": "positionality", "text": "I also work from home."})
    entry = client.post(notes, json={"kind": "journal", "text": "Check my assumption.",
                                     "links": {"code": code["time"], "coding": cid, "evil": "x"}}).json()["id"]
    journal = client.get(f"/api/projects/{pid}/journal").json()
    assert journal["shared"] is None and journal["entries"][0]["links"] == {"code": code["time"], "coding": cid}
    assert journal["passages"][cid]["quote"] == "Hello there."
    assert client.patch(f"{notes}/{entry}", json={"text": "Checked."}).status_code == 200
    out = docx_text(client.get(f"/projects/{pid}/journal.docx").content)
    assert "I also work from home." in out and "Checked." in out and "Hello there." in out and "Time" in out
    assert "Talks fast" not in out  # familiarisation notes are not the journal

    for bad in ({"kind": "other", "text": "x"}, {"kind": "journal", "text": "  "},
                {"kind": "theme", "target": "nope", "text": "x"}):
        assert client.post(notes, json=bad).status_code in (400, 404)
    client.delete(f"/api/media/{mid}")
    assert client.app.state.db.get_note(pid, nid) is None


def test_history_has_no_quotes_and_follows_rounds(client, video):
    pid, mid, code, cid = setup(client, video)
    client.patch(f"/api/media/{mid}/codings/{cid}", json={"code_id": code["barriers"]})
    client.patch(f"/api/projects/{pid}/codes/{code['time']}", json={"name": "Time pressure"})
    assert client.post(f"/api/projects/{pid}/round").json() == {"round": 2}
    client.delete(f"/api/media/{mid}/codings/{cid}")
    url = f"/api/projects/{pid}/history"
    texts = [e["text"] for e in client.get(url).json()["events"]]
    assert texts[0] == "removed the code Barriers from a passage in interview one.mp4"
    assert "started coding round 2" in texts and "renamed the code Time to Time pressure" in texts
    assert "added the code Time" in texts
    assert any(t.startswith("changed a passage") or t.startswith("changed “Hello there.”") for t in texts)
    assert [e["round"] for e in client.get(url).json()["events"]][0] == 2
    assert [e["text"] for e in client.get(url, params={"code": "Time pressure"}).json()["events"]] == ["renamed the code Time to Time pressure"]
    assert "Hello" not in str(client.app.state.db.list_history(pid))


def test_pages(client, video):
    pid, mid, _, _ = setup(client, video)
    for url in (f"/projects/{pid}/themes", f"/projects/{pid}/journal", f"/media/{mid}", f"/projects/{pid}/excerpts"):
        r = client.get(url)
        assert r.status_code == 200 and _TagBalance(r.text).errors == [], url
    assert client.get("/projects/nope/themes").status_code == 404
    assert client.get(f"/projects/{pid}/themes.docx").status_code == 409
    assert client.get(f"/projects/{pid}/journal.docx").status_code == 409
