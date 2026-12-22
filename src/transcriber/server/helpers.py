"""Small shared helpers: settings validation, export options, file names and display formats."""
from __future__ import annotations

import re
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import HTTPException

from ..core.pipeline import JobSettings
from ..core.render import ExportOptions

MEDIA_EXTS = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".oga", ".opus", ".wma", ".aif", ".aiff", ".caf",
              ".mp4", ".m4v", ".mov", ".mkv", ".avi", ".webm", ".wmv", ".mpg", ".mpeg", ".3gp", ".ts", ".mts"}
VIDEO_EXTS = {".mp4", ".m4v", ".mov", ".mkv", ".avi", ".webm", ".wmv", ".mpg", ".mpeg", ".3gp", ".ts", ".mts"}
ALLOWED_HOSTS = {"localhost", "127.0.0.1", "[::1]", "testserver"}
MODEL_SIZES = ["tiny", "base", "small", "medium", "large-v3", "turbo"]
LANGUAGES = [("", "Auto-detect"), ("en", "English"), ("es", "Spanish"), ("pt", "Portuguese"), ("fr", "French"),
             ("de", "German"), ("it", "Italian"), ("nl", "Dutch"), ("pl", "Polish"), ("ru", "Russian"),
             ("uk", "Ukrainian"), ("tr", "Turkish"), ("ar", "Arabic"), ("hi", "Hindi"), ("zh", "Chinese"),
             ("ja", "Japanese"), ("ko", "Korean"), ("sv", "Swedish"), ("he", "Hebrew")]


# ------------------------------------------------------------------ helpers
def clean_settings(d: dict | None) -> dict:
    """Validate/coerce user-supplied job settings; unknown keys are dropped, defaults filled in."""
    d = d or {}
    base = JobSettings()

    def opt_int(key, lo=1, hi=20):
        """A missing key means "use the default"; a key that is present but blank/null means "automatic"."""
        if key not in d:
            return getattr(base, key)
        try:
            n = int(d[key])
        except (TypeError, ValueError):
            return None
        return n if lo <= n <= hi else None

    def boolean(v, default):
        return default if v is None else (v if isinstance(v, bool) else str(v).lower() in ("1", "true", "on", "yes"))

    s = JobSettings(
        model_size=d.get("model_size") if d.get("model_size") in MODEL_SIZES else base.model_size,
        language=(d.get("language") or None) if (d.get("language") or "") in dict(LANGUAGES) else None,
        engine=d.get("engine") if d.get("engine") in ("auto", "mlx", "faster-whisper") else "auto",
        beam_size=opt_int("beam_size", 1, 10) or base.beam_size,
        vad=boolean(d.get("vad"), base.vad),
        initial_prompt=(str(d.get("initial_prompt") or "").strip()[:500] or None),
        preserve_disfluencies=boolean(d.get("preserve_disfluencies"), base.preserve_disfluencies),
        condition_on_previous_text=boolean(d.get("condition_on_previous_text"), base.condition_on_previous_text),
        diarize=boolean(d.get("diarize"), base.diarize),
        num_speakers=opt_int("num_speakers"),
        min_speakers=opt_int("min_speakers"),
        max_speakers=opt_int("max_speakers"),
    )
    return asdict(s)


def flag(q, name: str, default: bool = False) -> bool:
    v = q.get(name)
    return default if v is None else str(v).lower() in ("1", "true", "on", "yes")


def export_options(q) -> ExportOptions:
    """Layout options from query parameters (shared by single-file, zip and text-view requests)."""
    try:
        precision = max(0, min(3, int(q.get("precision", 1))))
    except ValueError:
        precision = 1
    style = q.get("speaker_style", "prefix")
    return ExportOptions(timestamps=flag(q, "timestamps", True), ts_precision=precision,
                         speaker_style=style if style in ("prefix", "voice") else "prefix",
                         merge_turns=flag(q, "merge_turns", True))


def export_version(q) -> str:
    """"original" (as transcribed) or "revised" (with the user's changes, the default)."""
    version = q.get("version", "revised")
    if version not in ("original", "revised"):
        raise HTTPException(400, "version must be original or revised")
    return version


def safe_filename(name: str) -> str:
    name = Path(name.replace("\\", "/")).name.strip()
    name = re.sub(r"[\x00-\x1f]", "", name)
    return name[:200] or "file"


def content_disposition(filename: str) -> str:
    ascii_name = re.sub(r'[^A-Za-z0-9._ -]', "_", filename)
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"


def fmt_duration(sec) -> str:
    if not sec:
        return "—"
    sec = int(round(sec))
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_hm(sec) -> str:
    """Compact total length: '1h 12m', '24m', '45s' or an em dash."""
    sec = int(round(sec or 0))
    if sec <= 0:
        return "—"
    h, r = divmod(sec, 3600)
    m = r // 60
    if h:
        return f"{h}h {m:02d}m"
    return f"{m}m" if m else f"{sec}s"


def fmt_when(ts) -> str:
    """A saved date and time, like "Dec 22, 2026 at 14:05" (local time)."""
    d = datetime.fromtimestamp(ts)
    return f"{d:%b} {d.day}, {d:%Y} at {d:%H:%M}"


def fmt_size(n) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return ""
