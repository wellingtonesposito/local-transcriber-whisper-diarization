"""Two people working on one study through a (local, stand-in) repository."""
import json
import subprocess
import time

import pytest
from fastapi.testclient import TestClient

from transcriber.core import pipeline
from transcriber.core.share import merge
from transcriber.server.app import create_app
from transcriber.server.hub import ShareError, repo_slug, user_name
from transcriber.server.runner import InlineRunner

from fakes import FakeDiarizer, FakeEngine, FakeHub, make_media


class Computer:
    """An installation of the app with its own data folder."""

    def __init__(self, root, login, state, monkeypatch):
        self.data, self.monkeypatch = root / f"data-{login}", monkeypatch
        self.hub = FakeHub(root / "github", login, state)
        monkeypatch.setenv("TRANSCRIBER_DATA", str(self.data))
        self.client = TestClient(create_app(runner=InlineRunner(FakeDiarizer()), hub=self.hub))
        self.client.__enter__()

    def __getattr__(self, verb):
        def call(url, **kwargs):
            self.monkeypatch.setenv("TRANSCRIBER_DATA", str(self.data))  # "switch computers"
            return getattr(self.client, verb)(url, **kwargs)

        return call

    def ok(self, verb, url, **kwargs):
        r = getattr(self, verb)(url, **kwargs)
        assert r.status_code == 200, (url, r.status_code, r.text)
        return r.json()

    @property
    def db(self):
        return self.client.app.state.db

    def close(self):
        self.client.__exit__(None, None, None)


@pytest.fixture
def people(tmp_path, monkeypatch):
    monkeypatch.delenv("HF_TOKEN", raising=False)
    engine = FakeEngine()
    monkeypatch.setattr(pipeline, "get_engine", lambda name="auto": engine)
    state = {"private": {}, "people": {}}
    (tmp_path / "github").mkdir()
    ana, bo = Computer(tmp_path, "ana", state, monkeypatch), Computer(tmp_path, "bo", state, monkeypatch)
    yield ana, bo, state
    ana.close()
    bo.close()


@pytest.fixture
def study(people, tmp_path):
    """Ana has a transcribed, coded and shared project; Bo has opened it."""
    ana, bo, state = people
    video = make_media(tmp_path / "interview.mp4", video=True)
    ana.post("/projects", data={"name": "Remote work"}, follow_redirects=False)
    pid = ana.db.list_projects()[0]["id"]
    mid = ana.ok("post", f"/api/projects/{pid}/upload", params={"filename": "P01.mp4"}, content=video.read_bytes())["id"]
    ana.ok("post", f"/api/projects/{pid}/transcribe", json={})
    end = time.time() + 15
    while ana.db.get_media(mid)["status"] != "done":
        assert time.time() < end
        time.sleep(0.05)
    code = ana.ok("post", f"/api/projects/{pid}/codes", json={"name": "Barriers"})["result"]
    coding = ana.ok("post", f"/api/media/{mid}/codings",
                    json={"code_id": code, "start_id": 0, "start_word": 0, "end_id": 0, "end_word": 1})["result"]
    assert ana.post(f"/api/projects/{pid}/share", json={"name": "remote-work"}).status_code == 400  # must confirm
    ana.ok("post", f"/api/projects/{pid}/share", json={"name": "remote-work", "allowed": True})
    assert bo.ok("post", "/api/shared/open", json={"repo": "https://github.com/ana/remote-work.git"}) == {"project_id": pid}
    return {"pid": pid, "mid": mid, "code": code, "coding": coding, "video": video, "root": tmp_path}


def repo_files(study):
    out = subprocess.run(["git", "ls-tree", "-r", "--name-only", "main"], capture_output=True, text=True, check=True,
                         cwd=study["root"] / "github" / "ana" / "remote-work.git")
    return out.stdout.split()


def coding_doc(who, study):
    return who.ok("get", f"/api/media/{study['mid']}/coding")


def codes(who, study):
    return {c["name"]: c for c in who.ok("get", f"/api/projects/{study['pid']}/codebook")["codes"]}


def test_what_is_shared_and_what_stays_home(people, study):
    files = repo_files(study)
    assert f"codebook/codes/{study['code']}.json" in files and f"transcripts/{study['mid']}/revision.json" in files
    assert f"transcripts/{study['mid']}/codings/{study['coding']}.json" in files
    assert f"transcripts/{study['mid']}/text.txt" in files and "README.md" in files
    assert not [f for f in files if f.endswith((".mp4", ".wav", ".db")) or "token" in f or "backup" in f]


