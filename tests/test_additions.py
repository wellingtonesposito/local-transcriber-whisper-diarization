"""Changing a passage's code, searching across transcripts, and sharing without GitHub."""
import shutil
import zipfile
import io

from transcriber.core import search
from transcriber.core.model import Word
from transcriber.core.revision import Excerpt, Revision

from test_server import _TagBalance, client, transcribed, video  # noqa: F401  (fixtures)
from test_share import Computer, codes, coding_doc, people, study  # noqa: F401  (fixtures)


def revision():
    said = [("S0", "We had no time."), ("S0", "No time at all, honestly."), ("S1", "Timely help? No. Time!")]
    excerpts, n = [], 0
    for i, (speaker, text) in enumerate(said):
        words = [Word(w, n + k, n + k + 1, None, n + k) for k, w in enumerate(text.split())]
        excerpts.append(Excerpt(i, words[0].start, words[-1].end, speaker, text, words))
        n += len(words)
    return Revision({"S0": "Ana", "S1": ""}, excerpts, 3, next_word_id=n)


def test_search_finds_phrases_within_a_turn():
    rev = revision()
    hits = search.find(rev, "no time")
    assert [(h["first"], h["last"], h["speaker"]) for h in hits] == [(2, 3, "Ana"), (4, 5, "Ana")]  # not "No. Time!"
    assert (hits[0]["sentence_first"], hits[0]["sentence_last"]) == (0, 3)
    assert [p for p in hits[1]["pieces"] if p["on"]][0]["t"] == "No time"
    (across,) = search.find(rev, "time. No")  # over a sentence break, same speaker
    assert (across["sentence_first"], across["sentence_last"]) == (0, 8)
    assert not search.find(rev, "honestly. Timely")  # never into another speaker's words
    assert len(search.find(rev, "time")) == 3 and len(search.find(rev, "time", whole_word=False)) == 4
    assert [h["first"] for h in search.find(rev, "no time", match_case=True)] == [2]


def coded(client, pid, mid, name, first=0, last=1):
    code = client.post(f"/api/projects/{pid}/codes", json={"name": name}).json()["result"]
    cid = client.post(f"/api/media/{mid}/codings",
                      json={"code_id": code, "start_id": 0, "start_word": first, "end_id": 0, "end_word": last}).json()["result"]
    return code, cid


def test_changing_a_passages_code_keeps_the_memo_and_can_be_undone(client, video):
    pid, mid = transcribed(client, video)
    first, cid = coded(client, pid, mid, "First")
    second = client.post(f"/api/projects/{pid}/codes", json={"name": "Second"}).json()["result"]
    url = f"/api/media/{mid}/codings/{cid}"
    client.patch(url, json={"memo": "keep me"})
    (row,) = client.patch(url, json={"code_id": second}).json()["codings"]
    assert (row["id"], row["code_id"], row["memo"]) == (cid, second, "keep me")

    client.post(f"/api/media/{mid}/undo")
    assert client.get(f"/api/media/{mid}/coding").json()["codings"][0]["code_id"] == first
    client.post(f"/api/media/{mid}/undo")  # again redoes it
    assert client.get(f"/api/media/{mid}/coding").json()["codings"][0]["code_id"] == second

    # a later change clears it: undo then takes back that change, not the code
    client.put(f"/api/media/{mid}/segments/0", json={"text": "Hello you."})
    client.post(f"/api/media/{mid}/undo")
    assert client.get(f"/api/media/{mid}/coding").json()["codings"][0]["code_id"] == second

    client.post(f"/api/media/{mid}/codings", json={"code_id": first, "start_id": 0, "start_word": 0, "end_id": 0, "end_word": 1})
    r = client.patch(url, json={"code_id": first})
    assert r.status_code == 400 and "already" in r.json()["detail"]
    assert client.patch(url, json={"code_id": "nope"}).status_code == 400


