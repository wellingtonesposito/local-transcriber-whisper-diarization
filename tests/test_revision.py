import pytest

from transcriber.core.model import Edits, Segment, Transcript, Word
from transcriber.core.revision import Revision, RevisionError, align_words, tokens


def seg(i, start, speaker, text):
    words = [Word(w, start + k, start + k + 0.8) for k, w in enumerate(text.split())]
    return Segment(i, start, words[-1].end, speaker, text, words)


@pytest.fixture
def original():
    return Transcript(media={"filename": "a.wav"}, language="en", engine="t", model="t", params={}, segments=[
        seg(0, 0.0, "SPEAKER_00", "Hello there how are you"),
        seg(1, 10.0, "SPEAKER_01", "I am fine thanks. And the survey was a survey."),
        seg(2, 30.0, "SPEAKER_00", "Great.")])


@pytest.fixture
def rev(original):
    return Revision.from_transcript(original)


def check_invariant(r):
    for x in r.excerpts:
        assert [w.w for w in x.words] == tokens(x.text), x
    assert [x.start for x in r.excerpts] == sorted(x.start for x in r.excerpts)


def test_copy_of_original_has_no_changes(original, rev):
    assert [x.text for x in rev.excerpts] == [s.text for s in original.segments]
    assert rev.change_count() == 0 and rev.speakers == {"SPEAKER_00": "", "SPEAKER_01": ""}
    check_invariant(rev)


def test_migrates_earlier_edits(original):
    edits = Edits(speakers={"SPEAKER_00": "Researcher"}, segments={"0": {"text": "Hello, how are you"}, "2": {"deleted": True}})
    r = Revision.from_transcript(original, edits)
    assert r.excerpts[0].text == "Hello, how are you" and r.excerpts[0].edited
    assert r.excerpts[2].deleted and r.speakers["SPEAKER_00"] == "Researcher"
    assert r.change_count() == 2
    check_invariant(r)
    assert original.segments[0].text == "Hello there how are you"  # original untouched


def test_text_edit_keeps_timings_of_unchanged_words(rev):
    rev.set_text(0, "Hello  friend how are you")
    words = rev.excerpts[0].words
    assert words[0].start == 0.0 and words[2].start == 2.0 and words[4].start == 4.0
    assert words[1].w == "friend" and words[1].start == 1.0
    assert rev.excerpts[0].edited
    rev.set_text(0, "Hello there how are you")  # back to the original wording
    assert not rev.excerpts[0].edited
    with pytest.raises(RevisionError):
        rev.set_text(0, "   ")


def test_align_handles_insertions_at_both_ends():
    old = [Word("b", 1.0, 2.0)]
    out = align_words(old, "a b c", 0.0, 3.0)
    assert [w.w for w in out] == ["a", "b", "c"] and out[0].end <= out[1].start and out[2].start >= out[1].end


def test_assign_middle_of_a_sentence_splits_it_in_three(rev):
    rev.assign_words(0, 2, 0, 3, "SPEAKER_01")
    assert [(x.speaker, x.text) for x in rev.excerpts[:3]] == [
        ("SPEAKER_00", "Hello there"), ("SPEAKER_01", "how are"), ("SPEAKER_00", "you")]
    assert rev.excerpts[1].start == 2.0 and rev.excerpts[1].edited and not rev.excerpts[0].edited
    assert len({x.id for x in rev.excerpts}) == len(rev.excerpts)
    check_invariant(rev)


def test_assign_across_excerpts_and_backwards_selection(rev):
    rev.assign_words(1, 1, 0, 3, "new")  # selected right-to-left
    moved = [x for x in rev.excerpts if x.speaker == "SPEAKER_02"]
    assert [x.text for x in moved] == ["are you", "I am"]
    assert "SPEAKER_02" in rev.speakers
    check_invariant(rev)


def test_assign_rejects_stale_selection_without_adding_a_speaker(rev):
    with pytest.raises(RevisionError):
        rev.assign_words(0, 0, 0, 99, "new")
    assert list(rev.speakers) == ["SPEAKER_00", "SPEAKER_01"]


def test_add_keeps_time_order(rev):
    x = rev.add("SPEAKER_01", 6.0, "Sorry, what?", after_id=0)
    assert rev.excerpts[1] is x and x.added and 6.0 == x.start and x.end <= 10.0
    check_invariant(rev)
    late = rev.add("new", 99.0, "Bye", after_id=0)          # start is kept between its neighbours
    assert rev.excerpts[1] is late and late.start <= x.start
    check_invariant(rev)
    tail = rev.add("SPEAKER_00", 40.0, "See you")           # no anchor: placed by time
    assert rev.excerpts[-1] is tail
    with pytest.raises(RevisionError):
        rev.add("SPEAKER_00", 1, "  ")