def test_a_colleague_gets_everything_but_the_recording(people, study):
    ana, bo, _ = people
    mid = study["mid"]
    rows = bo.ok("get", f"/api/media/{mid}/transcript")
    assert rows["readonly"] and rows["rows"][0]["text"] == "Hello there."
    assert [c["quote"] for c in coding_doc(bo, study)["codings"]] == ["Hello there."]
    assert bo.get(f"/media/{mid}/file").status_code == 404

    # transcripts are the owner's
    assert bo.put(f"/api/media/{mid}/segments/0", json={"text": "No."}).status_code == 403
    assert bo.patch(f"/api/media/{mid}", json={"name": "x"}).status_code == 403
    assert bo.delete(f"/api/media/{mid}/transcript").status_code == 403
    assert bo.delete(f"/api/media/{mid}").status_code == 403
    assert bo.post(f"/api/projects/{study['pid']}/transcribe", json={}).status_code == 403
    assert bo.put(f"/api/media/{mid}/segments/0", json={"text": "No."}).status_code == 403
    assert not ana.ok("get", f"/api/media/{mid}/transcript")["readonly"]

    # the recording is attached only if it is the same file
    assert bo.put(f"/api/media/{mid}/recording", content=b"something else").status_code == 400
    bo.ok("put", f"/api/media/{mid}/recording", content=study["video"].read_bytes())
    assert bo.get(f"/media/{mid}/file").status_code == 200


def test_changes_travel_both_ways_and_combine(people, study):
    ana, bo, _ = people
    pid, mid, url = study["pid"], study["mid"], f"/api/projects/{study['pid']}/share"
    # Bo adds a code and a memo; meanwhile Ana corrects the transcript and codes another passage
    new = bo.ok("post", f"/api/projects/{pid}/codes", json={"name": "Enablers"})["result"]
    bo.ok("post", f"/api/media/{mid}/codings",
          json={"code_id": new, "start_id": 1, "start_word": 0, "end_id": 1, "end_word": 0})
    bo.ok("patch", f"/api/media/{mid}/codings/{study['coding']}", json={"memo": "Bo's note"})
    ana.ok("put", f"/api/media/{mid}/segments/0", json={"text": "Hello everyone there."})
    ana.ok("patch", f"/api/projects/{pid}/codes/{study['code']}", json={"definition": "What gets in the way"})

    sent = bo.ok("post", f"{url}/send", json={"note": "first pass"})
    assert sent["sent"] >= 3 and "clashes" not in sent
    sent = ana.ok("post", f"{url}/send", json={})  # gets Bo's work first, then sends her own
    assert "clashes" not in sent and sent["received"] >= 3
    got = bo.ok("post", f"{url}/get", json={})
    assert got["received"] >= 2

    for who in (ana, bo):
        doc = coding_doc(who, study)
        assert {(c["quote"], c["memo"]) for c in doc["codings"]} == {("Hello everyone there.", "Bo's note"), ("Um,", "")}
        assert codes(who, study)["Barriers"]["definition"] == "What gets in the way"
        assert who.ok("get", f"/api/media/{mid}/transcript")["rows"][0]["text"] == "Hello everyone there."
    assert bo.ok("get", url)["pending"] == {"codes": 0, "sets": 0, "codings": 0, "themes": 0, "notes": 0, "transcripts": 0, "recordings": 0}
    assert ana.ok("post", f"{url}/send", json={})["sent"] == 0


def test_the_same_thing_changed_twice_is_asked_about(people, study):
    ana, bo, _ = people
    pid, url = study["pid"], f"/api/projects/{study['pid']}/share"
    code_url = f"/api/projects/{pid}/codes/{study['code']}"
    ana.ok("patch", code_url, json={"definition": "Ana's words", "example": "only Ana"})
    bo.ok("patch", code_url, json={"definition": "Bo's words"})
    ana.ok("post", f"{url}/send", json={})

    got = bo.ok("post", f"{url}/get", json={})
    (clash,) = got["clashes"]
    assert "Barriers" in clash["title"] and [f["name"] for f in clash["fields"]] == ["definition"]
    assert clash["fields"][0]["mine"] == "Bo's words" and clash["fields"][0]["theirs"] == "Ana's words"
    assert codes(bo, study)["Barriers"]["definition"] == "Bo's words"  # nothing applied until decided

    choice = {clash["path"]: {"side": "mine", "fields": {"definition": "Ana's and Bo's words"}}}
    assert "clashes" not in bo.ok("post", f"{url}/send", json={"choices": choice})
    ana.ok("post", f"{url}/get", json={})
    assert codes(ana, study)["Barriers"]["definition"] == "Ana's and Bo's words"
    assert codes(ana, study)["Barriers"]["example"] == "only Ana"


