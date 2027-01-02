from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


HeldDeckStatus = Literal[
    "held",
    "shadow",
    "resolved_rerun",
    "resolved_fixed",
    "resolved_salvaged",
    "resolved_deleted",
    "archived",
    "deferred",
    "resolved_admitted",
]


class HeldDeckCandidateOut(BaseModel):
    id: str
    held_deck_id: str
    position: int = 0
    slide_range: Optional[str] = None
    question_text: str = ""
    answer_text: str = ""
    payload: Optional[Dict[str, Any]] = None
    fault_codes: List[str] = []
    salvageable: bool = True
    salvaged_question_id: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class HoldReason(BaseModel):
    """One rule that held the deck. `facts` holds the measured numbers and the limits, per rule (deck_gate._hold_facts)."""
    code: str
    text: str = ""
    facts: Dict[str, Any] = {}


class HeldDeckListItem(BaseModel):
    id: str
    filename: str
    source_sha256: str
    quarantine_r2_key: Optional[str] = None
    parser_version: str
    gate_version: str
    reason_code: str
    reason_text: str
    slide_count: int = 0
    candidate_count: int = 0
    status: str
    document_id: Optional[str] = None
    held_at: datetime
    resolved_at: Optional[datetime] = None
    resolved_by: Optional[str] = None
    resolution: Optional[str] = None
    reasons: List[HoldReason] = []
    last_rerun: Optional[Dict[str, Any]] = None

    model_config = ConfigDict(from_attributes=True)


class HeldDeckDetailResponse(HeldDeckListItem):
    candidates: List[HeldDeckCandidateOut] = []


class HeldDeckSalvageRequest(BaseModel):
    candidate_ids: List[str] = Field(..., min_length=1)
    reason: str = Field(..., min_length=1, max_length=1000)


class HeldDeckReasonRequest(BaseModel):
    """Body of Admit and Defer: why a person decided this."""
    reason: str = Field(..., min_length=1, max_length=1000)


class HeldDeckAdmitResponse(BaseModel):
    held_deck_id: str
    document_id: str
    status: str
    admitted_count: int
    already_in_bank: int = 0      # exact repeats of bank questions: linked to them, not added again
    needs_review_count: int = 0   # still in Needs Review (no answer, or no reliable topic)
    question_ids: List[str] = []


class HeldDeckSalvageResponse(BaseModel):
    held_deck_id: str
    document_id: str
    status: str
    salvaged_count: int
    question_ids: List[str]
    document_question_count: int
    held_candidate_count: int


class HeldDeckRerunDiffItem(BaseModel):
    bucket: Literal["now_clean", "still_failing", "newly_held", "newly_found", "changed_unmatched"]
    candidate_id: Optional[str] = None
    slide_range: Optional[str] = None
    question_text: str = ""
    answer_text: str = ""
    old_fault_codes: List[str] = []
    new_fault_codes: List[str] = []
    salvageable: bool = True


class HeldDeckRerunResponse(BaseModel):
    held_deck_id: str
    status: str
    parser_version: str
    now_clean: int
    still_failing: int
    newly_held: int
    changed_unmatched: int = 0
    newly_found: int = 0
    passes_gate: bool = False
    reason_code: str = ""
    reason_text: str = ""
    candidate_count: int = 0
    items: List[HeldDeckRerunDiffItem] = []


class HeldDeckDeleteResponse(BaseModel):
    id: str
    status: str
    quarantine_r2_key: Optional[str] = None
    resolved_at: Optional[datetime] = None
    resolved_by: Optional[str] = None
    resolution: Optional[str] = None


class NeedsReviewCountsResponse(BaseModel):
    questions_count: int
    held_decks_count: int
    deferred_decks_count: int = 0
