"""Audience + safety logic for the prompt engine, built on fields that ALREADY exist on bank candidates
(india_international, sensitivity, shelf_life, difficulty_score, tagged, ...). Pure functions: no DB, no LLM.

HARD rules (passes_hard) are never relaxed silently: format, no_images, school_safe, evergreen.
SOFT rules (audience_score, difficulty_penalty) only reorder; they never remove a question.
"""
from typing import Any, Dict, Iterable, List, Optional, Set

from backend.app.services.ingestion.round_types import ROUND_TYPES

Candidate = Dict[str, Any]

HARD_FLAGS = ("format", "no_images", "school_safe", "evergreen", "india_international", "source")
_BANDS = {"easy": (0.0, 0.35), "medium": (0.35, 0.65), "hard": (0.65, 1.01)}
_IN_MARKERS = (
    "india", "indian", "bharat", "bharatiya", "hindustan", "hindustani",
    "karnataka", "bangalore", "bengaluru", "mumbai", "bombay", "delhi", "chennai", "madras",
    "kolkata", "calcutta", "pune", "hyderabad", "mysore", "mysuru", "hassan",
    "kerala", "tamil nadu", "tamilnadu", "andhra", "telangana", "maharashtra",
    "gujarat", "rajasthan", "punjab", "haryana", "uttar pradesh", "bihar", "bengal",
    "odisha", "orissa", "assam", "goa", "kashmir", "ladakh", "himachal", "uttarakhand",
    "isro", "drdo", "rbi", "lic", "iit", "iim", "aiims", "csir", "chandrayaan", "mangalyaan",
    "gaganyaan", "aditya l1", "sriharikota", "vikram sarabhai", "satish dhawan",
    "gandhi", "nehru", "patel", "kalam", "ramanujan", "bose", "tilak", "ambedkar",
    "modi", "sharma", "chawla", "tendulkar", "kohli", "dhoni"
)


def _lc(v: Any) -> str:
    return (v or "").strip().lower() if isinstance(v, str) else ""


# ------------------------------------------------------------------ hard filters
_FORMAT_ALIASES = {
    "CONNECT_4": "CONNECT",
    "STEPPED_CLUE": "THREE_CLUE",
    "3_CLUE": "THREE_CLUE",
    "3CLUE": "THREE_CLUE",
    "AUDIO_CLUE": "AUDIO",
    "QA": "STANDARD_QA",
    "SLIDE_QA": "STANDARD_QA",
    "MULTIPLE_CHOICE": "MCQ",
}


def canon_format(f: Optional[str]) -> str:
    """One name per format: CONNECT_4 and CONNECT, STEPPED_CLUE (old name) and THREE_CLUE, QA and STANDARD_QA are the same thing."""
    f = (f or "STANDARD_QA").upper()
    return _FORMAT_ALIASES.get(f, f)


def matches_kind(c: Dict[str, Any], kind: str) -> bool:
    """Is this question of the asked-for kind? A kind is a format ("3 clue") or a round ("potpourri", "buzzer")."""
    kind = canon_format(kind)
    if kind in ROUND_TYPES:
        return str(c.get("round_type") or "").upper() == kind or (
            kind == "BUZZER" and str(c.get("play_mode") or "").upper() == kind)
    return canon_format(c.get("question_format")) == kind