def test_removals_travel_and_used_codes_are_not_lost(people, study):
    ana, bo, _ = people
    pid, mid, url = study["pid"], study["mid"], f"/api/projects/{study['pid']}/share"
    extra = ana.ok("post", f"/api/projects/{pid}/codes", json={"name": "Spare"})["result"]
    ana.ok("post", f"{url}/send", json={})
    bo.ok("post", f"{url}/get", json={})
    # Bo starts using a code that Ana deletes; Bo also removes a coding
    bo.ok("post", f"/api/media/{mid}/codings",
          json={"code_id": extra, "start_id": 1, "start_word": 0, "end_id": 1, "end_word": 1})
    bo.ok("delete", f"/api/media/{mid}/codings/{study['coding']}")
    ana.ok("delete", f"/api/projects/{pid}/codes/{extra}")
    ana.ok("post", f"{url}/send", json={})
    assert "clashes" not in bo.ok("post", f"{url}/send", json={})
    ana.ok("post", f"{url}/get", json={})
    for who in (ana, bo):
        doc = coding_doc(who, study)
        assert [c["quote"] for c in doc["codings"]] == ["Um, Hi."]
        assert "Spare" in codes(who, study)


def test_codes_with_the_same_name_from_two_people_become_one(people, study):
    ana, bo, _ = people
    pid, mid, url = study["pid"], study["mid"], f"/api/projects/{study['pid']}/share"
    a = ana.ok("post", f"/api/projects/{pid}/codes", json={"name": "Time"})["result"]
    b = bo.ok("post", f"/api/projects/{pid}/codes", json={"name": "time"})["result"]
    bo.ok("post", f"/api/media/{mid}/codings", json={"code_id": b, "start_id": 1, "start_word": 0, "end_id": 1, "end_word": 0})
    bo.ok("post", f"{url}/send", json={})
    ana.ok("post", f"{url}/send", json={})
    bo.ok("post", f"{url}/get", json={})
    for who in (ana, bo):
        names = [n for n in codes(who, study) if n.lower() == "time"]
        assert len(names) == 1
        doc = coding_doc(who, study)
        assert all(c["code_id"] in {x["id"] for x in doc["codes"]} for c in doc["codings"]) and len(doc["codings"]) == 2
    assert a


def test_a_public_repository_is_never_sent_to_or_opened(people, study, tmp_path):
    ana, bo, state = people
    url = f"/api/projects/{study['pid']}/share"
    state["private"]["ana/remote-work"] = False
    bo.ok("post", f"/api/projects/{study['pid']}/codes", json={"name": "New"})
    before = repo_files(study)
    r = bo.post(f"{url}/send", json={})
    assert r.status_code == 400 and "public" in r.json()["detail"] and repo_files(study) == before
    bo.post(f"/projects/{study['pid']}/delete", follow_redirects=False)
    r = bo.post("/api/shared/open", json={"repo": "ana/remote-work"})
    assert r.status_code == 400 and "public" in r.json()["detail"]
    assert bo.db.list_projects() == []


def test_a_repository_that_is_not_a_study_or_has_tricks_in_it(people, study, tmp_path):
    ana, bo, state = people
    bo.post(f"/projects/{study['pid']}/delete", follow_redirects=False)
    # someone adds a link pointing outside the repository, and a file the app does not expect
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "--quiet", str(tmp_path / "github" / "ana" / "remote-work.git"), str(work)], check=True)
    secret = tmp_path / "secret.json"
    secret.write_text(json.dumps({"name": "stolen"}))
    (work / "codebook" / "codes" / "abc.json").symlink_to(secret)
    (work / "other.json").write_text("{}")
    subprocess.run(["git", "add", "-A"], cwd=work, check=True)
    subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@x", "commit", "-qm", "x"], cwd=work, check=True)
    subprocess.run(["git", "push", "-q", "origin", "HEAD:main"], cwd=work, check=True)
    bo.ok("post", "/api/shared/open", json={"repo": "ana/remote-work"})
    assert "stolen" not in codes(bo, study)

    empty = ana.hub.create("empty")
    r = bo.post("/api/shared/open", json={"repo": empty})
    assert r.status_code == 400 and "does not hold" in r.json()["detail"]


