import subprocess

from transcriber.core import audio
from transcriber.core.model import AsrResult, Turn, Word
from transcriber.server.hub import ShareError


class FakeEngine:
    name = "fake"

    def __init__(self):
        self.calls = 0

    def transcribe(self, wav, opts, on_progress, should_cancel):
        self.calls += 1
        on_progress(0.5, "half")
        return AsrResult("en", 3.0, [Word("Hello", 0.0, 0.5), Word("there.", 0.5, 1.0), Word("Um,", 1.4, 1.5),
                                     Word("Hi.", 1.5, 2.0)])


class FakeDiarizer:
    def __init__(self, fail=False):
        self.calls, self.fail = 0, fail

    def run(self, wav, token, on_progress, should_cancel, *a):
        self.calls += 1
        if self.fail:
            raise RuntimeError("auth")
        on_progress(1.0, "")
        return [Turn(0, 1.2, "SPEAKER_00"), Turn(1.2, 3, "SPEAKER_01")]


def make_media(path, seconds=3, video=True):
    cmd = [audio.ffmpeg_exe(), "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]
    if video:
        cmd += ["-f", "lavfi", "-i", f"color=c=black:s=64x64:d={seconds}", "-shortest"]
    subprocess.run(cmd + [str(path)], check=True)
    return path


class FakeHub:
    """Stands in for GitHub: repositories are local bare folders, shared by everyone in one test."""

    def __init__(self, root, login, state):
        self.root, self.name, self.state = root, login, state  # state: {"private": {repo: bool}, "people": {repo: []}}

    def status(self):
        return {"git": True, "gh": True, "login": self.name}

    def login(self):
        return self.name

    def create(self, name):
        repo = f"{self.name}/{name}"
        subprocess.run(["git", "init", "--quiet", "--bare", "-b", "main", self.clone_url(repo)], check=True)
        self.state["private"][repo] = True
        return repo

    def is_private(self, repo):
        return self.state["private"].get(repo, False)

    def web_url(self, repo):
        return f"https://github.com/{repo}"

    def clone_url(self, repo):
        return str(self.root / f"{repo}.git")

    def git_options(self):
        return []

    def add_person(self, repo, username):
        self.state["people"].setdefault(repo, []).append(username)

    def people(self, repo):
        return {"people": [repo.split("/")[0]], "invited": self.state["people"].get(repo, [])}

    def accept_invitation(self, repo):
        pass

    # audio attached to a release, as files in a folder beside the repository
    def _attached(self, repo):
        return self.root / f"{repo}.audio"

    def audio_names(self, repo):
        return {p.name for p in self._attached(repo).glob("*")}

    def audio_upload(self, repo, name, path):
        self._attached(repo).mkdir(exist_ok=True)
        (self._attached(repo) / name).write_bytes(path.read_bytes())

    def audio_download(self, repo, name, target):
        if self.state.get("broken"):
            raise ShareError("download failed")
        target.write_bytes((self._attached(repo) / name).read_bytes())

    def audio_delete(self, repo, name):
        (self._attached(repo) / name).unlink()