def passes_hard(c: Candidate, filters: Dict[str, Any], format_filter: Optional[str] = None,
                skip: Optional[str] = None) -> bool:
    """True if the candidate satisfies every hard rule. `skip` ignores one rule (used to count what a rule blocks)."""
    f = filters or {}
    if skip != "format" and format_filter and not matches_kind(c, format_filter):
        return False
    if skip != "no_images" and f.get("no_images"):
        # Real image lists only. `image_dependent` is a loose "short question" heuristic, so it is NOT used here.
        if c.get("question_images") or c.get("answer_images") or c.get("image_refs"):
            return False
    if skip != "require_images" and f.get("require_images"):
        if not (c.get("question_images") or c.get("answer_images") or c.get("image_refs") or c.get("image_dependent")):
            return False
    if skip not in ("document_ids", "source") and f.get("document_ids"):
        allowed_ids = {str(x).strip() for x in (f.get("document_ids") or []) if str(x).strip()}
        if allowed_ids and str(c.get("document_id") or "") not in allowed_ids:
            return False
    if skip not in ("deck_filter", "source") and f.get("deck_filter"):
        doc_blob = f"{_lc(c.get('document_title'))} {_lc(c.get('document_filename'))}".strip()
        tokens = [str(t).strip().lower() for t in (f.get("deck_filter") or []) if str(t).strip()]
        if tokens and not any(tok in doc_blob for tok in tokens):
            return False
    if skip != "school_safe" and f.get("school_safe"):
        if not c.get("tagged"):
            return False                      # unknown sensitivity: stay conservative for school audiences
        sens = c.get("sensitivity")
        if not isinstance(sens, str) or sens.strip().upper() != "NONE":
            return False
    if skip != "evergreen" and f.get("evergreen"):
        if (c.get("shelf_life") or "").upper() == "TIME_SENSITIVE":
            return False
    if skip != "is_varsity" and f.get("is_varsity"):
        if not c.get("is_varsity"):
            doc_blob = f"{_lc(c.get('document_title'))} {_lc(c.get('document_filename'))}"
            from backend.app.services.ingestion.deck_metadata import is_varsity_name
            if not is_varsity_name(doc_blob):
                return False
    if skip != "round_stage" and f.get("round_stage"):
        target_stg = str(f.get("round_stage")).lower().strip()
        c_stg = str(c.get("round_stage") or "").lower().strip()
        doc_blob = f"{_lc(c.get('document_title'))} {_lc(c.get('document_filename'))}"
        if target_stg in ("prelim", "prelims", "preliminary"):
            if not ("prelim" in c_stg or "prelim" in doc_blob):
                return False
        elif target_stg in ("final", "finals"):
            if not ("final" in c_stg or "final" in doc_blob):
                return False
        elif target_stg in ("warmup", "warm-up", "assembly"):
            if not ("warmup" in c_stg or "warm-up" in c_stg or "warmup" in doc_blob or "warm-up" in doc_blob):
                return False
    if skip != "play_mode" and f.get("play_mode"):
        target_mode = str(f.get("play_mode")).upper().strip()
        c_mode = str(c.get("play_mode") or "").upper().strip()
        if target_mode and target_mode not in (c_mode, str(c.get("round_type") or "").upper()):
            return False
    if skip != "star_marked" and f.get("star_marked"):
        if not c.get("star_marked"):
            return False
    if skip != "repeat_filter" and f.get("repeat_filter"):
        rf = f.get("repeat_filter")
        occ = c.get("occurrence_count", 1) or 1
        if rf == "unique_only" and occ > 1:
            return False
    if skip != "media" and f.get("audio_or_video"):
        has_aud_or_vid = bool(
            c.get("has_audio") or c.get("has_video") or
            c.get("question_audio") or c.get("answer_audio") or c.get("audio_refs") or
            c.get("question_videos") or c.get("answer_videos") or c.get("video_refs")
        )
        if not has_aud_or_vid:
            return False
    if skip != "year" and f.get("year"):
        try:
            target_yr = int(f.get("year"))
            c_yr = c.get("source_year")
            if c_yr and c_yr != target_yr:
                return False
        except (ValueError, TypeError):
            pass
    if skip != "city_name" and f.get("city_name"):
        target_city = str(f.get("city_name")).lower().strip()
        c_city = str(c.get("city_name") or "").lower().strip()
        doc_blob = f"{_lc(c.get('document_title'))} {_lc(c.get('document_filename'))}"
        if target_city not in c_city and target_city not in doc_blob:
            return False
    if skip != "india_international" and f.get("india_international"):
        target_geo = str(f.get("india_international")).upper()
        c_geo = (c.get("india_international") or "").upper()
        if c_geo and c_geo in (target_geo, "MIXED"):
            pass
        elif target_geo == "IN" and c_geo == "INTL":
            return False
        else:
            txt = (
                (c.get("question_text") or "") + " " +
                (c.get("answer") or "") + " " +
                (c.get("topic_l1") or "") + " " +
                (c.get("subtopic_l2") or "") + " " +
                " ".join(str(t) for t in (c.get("tags") or [])) + " " +
                (c.get("geo_region") or "")
            ).lower()
            has_in = any(m in txt for m in _IN_MARKERS)
            if target_geo == "IN" and not has_in:
                return False
            if target_geo == "INTL" and has_in:
                return False
    return True


# ------------------------------------------------------------------ difficulty (soft)
def difficulty_value(c: Candidate) -> Optional[float]:
    """0..1 or None when unrated. Multimodal questions are 'Unrated' by policy, so they stay neutral."""
    label = _lc(c.get("difficulty"))
    if label in ("", "unrated", "unknown"):
        return None
    s = c.get("difficulty_score")
    if isinstance(s, (int, float)):
        return float(s)
    return {"easy": 0.2, "medium": 0.5, "hard": 0.8}.get(label)