def test_searching_and_coding_every_match(client, video):
    pid, mid = transcribed(client, video)
    url = f"/api/projects/{pid}/search"
    hits = lambda **params: [h for g in client.get(url, params=params).json()["groups"] for h in g["hits"]]  # noqa: E731
    assert client.get(url).json()["total"] == 0
    found = client.get(url, params={"q": "hello there"}).json()
    assert found["total"] == 1 and found["found_in"] == 1
    (group,) = found["groups"]
    assert (group["id"], group["name"], group["count"], group["state"], group["coded"]) == (mid, "interview one.mp4", 1, "to_review", False)
    (hit,) = group["hits"]
    assert hit["media_id"] == mid and hit["codes"] == []
    other = hits(q="hi")[0]

    code = client.post(f"/api/projects/{pid}/codes", json={"name": "Greeting"}).json()["result"]
    body = {"code_id": code, "hits": [{"media_id": h["media_id"], "first": h["first"], "last": h["last"]} for h in (hit, other, hit)]}
    assert client.post(f"{url}/code", json=body).json() == {"added": 2, "skipped": 1}
    assert client.post(f"{url}/code", json=body).json() == {"added": 0, "skipped": 3}
    assert hits(q="hello there")[0]["codes"] == [code]
    assert sorted(c["quote"] for c in client.get(f"/api/media/{mid}/coding").json()["codings"]) == ["Hello there.", "Hi."]
    assert "coded 2 search results in interview one.mp4 as Greeting" in [
        e["text"] for e in client.get(f"/api/projects/{pid}/history").json()["events"]]
    client.post(f"/api/media/{mid}/undo")  # one step for the whole batch in this transcript
    assert client.get(f"/api/media/{mid}/coding").json()["codings"] == []

    assert client.post(f"{url}/code", json={"code_id": "nope", "hits": body["hits"]}).status_code == 400
    assert client.post(f"{url}/code", json={"code_id": code, "hits": []}).status_code == 400


