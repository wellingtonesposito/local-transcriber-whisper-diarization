"""Talking to GitHub (through the `gh` tool) and to the local clone of a shared study (through `git`).

Commands are always run as argument lists, never through a shell. A shared repository is someone else's input:
files are read from git's own storage, never followed as links, and only the expected paths are looked at.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..core.share import PATHS

MAX_RECORD = 20 * 1024 * 1024
RELEASE = "audio"  # shared audio is attached to the release of this name
SLOW = 3600  # seconds allowed for one upload or download
_REPO = re.compile(r"(?:(?:https://)?github\.com/|git@github\.com:)?([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100}?)(?:\.git)?/?")
_USER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")


class ShareError(RuntimeError):
    """Something the user should be told about: not signed in, repository not found, not private..."""


def repo_slug(text: str) -> str:
    """"owner/name" from what a user typed or pasted."""
    m = _REPO.fullmatch(str(text or "").strip())
    if not m or m.group(2) in (".", ".."):
        raise ShareError("Enter the repository as owner/name, or paste its GitHub address.")
    return f"{m.group(1)}/{m.group(2)}"


def user_name(text: str) -> str:
    name = str(text or "").strip().lstrip("@")
    if not _USER.fullmatch(name):
        raise ShareError("That is not a GitHub username.")
    return name


def _run(args: list[str], cwd: Path | None = None, data: bytes | None = None, timeout: int = 180) -> bytes:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"}
    try:
        done = subprocess.run(args, cwd=cwd, input=data, capture_output=True, timeout=timeout, env=env)
    except FileNotFoundError:
        raise ShareError(f"“{args[0]}” is not installed on this computer.")
    except subprocess.TimeoutExpired:
        raise ShareError("GitHub took too long to answer. Check your connection and try again.")
    if done.returncode:
        lines = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise ShareError(lines[-1][:300] if lines else f"{args[0]} failed")
    return done.stdout


class GitHub:
    """The real thing. Tests use a stand-in with the same methods that works on local folders."""

    def status(self) -> dict:
        found = {"git": bool(shutil.which("git")), "gh": bool(shutil.which("gh")), "login": None}
        if found["gh"]:
            try:
                found["login"] = self.login()
            except ShareError:
                pass
        return found

    def login(self) -> str:
        try:
            return _run(["gh", "api", "user", "--jq", ".login"], timeout=30).decode().strip()
        except ShareError:
            raise ShareError("Sign in to GitHub first: run “gh auth login” in a terminal.")

    def create(self, name: str) -> str:
        login = self.login()
        _run(["gh", "repo", "create", f"{login}/{name}", "--private"])
        return f"{login}/{name}"

    def is_private(self, repo: str) -> bool:
        out = _run(["gh", "repo", "view", repo, "--json", "visibility", "--jq", ".visibility"], timeout=60)
        return out.decode().strip().upper() == "PRIVATE"

    def web_url(self, repo: str) -> str:
        return f"https://github.com/{repo}"

    def clone_url(self, repo: str) -> str:
        return f"https://github.com/{repo}.git"

    def git_options(self) -> list[str]:
        # Use the gh sign-in for this command only; nothing is written to the user's git settings.
        return ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"]

    def add_person(self, repo: str, username: str) -> None:
        _run(["gh", "api", "-X", "PUT", f"repos/{repo}/collaborators/{username}", "-f", "permission=push"])

    def people(self, repo: str) -> dict:
        def names(path: str, pick: str) -> list[str]:
            return _run(["gh", "api", path, "--jq", pick], timeout=60).decode().split()

        return {"people": names(f"repos/{repo}/collaborators", ".[].login"),
                "invited": names(f"repos/{repo}/invitations", ".[].invitee.login")}

    def _assets(self, repo: str) -> list[list[str]] | None:
        """[name, state] of each file attached to the audio release, or None if there is no release yet."""
        try:
            out = _run(["gh", "release", "view", RELEASE, "-R", repo, "--json", "assets",
                        "--jq", ".assets[] | [.name, .state] | @tsv"], timeout=60)
        except ShareError as e:
            if "release not found" in str(e).lower():
                return None
            raise
        return [line.split("\t") for line in out.decode().splitlines()]

    def audio_names(self, repo: str) -> set[str]:
        return {a[0] for a in self._assets(repo) or [] if a[-1] == "uploaded"}  # a broken upload is sent again

    def audio_upload(self, repo: str, name: str, path: Path) -> None:
        if self._assets(repo) is None:
            _run(["gh", "release", "create", RELEASE, "-R", repo, "--title", "Audio",
                  "--notes", "Audio of the shared recordings."], timeout=120)
        with tempfile.TemporaryDirectory() as folder:  # the attached file takes the name of the one uploaded
            copy = Path(folder) / name
            shutil.copyfile(path, copy)
            _run(["gh", "release", "upload", RELEASE, str(copy), "-R", repo, "--clobber"], timeout=SLOW)

    def audio_download(self, repo: str, name: str, target: Path) -> None:
        _run(["gh", "release", "download", RELEASE, "-R", repo, "--pattern", name, "--output", str(target),
              "--clobber"], timeout=SLOW)

    def audio_delete(self, repo: str, name: str) -> None:
        _run(["gh", "release", "delete-asset", RELEASE, name, "-R", repo, "--yes"], timeout=120)

    def accept_invitation(self, repo: str) -> None:
        """Opening a shared project accepts the invitation to it, if one is waiting."""
        out = _run(["gh", "api", "user/repository_invitations", "--jq", ".[] | [.id, .repository.full_name] | @tsv"], timeout=60)
        for line in out.decode().splitlines():
            number, _, full_name = line.partition("\t")
            if full_name.lower() == repo.lower() and number.isdigit():
                _run(["gh", "api", "-X", "PATCH", f"user/repository_invitations/{number}"])


class Clone:
    """The local copy of a shared study. It only ever holds what has been sent or received."""

    def __init__(self, path: Path, hub, repo: str) -> None:
        self.path, self.hub, self.repo = path, hub, repo

    def _git(self, *args: str, data: bytes | None = None) -> bytes:
        return _run(["git", *self.hub.git_options(), *args], cwd=self.path, data=data)

    def ensure(self) -> None:
        if (self.path / ".git").exists():
            return
        shutil.rmtree(self.path, ignore_errors=True)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _run(["git", *self.hub.git_options(), "clone", "--quiet", "-c", "core.symlinks=false",
              self.hub.clone_url(self.repo), str(self.path)])
        self._git("config", "core.symlinks", "false")

    def fetch(self) -> str | None:
        """Get what is on GitHub. Returns the newest commit there, or None for an empty repository."""
        self._git("fetch", "--quiet", "--prune", "origin")
        try:
            return self._git("rev-parse", "--verify", "--quiet", "refs/remotes/origin/main").decode().strip()
        except ShareError:
            return None

    def records(self, commit: str | None) -> dict:
        """The records as they were in `commit`."""
        if not commit:
            return {}
        listed = []
        for entry in self._git("ls-tree", "-r", "-z", "--full-tree", commit).split(b"\0"):
            if not entry:
                continue
            meta, _, name = entry.partition(b"\t")
            mode, kind, sha = meta.split()
            path = name.decode("utf-8", "replace")
            if kind == b"blob" and mode in (b"100644", b"100755") and PATHS.fullmatch(path):  # no symlinks
                listed.append((path, sha.decode()))
        if not listed:
            return {}
        out = self._git("cat-file", "--batch", data="".join(f"{sha}\n" for _, sha in listed).encode())
        records, at = {}, 0
        for path, _ in listed:
            end = out.index(b"\n", at)
            size = int(out[at:end].split()[2])
            body = out[end + 1:end + 1 + size]
            at = end + 1 + size + 1
            if size > MAX_RECORD:
                raise ShareError(f"{path} in the shared repository is too large.")
            try:
                value = json.loads(body)
            except ValueError:
                raise ShareError(f"{path} in the shared repository is damaged.")
            if not isinstance(value, dict):
                raise ShareError(f"{path} in the shared repository is damaged.")
            records[path] = value
        return records

    def send(self, files: dict[str, bytes], message: str, author: str, onto: str | None) -> str:
        """Commit exactly `files` on top of `onto` and push. Returns the new commit."""
        if onto:
            self._git("checkout", "--quiet", "--force", "-B", "main", onto)
        else:
            self._git("symbolic-ref", "HEAD", "refs/heads/main")
        for entry in os.scandir(self.path):  # start from nothing, so removed records disappear
            if entry.name == ".git":
                continue
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(entry.path)
            else:
                os.unlink(entry.path)
        for name, content in files.items():
            target = self.path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        self._git("-c", f"core.excludesFile={os.devnull}", "add", "--all")  # ignore personal ignore lists
        identity = ["-c", f"user.name={author}", "-c", f"user.email={author}@users.noreply.github.com",
                    "-c", "commit.gpgsign=false"]
        _run(["git", *identity, "commit", "--quiet", "--allow-empty", "--no-verify", "-m", message], cwd=self.path)
        try:
            self._git("push", "--quiet", "origin", "HEAD:refs/heads/main")
        except ShareError:
            if onto:  # someone else sent first: forget this commit, the caller fetches and tries again
                self._git("reset", "--quiet", "--hard", onto)
            raise
        return self._git("rev-parse", "HEAD").decode().strip()


class Repository(Clone):
    """A shared study on GitHub, as Get and Send see it (a shared folder offers the same)."""

    def private(self) -> bool:
        return self.hub.is_private(self.repo)

    def audio_names(self) -> set[str]:
        return self.hub.audio_names(self.repo)

    def audio_upload(self, name: str, path: Path) -> None:
        self.hub.audio_upload(self.repo, name, path)

    def audio_download(self, name: str, target: Path) -> None:
        self.hub.audio_download(self.repo, name, target)

    def audio_delete(self, name: str) -> None:
        self.hub.audio_delete(self.repo, name)