def _target_band(hard_bias: Optional[str]):
    t = _lc(hard_bias)
    if t == "spicy":
        t = "hard"
    return _BANDS.get(t)             # None for balanced / unset


def difficulty_penalty(c: Candidate, hard_bias: Optional[str]) -> float:
    """0 = fits the requested band. Up to 1.0 = far outside it. Unrated gets a small fixed nudge."""
    band = _target_band(hard_bias)
    if band is None:
        return 0.0
    v = difficulty_value(c)
    if v is None:
        return 0.1
    lo, hi = band
    gap = lo - v if v < lo else (v - hi if v >= hi else 0.0)
    return min(1.0, max(0.0, gap) / 0.35)


# ------------------------------------------------------------------ audience (soft)
def audience_score(c: Candidate, *, locality: Optional[str] = None, india_focused: Optional[bool] = None,
                   audience: Optional[str] = None, tone: Optional[Iterable[str]] = None) -> float:
    """Additive nudge on top of the BM25 score. Roughly -0.4 .. +1.8."""
    d = 0.0
    geo = (c.get("india_international") or "NA").upper()
    if geo in ("NA", ""):
        txt = ((c.get("question_text") or "") + " " + (c.get("answer") or "")).lower()
        geo = "IN" if any(m in txt for m in _IN_MARKERS) else "INTL"
    if india_focused is True:
        d += 0.5 if geo in ("IN", "MIXED") else (-0.4 if geo == "INTL" else 0.0)
    elif india_focused is False:
        d += 0.4 if geo == "INTL" else (-0.3 if geo == "IN" else 0.0)

    loc = _lc(locality)
    if loc and loc not in ("global", "international", "world"):
        city, region = _lc(c.get("city_name")), _lc(c.get("geo_region"))
        loc_aliases = {loc}
        if loc in ("bengaluru", "bangalore"):
            loc_aliases = {"bengaluru", "bangalore"}
        elif loc in ("mumbai", "bombay"):
            loc_aliases = {"mumbai", "bombay"}
        elif loc in ("chennai", "madras"):
            loc_aliases = {"chennai", "madras"}
        elif loc in ("kolkata", "calcutta"):
            loc_aliases = {"kolkata", "calcutta"}
        elif loc in ("delhi", "new delhi"):
            loc_aliases = {"delhi", "new delhi"}
        elif loc == "karnataka":
            loc_aliases = {"karnataka", "bengaluru", "bangalore", "mysore", "mysuru"}

        q_blob = (_lc(c.get("question_text")) + " " + _lc(c.get("answer")) + " " +
                  " ".join(str(kw).lower() for kw in c.get("keywords") or []) + " " + _lc(c.get("search_summary")))

        if city and any(a == city for a in loc_aliases):
            d += 0.9
        elif (region and any(a == region or a in region for a in loc_aliases)) or (city and any(a in city for a in loc_aliases)):
            d += 0.6
        elif any(a in q_blob for a in loc_aliases):
            d += 0.5

    aud = _lc(audience)
    if aud and aud != "general":
        primary = _lc(c.get("primary_audience"))
        suitability = [_lc(s) for s in (c.get("audience_suitability") or []) if isinstance(s, str)]
        if aud == "school":
            if any(s in suitability for s in ("middle_school", "high_school", "primary", "school")):
                d += 1.2
            elif primary in ("middle_school", "high_school", "primary", "school"):
                d += 0.8
            elif primary in ("corporate", "executive"):
                d -= 1.5
        elif primary == aud:
            d += 0.5

    words = [_lc(t).replace("-", " ") for t in (tone or []) if _lc(t)]
    if words:
        blob = " ".join([" ".join(c.get("keywords") or []), c.get("search_summary") or ""]).lower()
        d += min(0.6, 0.2 * sum(1 for w in words if w in blob))
    return d


def defaults_for_audience(audience: Optional[str], filters: Dict[str, Any], hard_bias: Optional[str]):
    """Fill only what the quizmaster left unset. Returns (filters, hard_bias)."""
    f = dict(filters or {})
    aud = _lc(audience)
    if aud == "school":
        f.setdefault("school_safe", True)
        f.setdefault("evergreen", True)
        hard_bias = hard_bias or "easy"
    elif aud in ("college", "corporate"):
        hard_bias = hard_bias or "medium"
    return f, hard_bias