def test_owner_adds_people_and_colleague_cannot(people, study):
    ana, bo, state = people
    url = f"/api/projects/{study['pid']}/share"
    assert ana.ok("post", f"{url}/people", json={"username": "@cat"})["invited"] == ["cat"]
    assert bo.post(f"{url}/people", json={"username": "dan"}).status_code == 403
    assert ana.post(f"{url}/people", json={"username": "a b; rm"}).status_code == 400
    assert bo.delete(url).status_code == 403
    assert ana.ok("delete", url)["shared"] is False


@pytest.mark.parametrize("text", ["owner/name", "https://github.com/owner/name", "git@github.com:owner/name.git",
                                  " github.com/owner/name/ "])
def test_repository_addresses(text):
    assert repo_slug(text) == "owner/name"


@pytest.mark.parametrize("text", ["", "name", "a/b/c", "owner/..", "--flag/x y", "https://evil.example/owner/name"])
def test_bad_repository_addresses(text):
    with pytest.raises(ShareError):
        repo_slug(text)


@pytest.mark.parametrize("text", ["", "-x", "a b", "a;rm", "owner/name", "x" * 40])
def test_bad_usernames(text):
    with pytest.raises(ShareError):
        user_name(text)


def test_good_usernames():
    assert user_name(" @cat-2 ") == "cat-2"


def test_merge_keeps_both_sides_of_a_set():
    base = {"codebook/sets/s.json": {"name": "S", "code_ids": ["a", "b"]}}
    mine = {"codebook/sets/s.json": {"name": "S", "code_ids": ["a", "b", "c"]}}
    theirs = {"codebook/sets/s.json": {"name": "S", "code_ids": ["b", "d"]}}
    merged, clashes = merge(base, mine, theirs, owner=True)
    assert clashes == [] and merged["codebook/sets/s.json"]["code_ids"] == ["b", "c", "d"]


def test_pages_for_the_owner_and_a_colleague(people, study):
    from test_server import _TagBalance
    ana, bo, _ = people
    pid, mid = study["pid"], study["mid"]
    for who in (ana, bo):
        for url in ("/", f"/projects/{pid}", f"/projects/{pid}/files", f"/projects/{pid}/transcripts",
                    f"/projects/{pid}/share", f"/media/{mid}", "/setup"):
            r = who.get(url)
            assert r.status_code == 200 and _TagBalance(r.text).errors == [], (url, r.status_code, _TagBalance(r.text).errors)
    theirs, mine = bo.get(f"/projects/{pid}").text, ana.get(f"/projects/{pid}").text
    assert "Shared by ana" in theirs and "Drop recordings here" not in theirs and "Delete transcript" not in theirs
    assert "Drop recordings here" in mine and "Delete transcript" in mine
    assert "Delete transcript" not in bo.get(f"/projects/{pid}/transcripts").text
    assert "Attach recording" in bo.get(f"/media/{mid}").text and "Attach recording" not in ana.get(f"/media/{mid}").text
    status = ana.ok("get", f"/api/projects/{pid}/share")
    assert status["is_owner"] and status["private"] and status["people"] == ["ana"] and status["problem"] == ""
    assert not bo.ok("get", f"/api/projects/{pid}/share")["is_owner"]


def attached(study):
    return sorted(p.name for p in (study["root"] / "github" / "ana" / "remote-work.audio").glob("*"))


def test_audio_is_shared_only_when_turned_on_and_never_the_video(people, study):
    from transcriber.core import audio
    ana, bo, _ = people
    pid, mid, url = study["pid"], study["mid"], f"/api/projects/{study['pid']}/share"
    assert attached(study) == [] and bo.get(f"/media/{mid}/file").status_code == 404  # off unless chosen

    assert bo.put(f"{url}/audio", json={"on": True}).status_code == 403
    assert ana.ok("put", f"{url}/audio", json={"on": True})["pending"]["recordings"] == 1
    assert ana.ok("post", f"{url}/send", json={})["audio_sent"] == 1
    assert attached(study) == [f"{mid}.m4a"]
    assert not [f for f in repo_files(study) if f.endswith(".m4a")]  # attached to a release, not committed
    assert ana.ok("post", f"{url}/send", json={}).get("audio_sent") == 0  # not uploaded twice

    assert bo.ok("post", f"{url}/get", json={})["audio_received"] == 1
    got = study["root"] / "received.m4a"
    got.write_bytes(bo.get(f"/media/{mid}/file").content)
    assert audio.probe(got)["has_audio"] and "Video:" not in _describe(got)
    page = bo.get(f"/media/{mid}").text
    assert "<audio" in page and "<video" not in page and "Attach recording" not in page
    assert "<video" in ana.get(f"/media/{mid}").text  # the owner still has the picture

    ana.ok("put", f"{url}/audio", json={"on": False})
    assert ana.ok("post", f"{url}/send", json={})["audio_removed"] == 1
    assert attached(study) == []
    bo.ok("post", f"{url}/get", json={})
    assert bo.get(f"/media/{mid}/file").status_code == 200  # what was downloaded stays