def test_search_is_on_the_transcripts_screen_and_follows_its_filter(client, video):
    pid, mid = transcribed(client, video)
    url = f"/api/projects/{pid}/search"
    found = lambda name: client.get(url, params={"q": "hello", "filter": name}).json()["total"]  # noqa: E731
    assert [found(f) for f in ("all", "todo", "reviewed", "tocode", "coded")] == [1, 1, 0, 1, 0]
    client.put(f"/api/media/{mid}/reviewed", json={"reviewed": True})
    client.put(f"/api/media/{mid}/coded", json={"coded": True})
    assert [found(f) for f in ("todo", "reviewed", "tocode", "coded")] == [0, 1, 0, 1]
    assert client.get(url, params={"q": "hello", "filter": "nope"}).status_code == 400

    page = client.get(f"/projects/{pid}/transcripts").text
    assert "Search words in all transcripts" in page and "Code matches" in page and _TagBalance(page).errors == []
    assert f"/projects/{pid}/search" not in page  # no separate page in the menu
    r = client.get(f"/projects/{pid}/search?q=hello", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/projects/{pid}/transcripts?q=hello"
    listing = client.get(f"/projects/{pid}/transcripts/list").text
    assert _TagBalance(listing).errors == [] and 'x-show="!searching' in listing


# ------------------------------------------------------------------ without GitHub
def passages(who, study):
    return sorted((c["quote"], c["memo"]) for c in coding_doc(who, study)["codings"])


def test_sharing_through_a_folder(people, study, tmp_path):
    ana, bo, _ = people
    pid, mid, url = study["pid"], study["mid"], f"/api/projects/{study['pid']}/share"
    ana.ok("delete", url)  # leave GitHub
    bo.post(f"/projects/{pid}/delete", follow_redirects=False)
    folder = tmp_path / "Team drive" / "study"
    folder.parent.mkdir()
    (tmp_path / "busy").mkdir()
    (tmp_path / "busy" / "other.doc").write_text("x")
    for bad in ("", "relative/path", str(tmp_path / "busy"), str(ana.data / "inside"), str(tmp_path / "no" / "where")):
        assert ana.post(url, json={"method": "folder", "path": bad, "allowed": True}).status_code == 400, bad
    status = ana.ok("post", url, json={"method": "folder", "path": str(folder), "audio": True, "allowed": True})
    assert status["kind"] == "folder" and status["problem"] == "" and status["pending"]["codes"] == 0
    assert (folder / "project.json").exists() and list((folder / "audio").glob("*.m4a"))
    assert not list(folder.rglob("*.mp4"))

    assert bo.ok("post", "/api/shared/open", json={"path": str(folder)}) == {"project_id": pid}
    assert bo.ok("get", f"/api/media/{mid}/transcript")["readonly"] and passages(bo, study) == [("Hello there.", "")]
    assert bo.get(f"/media/{mid}/file").status_code == 200

    bo.ok("patch", f"/api/media/{mid}/codings/{study['coding']}", json={"memo": "Bo"})
    ana.ok("post", f"/api/projects/{pid}/codes", json={"name": "Enablers"})
    bo.ok("post", f"{url}/send", json={})
    assert "clashes" not in ana.ok("post", f"{url}/send", json={})
    bo.ok("post", f"{url}/get", json={})
    for who in (ana, bo):
        assert passages(who, study) == [("Hello there.", "Bo")] and "Enablers" in codes(who, study)

    # a sync service's duplicate is reported, not read
    (folder / "codebook" / "codes" / f"{study['code']} (1).json").write_text("{}")
    assert "copies the sync service made" in ana.ok("get", url)["problem"]
    # half-synced or emptied: nothing is deleted
    hidden = tmp_path / "hidden"
    shutil.move(folder / "codebook", hidden)
    (folder / "project.json").unlink()
    r = bo.post(f"{url}/get", json={})
    assert r.status_code == 400 and "missing" in r.json()["detail"] and "Enablers" in codes(bo, study)
    shutil.rmtree(folder)
    assert "not there" in bo.ok("get", url)["problem"]


def save_file(who, pid):
    r = who.post(f"/api/projects/{pid}/share/file")
    assert r.status_code == 200, r.text
    return r.content


def take(who, pid, data, choices=None):
    r = who.post(f"/api/projects/{pid}/share/file/import", content=data)
    assert r.status_code == 200, r.text
    if choices and "clashes" in r.json():
        return who.ok("post", f"/api/projects/{pid}/share/file/apply", json={"choices": choices(r.json()["clashes"])})
    return r.json()


def test_sharing_by_file_back_and_forth(people, study):
    ana, bo, _ = people
    pid, mid, url = study["pid"], study["mid"], f"/api/projects/{study['pid']}/share"
    ana.ok("delete", url)
    bo.post(f"/projects/{pid}/delete", follow_redirects=False)
    assert ana.ok("post", url, json={"method": "file", "audio": True, "allowed": True})["kind"] == "file"
    first = save_file(ana, pid)
    names = zipfile.ZipFile(io.BytesIO(first)).namelist()
    assert "records.json" in names and f"audio/{mid}.m4a" in names and not [n for n in names if n.endswith(".mp4")]
    assert bo.ok("post", "/api/shared/open-file", content=first) == {"project_id": pid}
    assert bo.ok("get", f"/api/media/{mid}/transcript")["readonly"] and bo.get(f"/media/{mid}/file").status_code == 200
    assert passages(bo, study) == [("Hello there.", "")]

    memo = f"/api/media/{mid}/codings/{study['coding']}"
    definition = f"/api/projects/{pid}/codes/{study['code']}"
    for round_ in (1, 2, 3):  # each side changes something different every round: never a question
        ana.ok("patch", definition, json={"definition": f"Ana {round_}"})
        bo.ok("patch", memo, json={"memo": f"Bo {round_}"})
        got = take(ana, pid, save_file(bo, pid))
        assert "clashes" not in got, (round_, got)
        got = take(bo, pid, save_file(ana, pid))
        assert "clashes" not in got, (round_, got)
        for who in (ana, bo):
            assert passages(who, study) == [("Hello there.", f"Bo {round_}")]
            assert codes(who, study)["Barriers"]["definition"] == f"Ana {round_}"

    # two files in a row from one side, with nothing sent back between them
    bo.ok("post", f"/api/projects/{pid}/codes", json={"name": "Extra"})
    one = save_file(bo, pid)
    assert "clashes" not in take(ana, pid, one)
    ana.ok("patch", definition, json={"definition": "Ana after"})
    bo.ok("delete", memo)
    assert "clashes" not in take(ana, pid, save_file(bo, pid))
    assert passages(ana, study) == [] and codes(ana, study)["Barriers"]["definition"] == "Ana after"
    assert "clashes" not in take(bo, pid, save_file(ana, pid))
    assert codes(bo, study)["Barriers"]["definition"] == "Ana after" and "Extra" in codes(bo, study)

    # the same thing changed by both: asked
    ana.ok("patch", definition, json={"definition": "Mine"})
    bo.ok("patch", definition, json={"definition": "Theirs"})
    data = save_file(bo, pid)
    r = ana.ok("post", f"{url}/file/import", content=data)
    assert [f["name"] for f in r["clashes"][0]["fields"]] == ["definition"]
    assert codes(ana, study)["Barriers"]["definition"] == "Mine"
    ana.ok("post", f"{url}/file/apply", json={"choices": {r["clashes"][0]["path"]: {"side": "theirs"}}})
    assert codes(ana, study)["Barriers"]["definition"] == "Theirs"

    for bad, why in ((data, "already"), (first, "yourself"), (b"not a zip", "not a Transcriber")):
        r = ana.post(f"{url}/file/import", content=bad)
        assert r.status_code == 400 and why in r.json()["detail"], (why, r.text)
    assert bo.post("/api/shared/open-file", content=first).status_code == 400  # already there
    assert ana.ok("get", url)["pending"]["codes"] >= 0
    page = ana.get(f"/projects/{pid}/share")
    assert page.status_code == 200 and _TagBalance(page.text).errors == []
