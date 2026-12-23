from datetime import datetime
from typing import List, Optional, Dict, Any
from pydantic import BaseModel, Field, ConfigDict, computed_field, field_validator

class QuizGenerateRequest(BaseModel):
    topic: str = Field(..., min_length=1, max_length=100, example="Australian History")
    subtopic: Optional[str] = None
    quiz_format: Optional[str] = Field(default="TOURNAMENT_PRELIMS", example="TOURNAMENT_PRELIMS")  # TOURNAMENT_PRELIMS, STAGE_FINALS, CLASSROOM_WARMUP, THEMATIC_SPECIAL, GENERAL_CHAMPIONSHIP
    audience_type: Optional[str] = Field(default=None, example="general")
    grades: Optional[List[int]] = Field(default=None)
    age_range: Optional[str] = None
    grade_min: Optional[int] = Field(default=None, ge=1, le=12)
    grade_max: Optional[int] = Field(default=None, ge=1, le=12)
    difficulty: Optional[str] = Field(default="Balanced", example="Balanced")
    difficulty_distribution: Optional[Dict[str, int]] = Field(
        default_factory=lambda: {"easy": 3, "medium": 5, "hard": 2}
    )
    question_count: int = Field(default=10, ge=1, le=50)
    question_types: List[str] = Field(default=["SLIDE_QA"])
    generation_mode: str = Field(default="NEW", example="NEW")  # NEW, REMIX, HISTORICAL, SIMILAR
    tags: Optional[List[str]] = Field(default=None, description="Focus concept tags")
    tag_match_mode: str = Field(default="ANY", description="ANY or ALL")
    personality: Optional[str] = Field(default=None, max_length=50, description="Optional host persona")
    style: str = Field(default="QSHALA_HISTORICAL")
    raw_prompt: Optional[str] = Field(default=None, max_length=4000)

    @field_validator("topic")
    @classmethod
    def _topic_not_blank(cls, v: str) -> str:
        v = (v or "").replace(chr(0), "").strip()
        if not v:
            raise ValueError("Topic cannot be empty")
        return v

class RetrievalSourceResponse(BaseModel):
    id: str
    historical_question_id: Optional[str] = None
    document_id: Optional[str] = None
    slide_id: Optional[str] = None
    document_title: Optional[str] = None
    slide_number: Optional[int] = None
    relevance_score: float = 1.0
    source_quote: Optional[str] = None
    rationale: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)

class GeneratedQuestionResponse(BaseModel):
    id: str
    quiz_id: str
    order_index: int
    question_text: str
    options: Optional[List[str]] = None
    answer: str
    explanation: Optional[str] = None
    difficulty: Optional[str] = "Balanced"
    grade_min: Optional[int] = None
    grade_max: Optional[int] = None
    topic: Optional[str] = None
    question_type: Optional[str] = "MULTIPLE_CHOICE"
    format_payload: Optional[Dict[str, Any]] = None
    image_refs: List[str] = []
    question_images: List[str] = []
    answer_images: List[str] = []
    audio_refs: List[str] = []
    question_audio: List[str] = []
    answer_audio: List[str] = []
    video_refs: List[str] = []
    question_video: List[str] = []
    answer_videos: List[str] = []
    raw_media_refs: List[str] = []
    visual_clues: Optional[str] = None
    validation_status: Optional[str] = "APPROVED"
    validation_details: Optional[Dict[str, Any]] = None
    duplicate_score: Optional[float] = 0.0
    is_approved: bool = True
    created_at: datetime
    retrieval_sources: List[RetrievalSourceResponse] = []
    model_config = ConfigDict(from_attributes=True)

    @computed_field
    @property
    def source_year(self) -> Optional[int]:
        if isinstance(self.validation_details, dict):
            prov = self.validation_details.get("provenance")
            if isinstance(prov, dict) and prov.get("source_year") is not None:
                try:
                    return int(prov["source_year"])
                except (TypeError, ValueError):
                    return None
        return None

    @computed_field
    @property
    def question_format(self) -> Optional[str]:
        """The format the question was read as (from its payload), else the older question_type."""
        p = self.format_payload
        return (p.get("type") if isinstance(p, dict) else None) or self.question_type

    @computed_field
    @property
    def occurrence_count(self) -> Optional[int]:
        if isinstance(self.validation_details, dict):
            prov = self.validation_details.get("provenance")
            if isinstance(prov, dict):
                return prov.get("occurrence_count")
        return None

    @computed_field
    @property
    def is_varsity(self) -> Optional[bool]:
        if isinstance(self.validation_details, dict):
            prov = self.validation_details.get("provenance")
            if isinstance(prov, dict):
                return prov.get("is_varsity")
        return None

    @computed_field
    @property
    def round_stage(self) -> Optional[str]:
        if isinstance(self.validation_details, dict):
            prov = self.validation_details.get("provenance")
            if isinstance(prov, dict):
                return prov.get("round_stage")
        return None

    @computed_field
    @property
    def star_marked(self) -> Optional[bool]:
        if isinstance(self.validation_details, dict):
            prov = self.validation_details.get("provenance")
            if isinstance(prov, dict):
                return prov.get("star_marked")
        return None

    @computed_field
    @property
    def document_title(self) -> Optional[str]:
        for src in self.retrieval_sources or []:
            if src.document_title:
                return src.document_title
        if isinstance(self.validation_details, dict):
            prov = self.validation_details.get("provenance")
            if isinstance(prov, dict) and prov.get("doc_title"):
                return str(prov.get("doc_title"))
        return None

class GeneratedQuestionUpdate(BaseModel):
    question_text: Optional[str] = None
    options: Optional[List[str]] = None
    answer: Optional[str] = None
    explanation: Optional[str] = None
    difficulty: Optional[str] = None
    grade_min: Optional[int] = None
    grade_max: Optional[int] = None
    image_refs: Optional[List[str]] = None
    question_images: Optional[List[str]] = None
    answer_images: Optional[List[str]] = None
    audio_refs: Optional[List[str]] = None
    question_audio: Optional[List[str]] = None
    answer_audio: Optional[List[str]] = None
    visual_clues: Optional[str] = None
    is_approved: Optional[bool] = None
    order_index: Optional[int] = None

class QuestionActionRequest(BaseModel):
    action: str  # "regenerate", "make_easier", "make_harder", "generate_similar"
    custom_instruction: Optional[str] = None

class QuizRenameRequest(BaseModel):
    title: str

class QuizResponse(BaseModel):
    id: str
    title: str
    topic: str
    subtopic: Optional[str] = None
    quiz_format: Optional[str] = "TOURNAMENT_PRELIMS"
    audience_type: Optional[str] = None
    grades: Optional[List[int]] = None
    age_range: Optional[str] = None
    grade_min: Optional[int] = None
    grade_max: Optional[int] = None
    difficulty: Optional[str] = "Balanced"
    difficulty_distribution: Optional[Dict[str, int]] = None
    question_count: int
    question_types: Optional[List[str]] = []
    generation_mode: Optional[str] = "NEW"
    tags: Optional[List[str]] = []
    personality: Optional[str] = None
    style: Optional[str] = "QSHALA_HISTORICAL"
    raw_prompt: Optional[str] = None
    status: Optional[str] = "COMPLETED"
    created_by_user_id: Optional[str] = None
    created_by_name: Optional[str] = None
    last_modified_by_user_id: Optional[str] = None
    last_modified_by_name: Optional[str] = None
    last_modified_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime
    questions: List[GeneratedQuestionResponse] = []
    model_config = ConfigDict(from_attributes=True)

class ExportRequest(BaseModel):
    format: str = "json"  # json, csv, printable_html