def _describe(path):
    from transcriber.core import audio
    return subprocess.run([audio.ffmpeg_exe(), "-hide_banner", "-i", str(path)], capture_output=True, text=True).stderr


def test_deleting_a_transcript_removes_its_shared_audio(people, study):
    ana, _, _ = people
    url = f"/api/projects/{study['pid']}/share"
    ana.ok("put", f"{url}/audio", json={"on": True})
    ana.ok("post", f"{url}/send", json={})
    ana.ok("delete", f"/api/media/{study['mid']}/transcript")
    assert ana.ok("post", f"{url}/send", json={})["audio_removed"] == 1 and attached(study) == []


def test_a_download_that_fails_is_tried_again(people, study):
    ana, bo, state = people
    url = f"/api/projects/{study['pid']}/share"
    ana.ok("put", f"{url}/audio", json={"on": True})
    ana.ok("post", f"{url}/send", json={})
    state["broken"] = True
    assert bo.ok("post", f"{url}/get", json={})["audio_missing"] == 1
    state["broken"] = False
    assert bo.ok("post", f"{url}/get", json={})["audio_received"] == 1


def test_no_audio_goes_to_a_public_repository(people, study):
    ana, _, state = people
    url = f"/api/projects/{study['pid']}/share"
    ana.ok("put", f"{url}/audio", json={"on": True})
    state["private"]["ana/remote-work"] = False
    assert ana.post(f"{url}/send", json={}).status_code == 400
    assert attached(study) == []


def test_the_owner_on_a_second_computer_cannot_remove_the_originals(people, study, tmp_path, monkeypatch):
    ana, _, state = people
    url = f"/api/projects/{study['pid']}/share"
    ana.ok("put", f"{url}/audio", json={"on": True})
    ana.ok("post", f"{url}/send", json={})
    before = repo_files(study)
    (tmp_path / "second").mkdir()
    laptop = Computer(tmp_path / "second", "ana", state, monkeypatch)
    laptop.hub.root = ana.hub.root
    try:
        laptop.ok("post", "/api/shared/open", json={"repo": "ana/remote-work"})
        assert laptop.ok("get", f"/api/media/{study['mid']}/transcript")["readonly"]
        assert laptop.get(f"/media/{study['mid']}/file").status_code == 200
        assert not laptop.ok("get", url)["is_owner"]
        laptop.ok("post", f"/api/projects/{study['pid']}/codes", json={"name": "From the laptop"})
        laptop.ok("post", f"{url}/send", json={})
        assert set(before) <= set(repo_files(study)) and attached(study) == [f"{study['mid']}.m4a"]
    finally:
        laptop.close()


def test_surveys_and_imported_transcripts_travel(people, study):
    ana, bo, _ = people
    pid, url = study["pid"], f"/api/projects/{study['pid']}/share"
    csv_data = "id,role,hardest\nP1,staff,Paying for faster internet out of my own pocket.\n"
    got = ana.ok("post", f"/api/projects/{pid}/import/survey", params={"filename": "s.csv", "roles": '["id","attribute","question"]'},
                 content=csv_data.encode())
    text = ana.ok("post", f"/api/projects/{pid}/import/transcript", params={"filename": "n.txt", "apply": "true"},
                  content=b"Ana: Notes from the call.")
    ana.ok("post", f"{url}/send", json={})
    bo.ok("post", f"{url}/get", json={})
    (mid,) = got["ids"]
    assert bo.ok("get", f"/api/media/{mid}/survey")["rows"][0]["attrs"] == {"role": "staff"}
    assert bo.ok("get", f"/api/media/{text['id']}/transcript")["silent"]
    assert bo.get(f"/media/{text['id']}/file").status_code == 404
    assert bo.post(f"/api/projects/{pid}/import/transcript", params={"filename": "n.txt"}, content=b"x").status_code == 403
    code = bo.ok("post", f"/api/projects/{pid}/codes", json={"name": "Cost"})["result"]
    bo.ok("post", f"/api/media/{mid}/codings", json={"code_id": code, "start_id": 0, "start_word": 0, "end_id": 0, "end_word": 2})
    bo.ok("post", f"{url}/send", json={})
    ana.ok("post", f"{url}/get", json={})
    assert [c["quote"] for c in ana.ok("get", f"/api/media/{mid}/coding")["codings"]] == ["Paying for faster"]


