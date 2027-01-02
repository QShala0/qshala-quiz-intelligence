"""Zero-AI pre-parser inspection stage (runs before Slide DB commit & R2 media uploads).

Performs fast structural, safety, and collateral checks on raw deck files:
  - Corrupt / unreadable archive or zero-slide deck detection (`CORRUPT_OR_EMPTY`)
  - Non-quiz PDF preflight (`PREFLIGHT_NON_QUIZ_PDF`, delegating to `is_non_quiz_pdf`)
  - Embedded credential scan across raw PPTX XML text + notes (`SECRET_IN_DECK`)
  - Clear non-quiz collateral / workshop deck detection without quiz markers (`COLLATERAL_DECK`)
"""
from __future__ import annotations

import logging
import os
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set

from backend.app.services.ingestion.deck_gate import GateEvaluation, slide_has_secret

logger = logging.getLogger(__name__)

PRE_PARSER_VERSION = "preparse-v1"

_A_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P_NS = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_R_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

_COLLATERAL_TEXT_RE = re.compile(
    r"facilitator\s*do\s*:|behavior\s+narration|behaviour\s+narration|"
    r"qshala[\-\s]*online\s+sales|gradeazy\s+credentials|mail\s+credentials|"
    r"are\s+you\s+ready\s+with\s+qshala\s+notebook|quizzing[\-\s]+oriented\s+ideation|"
    r"developmental\s+workshop",
    re.IGNORECASE,
)
_QUIZ_SIGNAL_RE = re.compile(
    r"(?:\?|\b(?:question\s*\d*|q\s*\d+|correct\s+answer|answers?|ans)\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PreParserResult:
    """Structured result from Stage 0 pre-parser checks."""

    passed: bool
    reason_code: Optional[str] = None
    reason_text: str = ""
    slide_count: int = 0
    slides: List[Dict[str, Any]] = field(default_factory=list)
    secret_slides: List[str] = field(default_factory=list)

    def to_gate_evaluation(self) -> GateEvaluation:
        """Convert a blocked PreParserResult into a GateEvaluation for `held_decks` persistence."""
        code = self.reason_code or "PRE_PARSER_HOLD"
        return GateEvaluation(
            triggered=not self.passed,
            reason_code=code,
            reason_text=self.reason_text,
            reasons=[(code, self.reason_text)],
            metrics={
                "slide_count": self.slide_count,
                "extracted_count": 0,
                "stage": "pre_parser",
                "pre_parser_version": PRE_PARSER_VERSION,
                "triggered_codes": [code] if not self.passed else [],
            },
        )


def _extract_xml_text(xml_bytes: bytes) -> str:
    """Extract slide or notes text, one line per paragraph.

    PowerPoint splits a paragraph into runs wherever formatting changes, even inside a word, so runs are joined
    without a separator: "Pass" + "word: x" must read as "Password: x" or the credential scan misses it.
    """
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return ""
    lines: List[str] = []
    for para in root.iter(f"{_A_NS}p"):
        parts: List[str] = []
        for elem in para.iter():
            if elem.tag == f"{_A_NS}t":
                parts.append(elem.text or "")
            elif elem.tag == f"{_A_NS}br":
                parts.append("\n")
        line = "".join(parts).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def _slide_sort_key(name: str) -> int:
    m = re.search(r"slide(\d+)\.xml$", name)
    return int(m.group(1)) if m else 0


def _ordered_slide_names(zf: zipfile.ZipFile, names: Set[str]) -> List[str]:
    """Slide parts in the order people see them. File numbers keep the creation order, so a moved slide would be
    reported under the wrong number. Falls back to file order when the presentation part cannot be read."""
    by_file = sorted((n for n in names if re.match(r"^ppt/slides/slide\d+\.xml$", n)), key=_slide_sort_key)
    try:
        rels = {
            r.attrib.get("Id"): posixpath.normpath(posixpath.join("ppt", r.attrib.get("Target", ""))).lstrip("/")
            for r in ET.fromstring(zf.read("ppt/_rels/presentation.xml.rels"))
        }
        root = ET.fromstring(zf.read("ppt/presentation.xml"))
        shown = [rels.get(s.attrib.get(f"{_R_NS}id")) for s in root.iter(f"{_P_NS}sldId")]
    except (KeyError, ET.ParseError):
        return by_file
    if not shown or any(n not in names for n in shown):
        return by_file
    return [n for n in shown if n]


def scan_pptx_raw_slides(file_path: str) -> List[Dict[str, Any]]:
    """Lightweight PPTX XML text scanner (zero R2 media uploads, zero python-pptx overhead)."""
    if not file_path or not os.path.exists(file_path):
        raise FileNotFoundError(f"Deck file missing on disk: {file_path}")
    if os.path.getsize(file_path) == 0:
        raise ValueError("Uploaded file is 0 bytes")

    with zipfile.ZipFile(file_path, "r") as zf:
        names = set(zf.namelist())
        slide_names = _ordered_slide_names(zf, names)
        if not slide_names:
            return []

        slides: List[Dict[str, Any]] = []
        for idx, s_name in enumerate(slide_names, start=1):
            slide_text = _extract_xml_text(zf.read(s_name))
            notes_text = ""
            # Check direct notesSlide relationship XML if present
            rels_name = s_name.replace("ppt/slides/", "ppt/slides/_rels/") + ".rels"
            if rels_name in names:
                try:
                    rels_root = ET.fromstring(zf.read(rels_name))
                    for rel in rels_root:
                        target = rel.attrib.get("Target", "")
                        if "notesSlide" in target:
                            resolved = os.path.normpath(
                                os.path.join("ppt/slides", target)
                            ).replace("\\", "/")
                            if resolved in names:
                                notes_text = _extract_xml_text(zf.read(resolved))
                                break
                except Exception:
                    pass
            slides.append(
                {
                    "slide_number": idx,
                    "title": (slide_text.splitlines()[0] if slide_text else "")[:200],
                    "extracted_text": slide_text,
                    "speaker_notes": notes_text,
                    "shapes": [],
                }
            )
        return slides


def _inspect_slides(
    slides: Sequence[Dict[str, Any]],
    *,
    filename: str = "",
) -> PreParserResult:
    if not slides:
        return PreParserResult(
            passed=False,
            reason_code="CORRUPT_OR_EMPTY",
            reason_text="Presentation contains 0 readable slides",
            slide_count=0,
            slides=[],
        )

    secret_slides = [
        str(s.get("slide_number") if s.get("slide_number") is not None else idx + 1)
        for idx, s in enumerate(slides)
        if slide_has_secret(s)
    ]
    if secret_slides:
        return PreParserResult(
            passed=False,
            reason_code="SECRET_IN_DECK",
            reason_text=f"Credential pattern detected on slide(s): {', '.join(secret_slides[:10])}",
            slide_count=len(slides),
            slides=list(slides),
            secret_slides=secret_slides,
        )

    joined = "\n".join(
        f"{s.get('extracted_text') or ''}\n{s.get('speaker_notes') or ''}" for s in slides
    )
    has_quiz_signal = bool(_QUIZ_SIGNAL_RE.search(joined))
    collateral_hits = len(_COLLATERAL_TEXT_RE.findall(joined))
    if not has_quiz_signal and collateral_hits >= 2:
        return PreParserResult(
            passed=False,
            reason_code="COLLATERAL_DECK",
            reason_text="Deck appears to be facilitator/collateral material with no quiz question signals",
            slide_count=len(slides),
            slides=list(slides),
        )

    return PreParserResult(
        passed=True,
        slide_count=len(slides),
        slides=list(slides),
    )


def run_pre_parser(
    *,
    file_path: str,
    file_ext: str,
    filename: str = "",
    pdf_slides: Optional[Sequence[Dict[str, Any]]] = None,
) -> PreParserResult:
    """Execute Stage 0 pre-parser checks on an uploaded deck prior to DB/R2/AI work."""
    ext = (file_ext or "").lower().strip()
    if ext in (".pptx", ".ppt"):
        try:
            slides = scan_pptx_raw_slides(file_path)
        except (zipfile.BadZipFile, ValueError, FileNotFoundError) as exc:
            return PreParserResult(
                passed=False,
                reason_code="CORRUPT_OR_EMPTY",
                reason_text=f"Unreadable or empty presentation archive ({type(exc).__name__})",
                slide_count=0,
                slides=[],
            )
        except Exception as exc:
            logger.warning("pre-parser PPTX XML scan hit %s on %s; deferring to full parser", type(exc).__name__, filename)
            return PreParserResult(passed=True, slide_count=0, slides=[])
        return _inspect_slides(slides, filename=filename)

    if ext == ".pdf":
        slides_list = list(pdf_slides or [])
        from backend.app.services.ingestion.pdf_parser import is_non_quiz_pdf

        pdf_reject = is_non_quiz_pdf(slides_list, filename or "")
        if pdf_reject:
            return PreParserResult(
                passed=False,
                reason_code="PREFLIGHT_NON_QUIZ_PDF",
                reason_text=f"Non-quiz PDF blocked by pre-parser ({pdf_reject})",
                slide_count=len(slides_list),
                slides=slides_list,
            )
        return _inspect_slides(slides_list, filename=filename)

    return PreParserResult(
        passed=False,
        reason_code="CORRUPT_OR_EMPTY",
        reason_text=f"Unsupported presentation extension: {ext or '(none)'}",
        slide_count=0,
        slides=[],
    )
