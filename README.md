# Transcriber

A local web app for turning interview recordings into speaker-labelled transcripts, built on
[Whisper](https://github.com/SYSTRAN/faster-whisper) (speech to text) and
[pyannote](https://github.com/pyannote/pyannote-audio) (who spoke when). Transcription and speaker identification run on
your computer, and nothing about your study leaves it unless you [share a project](#sharing-a-project). Sharing sends
transcripts and coding, plus audio only if you ask for it; video and original recordings are never sent. Exports are
designed for qualitative analysis software (NVivo, ATLAS.ti, MAXQDA, Dedoose) as well as plain text, Word, PDF and
captions.

1. **Create a project** for a study.
2. **Drag and drop** one or many audio/video files.
3. **Transcribe**, with live progress.
4. **Revise**: play the recording next to the text, correct words, fix who said what, add what was missed.
5. **Export** to the formats your analysis tool needs, or read the text inside the app.

## Quick start

Requirements: Python 3.10–3.12 and [uv](https://docs.astral.sh/uv/) (or plain `pip`). `ffmpeg` is bundled; a system
ffmpeg is used if you already have one.

```bash
# Apple Silicon Mac (adds the fast GPU engine)
uv venv --python 3.12 && uv pip install -e ".[asr,mlx]"

# Windows / Linux / Intel Mac
uv venv --python 3.12 && uv pip install -e ".[asr]"
```

On an NVIDIA machine, install the matching CUDA build of PyTorch first (see pytorch.org).

```bash
source .venv/bin/activate          # Windows: .venv\Scripts\activate
transcriber doctor                 # checks the installation
transcriber serve                  # opens http://127.0.0.1:8765
```

### One-click launch (macOS)

Double-click **`Transcriber.command`** in Finder. It starts the app and opens it in your browser; if the app is already
running it just opens it again. Keep the Terminal window open while you work, and close it (or press Ctrl+C) to stop the
app. To keep it handy, drag the file to the Dock or make an alias on your Desktop. The first time, macOS may ask you to
confirm opening it (right-click → Open). It reads the same optional `TRANSCRIBER_PORT` and `TRANSCRIBER_DATA` settings
as the command line.

### One-time setup for speaker identification

Telling speakers apart uses pyannote's models. They are free but gated by Hugging Face:

1. Create a free account and a **read** token at <https://huggingface.co/settings/tokens>.
2. Accept the terms on [pyannote/speaker-diarization-3.1](https://huggingface.co/pyannote/speaker-diarization-3.1)
   and [pyannote/segmentation-3.0](https://huggingface.co/pyannote/segmentation-3.0).
3. Open **Setup** in the app, paste the token, click **Test access**.

The token is stored in your data folder (readable only by you) and only ever sent to Hugging Face. After the first
download the models are cached and speaker identification works offline. Without a token you can still transcribe by
turning off **Identify speakers** (everything is then labelled as one speaker).

## Using the app

**Project page.** Drop files on the drop zone (or click it). New projects start on the **Interview** preset (2 speakers) with the `turbo` model; pick another preset (Focus group, Quick draft) or adjust the settings, then press **Transcribe**. Several files
are queued and processed one after another; models stay loaded between files, so a batch is faster than running files
separately. You can cancel a file at any time; if a run fails (for example because the Hugging Face terms were not yet
accepted) the finished stages are kept and **Retry** resumes where it stopped.

| Setting | What it does |
|---|---|
| Accuracy (model) | `turbo` by default: fast and accurate. `small` is faster; `large-v3` is the most accurate. |
| Language | Auto-detect, or force one for more stable results. |
| Speakers (exact number) | If you know it (most interviews: 2), say so. It improves speaker accuracy. Min/max are under *Advanced*. |
| Keep "um", "uh" | Nudges Whisper to transcribe disfluencies instead of silently dropping them. |
| Skip silence (VAD) | Fewer made-up words in quiet stretches. |
| Vocabulary / context | Names, jargon, acronyms to help spelling. |

**Transcripts screen.** Open it from the project in the sidebar (or the **Transcripts** button). It lists every transcribed
recording with two tags. The first is **To review**, **In review** (you have made changes, flagged a stopping point or
named speakers) or **Reviewed** (you marked it done); the second is **To code** or **Coded** (you marked it done). Click a
tag to open the transcript in Revise or Code mode. Filter by either, read the text, pin, or export one or all of them. The
**⋯** menu renames it, marks it reviewed or coded, or deletes the transcript. Recordings stay on the
**Recordings** screen, which is only about uploading and transcribing.

**Review page.** The header holds the title, whether you have reviewed it (in Code mode, coded it; click to change), the **Revise | Code** switch,
**Export** and a **⋯** menu (show the original, view as text, rename, pin). The header and toolbar stay in view while you
scroll. Speaker names sit above the transcript: click one to rename it, hover to see that speaker's share of the talking
time. Each speaker's consecutive lines are shown as one block. While the recording plays, the word being spoken is
highlighted and the view follows along (scroll yourself and it steps back for a few seconds). Click any word to play from
it, or click a timestamp to jump to the start of a block. **−5s** and **+5s** beside Play skip back and forward. Playback
speeds run from 0.5× to 2×, there is a volume control (it remembers your level), and the bar at the bottom shows who
spoke when; click it to jump.

| To | Do this |
|---|---|
| Correct words | Double-click a word (or press **Edit**). **Done** takes you back to the word you double-clicked. |
| Give words to another speaker | Select them and choose a speaker (or **New speaker**) in the bar that appears. In edit mode each sentence also has a speaker list. |
| Add something the transcriber missed | **Add below** on a block, or **+** above the transcript for the moment you are listening to. |
| Mark where you stopped | The flag on a block. Next time, the transcript opens there. |
| Fix a word everywhere | **Find and replace** (the magnifier above the transcript): match case and whole word, step through matches, replace one or all. |
| Take back a change | **Undo** (one step; press it again to bring the change back). |

**Original and Revised.** You work on the **Revised** copy. **⋯ → Show original** shows exactly what the transcriber
produced, read-only. The Revised version always holds your latest changes; "Reviewed" is only a label for the
Transcripts screen.

**Text view.** **⋯ → View as text** shows a transcript as plain text inside the app, in either version. Every export also keeps a
copy of the text as it was exported, listed there under *Saved at export*.

**Looking after your work.** In the sidebar, **Pinned** holds the projects and transcripts you pin, **In progress** the
transcripts with a "stopped here" flag, and **Recent** the ones you opened last. A recording and its transcript share one
name; renaming changes lists and export file names, not the stored media. **Delete transcript** keeps the recording (and
the saved text copies) so you can transcribe it again with another model or other settings. **Archive** hides a project
from your lists without deleting anything; find it under **Archived**.

For video recordings the video sits on the side by default. **Theater mode** (button under the video) makes it full width and
pins it to the top while the transcript scrolls below it, so you can watch what was on the screen while you read; the
video keeps playing when you switch, and the app remembers your choice. There is also a full-screen button.

Word highlighting uses Whisper's word timings. Words you leave alone keep their exact times when you edit a sentence;
new or changed words get times estimated from their neighbours.

> **Your original transcript is never modified.** Your changes are stored in a separate copy (`revision.json`), so you can
> always export either version.

### Codebook

Each project has a **Codebook** (in the sidebar under the project): codes and subcodes, each with a definition, when to
include and exclude it, an example and a memo. Only the name is required. A parent's color is used by its subcodes unless
one is given its own. **Sets** group codes from different parents. Drag a code onto another to make it a subcode or to
merge the two, or drag it between two codes to reorder (with the keyboard: Option and the arrow keys). Deleting a code
moves its subcodes up a level.

**Import** reads a REFI-QDA codebook (`.qdc`, the exchange format many qualitative tools use) or a CSV whose first row
names the columns: `code` (write subcodes as `Parent > Child`), and optionally `color`, `definition`, `include_when`,
`exclude_when`, `example`, `memo`, `sets`. You see what will change before anything is added, and text you have written is
never replaced. **Export** writes `.qdc`, CSV or a printable DOCX. **Copy from project** brings in another project's codes.

Set **Your name** on the Setup page; it is recorded on the codes you create.

### Coding

The **Revise | Code** switch at the top of a transcript turns on coding, on the Revised text. Code mode has its own
layout, with the codes as a palette on the left: tick to show or hide them, click a name to code the selected words,
and drag them to reorder, nest or merge, as in the codebook. The audio plays with each word highlighted as before; video plays sound only unless you tick **Show picture**.

- **Change a code** from the card on a coded passage (or under an answer in the survey grid). The memo stays, and **Undo**
  restores the old code.
- **Select words** to code them: pick a code, search for one, or type a new name (`Parent > Child` makes a subcode).
  Number keys apply the first nine. **Play selection** plays just those words. The audio pauses while you code and
  resumes when you press **Done** (untick *Pause while I code* to keep it playing).
- Show codes as **Labels** between the lines, **Underlines**, or **Off**. Hover a coded passage (or click its label) for
  its memo and to remove the code.
- Filter by set, code, subcode or coder, or show only coded excerpts. Marks under the timeline replay coded moments.

Codes stay on their words when you correct the text or change speakers. Removing coded words removes the code with them
(**Undo** brings both back). Deleting a transcript keeps the quoted passages in a list in the coding view.

### Importing transcripts and survey answers

**Import** on the Transcripts screen brings in material made elsewhere. It is coded like any transcript, without audio.

- **Transcripts:** TXT, DOCX, VTT or SRT. Speaker labels (`Name:`), timestamps and the table layout this app and NVivo
  export are recognised; you see what was found before anything is added. Files without times show none.
- **Survey answers:** a CSV with one row per person. Say which column is the participant ID, which are questions and
  which are attributes (such as role). Columns marked **Skip** are not stored, and ones that look like names or email
  addresses start that way. Each question becomes its own item and opens in a grid: **↑ ↓** to move between answers,
  **1–9** to put a code on the answer (or on the words you selected), **Enter** to search for or create a code.
  Attributes can filter the Excerpts page and form the columns of **By attribute**.

The imported file itself is not kept; to change something, delete the item and import it again. Attributes are in the
CSV, Word and JSON exports but not in `.qdpx`.

### Search

The box at the top of the **Transcripts** screen finds a word or phrase in every transcript and survey of the project,
and lists the matches under each one. The filters beside it (such as **To code**) narrow the search too. Matches stay
within one speaker's turn; click one to open it there. **Code matches** lets you tick several and code them together, on
the matched words or the whole sentence. In each transcript, one **Undo** takes back what that added.

### Excerpts and comparisons

Each project has an **Excerpts** page (in the sidebar).

- **Passages** lists what you coded, with the words around each. Ask with **Any of**, **All of** and **None of** (a code
  includes its subcodes), and say whether codes are together *on the same words* or *in the same speaker turn*. Narrow by
  set, transcript, speaker or coder. Click a passage to open it in the transcript.
- **By transcript** and **By speaker** count passages per code. **Codes together** shows how often each pair of codes
  meets. Click a number to see the passages behind it.

**Exports of coded material:**

| Where | What you get |
|---|---|
| **Export** on a transcript in Code mode | Word (the transcript with coded words underlined and numbered, codes and memos beside them), CSV (one row per coded passage) or JSON |
| **Export** on the Excerpts page, *These passages* | The passages your question finds, as Word (grouped by code), CSV or JSON |
| **Export** on the Excerpts page, *Whole project* | `.qdpx`, the REFI-QDA project format: codebook, sets, transcripts as plain text, codings and memos, for NVivo, MAXQDA, ATLAS.ti and others. Recordings are not included |

The `.qdpx` file follows the published schema; importing it into other tools has not been tried yet.

### Themes, memos, journal and history

- **Themes** (in the sidebar): start a theme, then drag codes onto it (or use **Add code…**). Give it a central concept, a
  status and dated memos, and read its extracts. **Map** draws the themes and their codes and saves as SVG; **Export**
  writes a Word report with each theme's extracts.
- **Notes** (on a transcript): familiarisation notes, kept with that transcript and deleted with it. Codes and coded
  passages have their own memos.
- **Journal:** dated entries with optional prompts and a positionality statement. An entry can point to a code, a
  transcript or a passage (**Write in journal** on the Excerpts page). It is private to you, and exports to Word.
- **History:** who changed codes, coding and themes, and when. **Start a new round** marks a fresh pass through the data.
  The history keeps names of codes and themes, never quoted text.

### Sharing a project

A project can be shared three ways. All combine changes the same way and keep transcripts in the hands of whoever
shared them. Check first that your ethics approval and data agreements allow the one you pick.

| Way | How it works |
|---|---|
| **GitHub** | A **private** repository. Needs `git` and GitHub's `gh` tool, signed in (`gh auth login`); Setup shows whether both are ready |
| **Shared folder** | A new or empty folder on OneDrive, Box, Dropbox or a network drive that your colleagues can also open. **Send changes** and **Get changes** write to it and read from it |
| **Files** | **Save a file to send** makes a `.transcriber` file; a colleague uses **Open a shared project**, works, saves a file and sends it back, and you use **Get changes from a file**. The file is not encrypted |

With a folder, let it finish syncing before you send or get, and take turns where you can: unlike GitHub it keeps no
history, so two sends at the same moment can leave duplicate copies (the app reports them).

The rest of this section describes GitHub; the same things are uploaded, or put in the folder or file, the other ways.

- **Share** (on the project) creates the repository. Then add colleagues by GitHub username.
- **Uploaded:** transcripts (with speaker names), the codebook and sets, coded passages, themes, notes, memos and the
  history. Your journal only if you tick **Include my journal**; each person decides for their own. **Never uploaded:**
  video, original recordings, tokens, the database, exports and backups.
- **Include audio** (off unless you tick it) also uploads an audio-only copy of each recording, about 29 MB an hour,
  without the file's metadata. Colleagues download it with **Open a shared project** or **Get changes**, and can listen
  while they code. Voices identify people, so check that consent and ethics approval cover it. The audio is attached to
  the repository's release named `audio`, not committed, so turning it off or deleting a transcript removes it from
  GitHub on your next **Send**. Colleagues keep what they already downloaded.
- A colleague uses **Open a shared project** on the Projects page and enters `owner/name`.
- **Send changes** and **Get changes** move work between you. Changes to different things combine. If you both changed the
  same thing, you choose yours, theirs, or an edited version.
- Transcripts and recordings change only on the computer that shared the project; everyone else (including you on a
  second computer) codes and writes memos. The app enforces this. GitHub itself gives collaborators write access to a
  personal repository.
- To give a colleague the video or original file, send it another way. **Attach recording** (on a transcript page with
  nothing to play) accepts only the exact file that was transcribed. Coding works without it.

Git keeps history: text you remove stays in the repository's past until you rewrite that history. Colleagues also keep
what they have already received, including transcripts you later delete. A public repository is refused.

### Export formats

| Format | Use it for |
|---|---|
| **DOCX (table)** | A `Timespan \| Speaker \| Content` table, the layout NVivo's transcript importer maps columns from. |
| **DOCX (paragraphs)** | `[timestamp] Speaker: text` paragraphs (MAXQDA, ATLAS.ti, reading). |
| **VTT** | Captions. Speaker style: `Name: text` or standard `<v Name>` voice tags. |
| **SRT** | Captions for video players, MAXQDA, ATLAS.ti. |
| **TXT** | `[timestamp] Speaker: text`, with or without timestamps. |
| **CSV** | `start, end, speaker, text`: Dedoose, Excel, R, Python. |
| **JSON** | Everything, including word-level timings and the settings used (for your methods section). |
| **PDF / MD** | Reading, printing, notes. |

Open the **Export** dialog from a transcript's row, from the review or text page, or with **Export all** on the Transcripts
screen. Tick the formats you need, choose **Original** or **Revised**, whether to include timestamps, and whether to give
one block per speaker turn (consecutive lines from one speaker are joined until another speaks; CSV and JSON always keep
one row per excerpt). **Preview text** shows the result first. One file in one format downloads directly; anything more
arrives as a `.zip`.

> **Please verify QDA imports once.** These layouts follow the vendors' published import guidance
> ([NVivo](https://help-nv.qsrinternational.com/14/win/Content/files/import-audio-video-transcripts.htm),
> [MAXQDA](https://www.maxqda.com/help-mx22/import/transcripts-with-timestamps),
> [ATLAS.ti](https://doc.atlasti.com/ManualMac.v9/Transcription/ImportingAutoTranscripts.html)), but they have not been
> tested inside those programs. Import one exported file into each tool you use and check that speakers, timestamps and
> media sync come through. Importers change between versions, and small tweaks (timestamp precision, speaker style) are
> easy to make in `src/transcriber/exporters/`.

PDF note: Latin-script languages (English, Spanish, Portuguese, French, German...) work everywhere; for other scripts the
PDF uses a system Unicode font if one is found.

## Command line

```bash
transcriber run interview.mp4 --formats vtt,docx_table,txt --model-size small --num-speakers 2 --clean
transcriber run interview.mp4 --no-diarize                       # no Hugging Face token needed
```

The original `whisper_diarize_clean_export.py` still works and writes a `.vtt` into `Local - Transcripts to revise/`.

## What changed from the original script

The review of the original script found several problems that affected transcript quality; the new core fixes them.

- **Speaker labels are assigned per word**, not per Whisper segment, so a segment that spans a speaker change is split
  correctly instead of attributing both speakers' words to one.
- **No more data-destroying cleanup.** "like", "you know", "I mean", "kind of" were removed everywhere ("I like pizza"
  became "I pizza"), `(inaudible)` markers were deleted, and an English spell-checker was applied to every language.
  Now only "um/uh/erm" and stutters are removed, only at export, and phrase fillers / pause markers / spell-check are
  opt-in (spell-check English only).
- **Failures no longer waste work.** Transcription and speaker results are saved as they finish.
- **Apple Silicon GPU** (mlx-whisper): about 5x faster than CPU on the same file in our test (`small` model).
  pyannote now uses the GPU when available (it previously always ran on CPU).
- **No files written next to your recordings**; the temporary WAV lives in the data folder.
- Dropped: `--punct` (it ran the whole audio through a punctuation model once per segment, and Whisper already
  punctuates) and the `--device/--compute-type/--auto-gpu` flags (now automatic).
- Segments are capped in length so captions and QDA imports stay readable.

## Where things live

Default data folder: `~/Transcriber` (override with the `TRANSCRIBER_DATA` environment variable).

```
app.db                                  projects, files, jobs
secrets/hf_token                        your Hugging Face token (mode 600)
projects/<project>/media/<file>/
    original.<ext>                      your upload, never modified
    audio.wav                           16 kHz working copy (safe to delete)
    checkpoints/                        saved intermediate results
    transcript.json                     the Original transcript with word timings, never changed
    revision.json                       your Revised copy (revision.undo.json: one step back)
    exports/                            text copies of what you exported
backups/<date>/                         database and transcripts, saved before an app update changes the database
shared/<project>/                       the local copy of a shared project's repository
```

Transcripts corrected with an earlier version of the app keep those corrections: they are carried into the Revised copy
when you first open the transcript.

The server only accepts connections from this computer (`127.0.0.1`), rejects requests from other web sites, and its pages
load no resources from the internet. It contacts GitHub only for projects you share or open.

## Troubleshooting

- **"Hugging Face denied access"**: do the one-time setup above; *Test access* on the Setup page tells you which agreement is missing.
- **A file failed**: the error is shown on the row. **Retry** keeps whatever finished.
- **Speaker identification is fast on a Mac**: it runs on the Apple GPU (about 18× faster than the CPU in our test, 5 minutes of audio in ~10 s).
- **Very slow on a Mac**: run `transcriber doctor`; if the engine says `faster-whisper`, install the `mlx` extra.
- **Out of memory on long files**: use a smaller model.

## Development

```bash
uv pip install -e ".[dev]"
pytest
```

Layout: `src/transcriber/core` (pipeline, engines, alignment, text transforms), `exporters/`, `server/` (FastAPI, Jinja +
HTMX/Alpine, SQLite, job worker), `tests/`. Dependency pins in `pyproject.toml` are deliberate: pyannote.audio 3.1.1
predates NumPy 2 and huggingface-hub 1.x, torchaudio must match torch, and matplotlib is needed but not declared by
pyannote. PyTorch 2.6 refuses to load pyannote's checkpoints by default, so `core/diarize.py` allowlists the four classes
they contain (instead of turning the safety check off).

## License

Released under the [MIT License](LICENSE). Third-party libraries and models keep their own licenses and terms; the vendored
front-end libraries are listed in `src/transcriber/server/static/vendor/README.txt`.
