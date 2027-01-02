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

    model_config = ConfigDict(from_attributes=True)


class HeldDeckDetailResponse(HeldDeckListItem):
    candidates: List[HeldDeckCandidateOut] = []


class HeldDeckSalvageRequest(BaseModel):
    candidate_ids: List[str] = Field(..., min_length=1)
    reason: str = Field(..., min_length=1, max_length=1000)


class HeldDeckSalvageResponse(BaseModel):
    held_deck_id: str
    document_id: str
    status: str
    salvaged_count: int
    question_ids: List[str]
    document_question_count: int
    held_candidate_count: int


class HeldDeckRerunDiffItem(BaseModel):
    bucket: Literal["now_clean", "still_failing", "newly_held", "changed_unmatched"]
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