def test_themes_notes_and_history_travel_but_the_journal_stays(people, study):
    ana, bo, _ = people
    pid, mid, url = study["pid"], study["mid"], f"/api/projects/{study['pid']}/share"
    notes = f"/api/projects/{pid}/notes"
    tid = ana.ok("post", f"/api/projects/{pid}/themes", json={"name": "Boundaries"})["result"]
    ana.ok("patch", f"/api/projects/{pid}/themes/{tid}", json={"add": study["code"]})
    ana.ok("post", notes, json={"kind": "familiarisation", "target": mid, "text": "Ana's first read."})
    ana.ok("post", notes, json={"kind": "journal", "text": "Ana's private doubt."})
    ana.ok("post", notes, json={"kind": "positionality", "text": "Ana's position."})
    ana.ok("post", f"{url}/send", json={})
    assert bo.ok("post", f"{url}/get", json={})["received"] >= 2

    def sent_text():
        out = subprocess.run(["git", "log", "-p", "--all"], capture_output=True, text=True, check=True,
                             cwd=study["root"] / "github" / "ana" / "remote-work.git")
        return out.stdout

    assert "Ana's first read." in sent_text()
    assert "Ana's private doubt." not in sent_text() and "Ana's position." not in sent_text()
    theme = bo.ok("get", f"/api/projects/{pid}/themes")["themes"][0]
    assert theme["name"] == "Boundaries" and theme["codes"] == [study["code"]]
    assert bo.ok("get", f"/api/projects/{pid}/journal")["entries"] == []
    shown = bo.ok("get", notes, params={"kind": "familiarisation", "target": mid})["notes"]
    assert [(n["text"], n["mine"]) for n in shown] == [("Ana's first read.", False)]
    assert bo.patch(f"{notes}/{shown[0]['id']}", json={"text": "changed"}).status_code == 403
    assert any("started the theme Boundaries" == e["text"] for e in bo.ok("get", f"/api/projects/{pid}/history")["events"])

    # both change the theme's idea: asked, not overwritten
    ana.ok("patch", f"/api/projects/{pid}/themes/{tid}", json={"concept": "Ana's idea"})
    bo.ok("patch", f"/api/projects/{pid}/themes/{tid}", json={"concept": "Bo's idea", "add": study["code"]})
    ana.ok("post", f"{url}/send", json={})
    (clash,) = bo.ok("post", f"{url}/get", json={})["clashes"]
    assert clash["title"] == "Theme “Boundaries”" and clash["fields"][0]["label"] == "Central concept"
    bo.ok("post", f"{url}/send", json={"choices": {clash["path"]: {"side": "mine"}}})

    # Bo shares a journal; Ana reads it, and turning it off takes it out again
    bo.ok("post", notes, json={"kind": "journal", "text": "Bo's shared thought."})
    assert bo.ok("put", f"{url}/journal", json={"on": True})["pending"]["notes"] == 1
    bo.ok("post", f"{url}/send", json={})
    ana.ok("post", f"{url}/get", json={})
    entries = ana.ok("get", f"/api/projects/{pid}/journal")["entries"]
    assert {(e["text"], e["mine"]) for e in entries} == {("Bo's shared thought.", False), ("Ana's private doubt.", True)}
    bo.ok("put", f"{url}/journal", json={"on": False})
    bo.ok("post", f"{url}/send", json={})
    ana.ok("post", f"{url}/get", json={})
    assert [e["text"] for e in ana.ok("get", f"/api/projects/{pid}/journal")["entries"]] == ["Ana's private doubt."]
    assert [e["text"] for e in bo.ok("get", f"/api/projects/{pid}/journal")["entries"]] == ["Bo's shared thought."]

    ana.ok("delete", f"/api/projects/{pid}/themes/{tid}")
    ana.ok("post", f"{url}/send", json={})
    bo.ok("post", f"{url}/get", json={})
    assert bo.ok("get", f"/api/projects/{pid}/themes")["themes"] == []
