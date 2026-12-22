from __future__ import annotations

import json

from ..core.model import Edits, Transcript
from ..core.render import ExportOptions, speaker_display
from ..core.transforms import apply_transforms


def render(transcript: Transcript, edits: Edits | None, opts: ExportOptions) -> bytes:
    """Full export: metadata, one entry per excerpt with word timings, and the rendered text."""
    d = transcript.to_dict()
    tf = opts.resolve_transforms(transcript.language)
    overrides = edits.segments if edits else {}
    segments = []
    for s in d["segments"]:
        e = overrides.get(str(s["id"]), {})
        text = apply_transforms(e.get("text", s["text"]), tf)
        if e.get("deleted") or not text:
            continue
        s["speaker_name"] = speaker_display(transcript, edits, s["speaker"])
        s["rendered_text"] = text
        segments.append(s)
    d["segments"] = segments
    d["export"] = {"cleanup": opts.cleanup}
    return json.dumps(d, ensure_ascii=False, indent=2).encode("utf-8")
