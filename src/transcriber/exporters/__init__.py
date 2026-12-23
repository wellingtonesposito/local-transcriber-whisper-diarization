"""Exporter registry: name -> Exporter. Each renders (transcript, edits, options) to bytes."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Callable

from ..core.model import Edits, Transcript
from ..core.render import ExportOptions


@dataclass(frozen=True)
class Exporter:
    key: str
    label: str
    ext: str
    mime: str
    description: str
    render: Callable[[Transcript, Edits | None, ExportOptions], bytes]
    suffix: str = ""  # appended to the file stem so two formats sharing an extension don't collide


_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _registry() -> dict[str, Exporter]:
    from . import csv_, docx_, json_, md, pdf, srt, txt, vtt

    items = [
        Exporter("txt", "TXT", "txt", "text/plain", "Plain text: [timestamp] Speaker: text", txt.render),
        Exporter("docx", "DOCX (paragraphs)", "docx", _DOCX, "Word document, one paragraph per block", docx_.render_paragraphs),
        Exporter("docx_table", "DOCX (table)", "docx", _DOCX, "Word table: Timespan · Speaker · Content",
                 docx_.render_table, suffix="_table"),
        Exporter("pdf", "PDF", "pdf", "application/pdf", "Readable, printable transcript", pdf.render),
        Exporter("vtt", "VTT", "vtt", "text/vtt", "Timed captions with speaker labels", vtt.render),
        Exporter("srt", "SRT", "srt", "application/x-subrip", "Timed captions", srt.render),
        Exporter("csv", "CSV", "csv", "text/csv", "One row per excerpt: start, end, speaker, text", csv_.render),
        Exporter("json", "JSON", "json", "application/json", "Everything, including word timings and settings", json_.render),
        Exporter("md", "MD", "md", "text/markdown", "Markdown", md.render),
    ]
    return {e.key: e for e in items}


_CACHE: dict[str, Exporter] | None = None


def get_exporters() -> dict[str, Exporter]:
    global _CACHE
    if _CACHE is None:
        _CACHE = _registry()
    return _CACHE


def render(key: str, transcript: Transcript, edits: Edits | None, opts: ExportOptions | None = None) -> tuple[bytes, Exporter]:
    ex = get_exporters()[key]
    opts = opts or ExportOptions()
    if transcript.media.get("timed") is False:  # imported without times: don't print zeros
        opts = replace(opts, timestamps=False, merge_turns=False)
    return ex.render(transcript, edits, opts), ex