def test_replace_all_whole_word_and_case(rev):
    assert rev.replace("survey", "study") == 2
    assert "the study was a study." in rev.excerpts[1].text
    assert rev.replace("a", "one") == 1                        # whole word only: not inside "am"
    assert rev.replace("HELLO", "Hi", match_case=True) == 0
    assert rev.replace("HELLO", "Hi") == 1
    assert rev.replace("thank", "x") == 0 and rev.replace("thank", "x", whole_word=False) == 1
    check_invariant(rev)


def test_replace_one_occurrence_and_phrase_and_literal_replacement(rev):
    assert rev.replace("survey", r"poll\1", only_id=1, occurrence=1) == 1
    assert rev.excerpts[1].text.endswith(r"was a poll\1.") and "the survey was" in rev.excerpts[1].text
    assert rev.replace("how are you", "how do you do") == 1
    check_invariant(rev)


def test_replacing_everything_in_an_excerpt_removes_it(rev):
    assert rev.replace("Great.", "", whole_word=False) == 1
    assert rev.excerpts[2].deleted and rev.excerpts[2].text == "Great."
    with pytest.raises(RevisionError):
        rev.replace("  ", "x")


def test_round_trip_and_export_shape(original, rev):
    rev.rename_speakers({"SPEAKER_00": " Researcher ", "NOPE": "x"})
    rev.set_deleted(2, True)
    again = Revision.from_dict(rev.to_dict())
    assert again.to_dict() == rev.to_dict()
    t = again.to_transcript(original)
    assert [s.id for s in t.segments] == [0, 1] and t.speakers["SPEAKER_00"]["name"] == "Researcher"
    assert t.speakers["SPEAKER_01"]["name"] is None


def test_words_keep_their_ids_through_edits(rev):
    ids = lambda: [w.id for x in rev.excerpts for w in x.words]
    before = ids()
    assert len(set(before)) == len(before) and None not in before

    first = rev.excerpts[0]
    words = [w.w.strip() for w in first.words]
    rev.set_text(first.id, " ".join(["Howdy", *words[1:], "friend"]))  # one corrected, one added
    after = [w.id for w in rev.excerpts[0].words]
    assert after[:-1] == before[:len(words)]  # the correction took over the replaced word's id
    assert after[-1] not in before

    everything = ids()
    rev.split(rev.excerpts[0].id, 1)
    assert ids() == everything  # splitting only moves words
    rev.add("SPEAKER_00", 0.5, "brand new words", after_id=None)
    assert len(set(ids())) == len(ids())

    again = Revision.from_dict(rev.to_dict())
    assert [w.id for x in again.excerpts for w in x.words] == ids() and again.next_word_id == rev.next_word_id


def test_older_copies_are_numbered_and_originals_stay_as_they_were(original):
    transcript = original
    assert all("id" not in w for s in transcript.to_dict()["segments"] for w in s["words"])
    old = Revision.from_transcript(transcript).to_dict()
    old.pop("next_word_id")
    for x in old["excerpts"]:
        for w in x["words"]:
            w.pop("id")
    rev = Revision.from_dict(old)
    ids = [w.id for x in rev.excerpts for w in x.words]
    assert ids == list(range(len(ids))) and rev.next_word_id == len(ids)


def test_codes_move_with_their_words(rev):
    first, second = rev.excerpts[0], rev.excerpts[1]
    rev.mark("c1", rev.span(second.id, 1, first.id, 3))  # "you" to "am", selected backwards
    assert rev.coding_spans()["c1"]["quote"] == "are you I am"
    rev.set_text(first.id, "Hello there how are really you")  # typed in the middle: still coded
    assert rev.coding_spans()["c1"]["quote"] == "are really you I am"
    rev.set_text(first.id, "Hello there how are all of you")  # replacements take the code along
    assert rev.coding_spans()["c1"]["quote"].endswith("you I am")
    rev.set_deleted(first.id, True)
    assert rev.coding_spans()["c1"]["quote"] == "I am"
    rev.set_deleted(first.id, False)
    rev.unmark("c1")
    assert rev.coding_spans() == {} and all("codes" not in w for x in rev.to_dict()["excerpts"] for w in x["words"])


def test_a_word_typed_inside_a_coded_passage_joins_it(rev):
    x = rev.excerpts[0]
    rev.mark("c", rev.span(x.id, 0, x.id, 4))
    rev.set_text(x.id, "Hello there how very are you")
    assert rev.coding_spans()["c"]["quote"] == "Hello there how very are you"
    rev.set_text(x.id, "Oh Hello there how very are you")  # typed before it: not part of it
    assert rev.coding_spans()["c"]["quote"] == "Hello there how very are you"
