export interface Slide {
  id: string;
  document_id: string;
  slide_number: number;
  slide_type: string;
  title: string | null;
  extracted_text: string;
  speaker_notes?: string | null;
  has_images: boolean;
  image_paths: string[];
  created_at: string;
}

export interface DocumentItem {
  id: string;
  filename: string;
  title: string;
  year?: number | null;
  file_type: string;
  storage_path?: string;
  file_size_bytes: number;
  slide_count: number;
  question_count: number;
  held_candidate_count?: number | null;
  processing_status: 'PENDING' | 'PROCESSING' | 'COMPLETED' | 'HELD' | 'FAILED' | 'CANCELLED';
  processing_error?: string | null;
  uploaded_by_user_id?: string | null;
  uploaded_by_name?: string | null;
  uploaded_at: string;
}

export interface DocumentDetail extends DocumentItem {
  slides?: Slide[];
}

export interface SourceSeriesItem {
  key: string;
  label: string;
  document_ids: string[];
  deck_count: number;
  question_count: number;
  years: number[];
}

export interface SourceDeckItem {
  id: string;
  title: string;
  filename: string;
  series: string;
  series_key: string;
  year?: number | null;
  question_count: number;
  created_at?: string | null;
}

export interface SourceCatalog {
  series: SourceSeriesItem[];
  decks: SourceDeckItem[];
}

// The existing question a possible duplicate matched: what the review dialog needs to show both sides.
export interface DuplicateOfDetails {
  question_text?: string | null;
  answer?: string | null;
  options?: string[] | null;
  question_format?: string | null;
  format_payload?: unknown;
  question_images?: string[];
  answer_images?: string[];
  question_audio?: string[];
  question_videos?: string[];
  audio_transcript?: string | null;
  video_transcript?: string | null;
  document_title?: string | null;
}

export interface HistoricalQuestion {
  id: string;
  document_id: string;
  slide_id?: string | null;
  answer_slide_id?: string | null;
  question_text: string;
  answer: string;
  options?: string[] | null;
  explanation?: string | null;
  topic: string;
  subtopic?: string | null;
  topics?: string[];
  tags?: string[];
  difficulty: string;
  difficulty_score?: number;
  cognitive_level?: string;
  grade_min: number;
  grade_max: number;
  audience_suitability?: string[];
  question_hook?: string;
  curiosity_score?: number;
  temporal_nature?: string;
  occurrence_count?: number;
  provenance_decks?: { document_id: string; slide_id?: string }[];
  round_number?: number | null;
  content_hash?: string;
  question_type: string;
  source_year?: number | null;
  document_title?: string | null;
  document_filename?: string | null;
  review_reasons?: string[];
  slide_number?: number | null;
  duplicate_status?: string;
  duplicate_similarity?: number | null;
  duplicate_of_id?: string | null;
  duplicate_of_text?: string | null;
  duplicate_of_answer?: string | null;
  duplicate_of_details?: DuplicateOfDetails | null;
  image_refs?: string[];
  question_images?: string[];
  answer_images?: string[];
  visual_clues?: string | null;
  audio_refs?: string[];
  question_audio?: string[];
  answer_audio?: string[];
  video_refs?: string[];
  question_videos?: string[];
  question_video?: string[];
  answer_videos?: string[];
  audio_transcript?: string | null;
  video_transcript?: string | null;
  raw_media_refs?: string[];
  source_slide_range?: string | null;
  created_at: string;
  // v6 tags shown in the list row (everything else is behind "Edit tags")
  question_number?: number | null;
  question_label?: string | null;
  question_format?: string | null;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  format_data?: any;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  format_payload?: any;
  // format-aware ingestion: how the question is played, whether it is part of the live quiz, the deck's own topic label
  play_mode?: string | null;
  /** BUZZER | POTPOURRI: the round the question is from. Never a format. */
  round_type?: string | null;
  slot?: 'LIVE' | 'RESERVE' | 'EXAMPLE' | string;
  topic_label?: string | null;
  format_needs_review?: boolean;
  anomalies_json?: string[];
  guard_version?: string | null;
  star_marked?: boolean;
  topic_paths?: TopicPath[];
  repeated?: RepeatEntry[];
  repeated_count?: number;
}

/** One Theme > Subtopic > keywords path. A question can have several. */
export interface TopicPath {
  id?: string;
  position?: number;
  l1: string;
  l2?: string | null;
  keywords: string[];
  source?: string;
  is_custom?: boolean;
}

/** The "Repeated" tag: the same question found again in another quiz. */
export interface RepeatEntry {
  id: string;
  document_id: string;
  deck_title?: string | null;
  quiz_name?: string | null;
  round_number?: number | null;
  question_in_round?: number | null;
  question_number?: number | null;
  slide_range?: string | null;
  match_type?: string;
  label: string;
  found_at?: string | null;
}

export interface QuestionMeta {
  question_number?: number | null;
  round_number?: number | null;
  question_in_round?: number | null;
  question_label?: string;
  question_format?: string | null;
  round_type?: string | null;
  star_marked: boolean;
  answer_type?: string | null;
  media_type?: string | null;
  language?: string | null;
  quiz_name?: string | null;
  college_institution?: string | null;
  city_name?: string | null;
  round_stage?: string | null;
  deck_year?: number | null;
  primary_audience?: string | null;
  secondary_audience?: string | null;
  is_varsity: boolean;
  relevant_year?: number | null;
  geo_region?: string | null;
  india_international?: string | null;
  source_presentation?: string | null;
  manual_fields: string[];
}

export interface DeckMeta {
  document_id: string;
  quiz_name?: string | null;
  college?: string | null;
  city?: string | null;
  round_stage?: string | null;
  deck_date?: string | null;
  deck_year?: number | null;
  language?: string | null;
  primary_audience?: string | null;
  is_varsity: boolean;
  source_presentation?: string | null;
  parsed_ok?: boolean;
  manual_fields: string[];
  questions_updated?: number;
}

export interface QuestionDetail {
  tag_error?: string | null;
  id: string;
  question_text: string;
  answer: string;
  difficulty: string;
  difficulty_score?: number;
  document: { id: string; title?: string | null; filename?: string | null };
  source_slide_range?: string | null;
  question_images: string[];
  answer_images: string[];
  visual_clues?: string | null;
  explanation?: string | null;
  /** Notes written under the question's slides (explanations, sources). Read only. */
  slide_notes?: { slide_number: number; text: string }[];
  meta: QuestionMeta;
  deck: DeckMeta;
  topic_paths: TopicPath[];
  hashtags: string[];
  repeated: RepeatEntry[];
  topic: string;
  subtopic?: string | null;
}

export interface EditHistoryItem {
  id: string;
  field: string;
  old_value?: string | null;
  new_value?: string | null;
  kind: string;
  actor?: string | null;
  changed_at?: string | null;
}

export interface TaxonomyV6 {
  version: string;
  themes: { name: string; code: string; subtopics: { name: string; code: string; description: string }[] }[];
  custom: { l1: string; l2?: string | null; count: number }[];
  formats: string[];
  answer_types: string[];
  geographies: string[];
  audiences: string[];
}

export interface SharePointSyncStatus {
  id: string;
  site_id?: string | null;
  drive_id?: string | null;
  status: string;
  last_sync_at?: string | null;
  total_files_tracked: number;
  last_error?: string | null;
}

export interface SharePointFileItem {
  id: string;
  name: string;
  web_url?: string | null;
  file_size_bytes: number;
  sp_created_at?: string | null;
  last_modified_date_time?: string | null;
  imported_at?: string | null;
  blob_url?: string | null;
  sync_status: string;
  error_message?: string | null;
}

export interface SharePointSyncResponse {
  status: string;
  pages_processed: number;
  discovered_files_count: number;
  enqueued_jobs_count: number;
  deleted_files_count: number;
  enqueued_job_ids: string[];
  delta_token?: string | null;
}

export interface RequeueResponse {
  message: string;
  job_id: string;
}

export interface JobActionResponse {
  status: 'SUCCESS' | 'NO_JOBS_PENDING' | 'IDLE' | 'ERROR';
  job?: IngestionJobItem | null;
  processed?: boolean;
  error?: string;
}

export interface JobRetryResponse {
  message: string;
  job: IngestionJobItem;
}

export interface IngestionJobItem {
  id: string;
  source_type: string;
  source_file_id?: string | null;
  filename: string;
  blob_url?: string | null;
  status: string;
  current_step: string;
  retry_count: number;
  max_retries: number;
  error_message?: string | null;
  document_id?: string | null;
  created_at: string;
  updated_at?: string | null;
  completed_at?: string | null;
  step_summary?: {
    slides_count: number;
    media_count: number;
    media_cursor: number;
    questions_count: number;
    exact_duplicates: number;
  };
}

export interface TopicItem {
  topic: string;
  count: number;
}

export interface TopicSummary {
  topic: string;
  total_questions: number;
  difficulty_breakdown: Record<string, number>;
  subtopics: string[];
  grade_min: number | null;
  grade_max: number | null;
  sample_questions: { question_text: string; difficulty: string; answer: string }[];
}

export interface RetrievalSource {
  id: string;
  historical_question_id?: string | null;
  document_id?: string | null;
  slide_id?: string | null;
  document_title?: string | null;
  slide_number?: number | null;
  relevance_score: number;
  source_quote?: string | null;
  rationale?: string | null;
}

export interface ValidationDetailItem {
  passed: boolean;
  score?: number;
  reason?: string;
  level?: string;
  grade_range?: string;
  distractor_quality?: string;
  most_similar_question?: string;
}

export interface ValidationDetails {
  answer_consistency?: ValidationDetailItem;
  factual_grounding?: ValidationDetailItem;
  grade_suitability?: ValidationDetailItem;
  duplicate_risk?: ValidationDetailItem;
  internal_consistency?: ValidationDetailItem;
  difficulty_alignment?: ValidationDetailItem;
  source_provenance?: ValidationDetailItem;
}

export interface GeneratedQuestion {
  id: string;
  quiz_id: string;
  order_index: number;
  question_text: string;
  options?: string[] | null;
  answer: string;
  explanation?: string | null;
  difficulty: string;
  grade_min?: number;
  grade_max?: number;
  topic?: string;
  question_type: string;
  // present once the quiz API returns the format reading (see formatPayloads.ts for the shapes)
  question_format?: string | null;
  format_payload?: unknown;
  image_refs?: string[];
  question_images?: string[];
  answer_images?: string[];
  visual_clues?: string | null;
  audio_refs?: string[];
  question_audio?: string[];
  answer_audio?: string[];
  video_refs?: string[];
  question_video?: string[];
  raw_media_refs?: string[];
  validation_status: 'PASSED' | 'WARNING' | 'FAILED';
  validation_details?: ValidationDetails & { provenance?: { doc_title?: string | null } };
  duplicate_score: number;
  is_approved: boolean;
  occurrence_count?: number;
  is_varsity?: boolean;
  round_stage?: string;
  star_marked?: boolean;
  source_year?: number;
  document_title?: string | null;
  created_at: string;
  retrieval_sources: RetrievalSource[];
}

export type QuizFormat =
  | 'TOURNAMENT_PRELIMS'
  | 'STAGE_FINALS'
  | 'CLASSROOM_WARMUP'
  | 'THEMATIC_SPECIAL'
  | 'GENERAL_CHAMPIONSHIP';

export interface Quiz {
  id: string;
  title: string;
  topic: string;
  subtopic?: string | null;
  quiz_format?: QuizFormat | string;
  audience_type?: string;
  grades?: number[];
  age_range?: string | null;
  grade_min?: number | null;
  grade_max?: number | null;
  difficulty: string;
  difficulty_distribution?: Record<string, number>;
  question_count: number;
  question_types: string[];
  generation_mode: string;
  tags?: string[];
  personality?: string;
  style: string;
  raw_prompt?: string | null;
  status: string;
  created_by_user_id?: string | null;
  created_by_name?: string | null;
  last_modified_by_user_id?: string | null;
  last_modified_by_name?: string | null;
  last_modified_at?: string | null;
  created_at: string;
  updated_at: string;
  questions: GeneratedQuestion[];
}

export interface TagItem {
  tag: string;
  count: number;
  topics: string[];
  co_occurring_tags: string[];
}

export interface TagPreviewResponse {
  topic?: string | null;
  tags: string[];
  total_available: number;
  exact_matches_count: number;
  cross_topic_tag_matches_count: number;
  difficulty_breakdown: Record<string, number>;
  suggested_mode: 'HISTORICAL' | 'NEW';
  sample_questions: {
    id: string;
    question_text: string;
    answer: string;
    difficulty: string;
    topic: string;
    tags: string[];
  }[];
}

export interface DashboardStats {
  years_of_knowledge?: number;
  total_documents: number;
  total_slides: number;
  total_questions: number;
  trusted_questions?: number;
  total_topics: number;
  total_quizzes: number;
  recent_documents: {
    id: string;
    title: string;
    filename: string;
    slide_count: number;
    question_count: number;
    created_at: string;
    status: string;
  }[];
  recent_quizzes: {
    id: string;
    title: string;
    topic: string;
    question_count: number;
    difficulty: string;
    grade_range: string;
    created_at: string;
  }[];
  top_topics: {
    topic: string;
    count: number;
  }[];
}

// Mirrors backend's deduplicator.build_duplicate_report(): what got dropped as a repeat, what
// got kept for review, and the extracted/saved/dropped reconciliation so the numbers add up.
export interface UploadDuplicateReport {
  deck_title: string;
  reconciliation: { extracted: number; saved: number; dropped: number };
  already_in_library: { already_in_deck_title: string | null; question_number: number | null }[];
  repeated_in_this_deck: number;
  possible_duplicates_kept: { question_text: string; similarity: number | null; matched_id: string | null }[];
  skipped_media_slides: number[];
  /** Slides that became neither a question nor an answer. Missing on reports made before this was added. */
  unused_slides?: { slide: number; text: string; looks_like_question: boolean }[];
  /** "Answer" slides counted against questions. Null for PDFs and old uploads. */
  deck_check?: {
    answer_slides: number;
    answer_slides_without_question: number[];
    questions: number;
    questions_without_answer: number;
    held: number;
    held_near: number;
    whole_deck_held: boolean;
    copies_dropped: number;
    copy_slides: string[];
  } | null;
  missing_media?: { question_text: string; files: string[] }[];
  weak_topics?: { question_text: string; topic: string | null }[];
  provenance_warnings: string[];
}

export interface IngestionStatus {
  document_id: string;
  status: string;
  progress_percentage: number;
  current_step: string;
  slides_processed: number;
  questions_extracted: number;
  questions_saved?: number | null;   // stored and searchable while AI tagging is still running
  duplicate_report?: UploadDuplicateReport | null;
  error?: string | null;
  detail?: string | null;
  events?: { ts: number; msg: string }[] | null;
  memory_mb?: number | null;
  peak_memory_mb?: number | null;
  memory_limit_mb?: number | null;
}

// ---------------------------------------------------------------- QShala tagging
// Mirrors backend/app/models/qshala_tag.py (QshalaTag). One row per tagging run.
// `source` is RULE | LLM | NEIGHBOUR | HUMAN; `status` is draft | confirmed | superseded.
export interface QshalaTag {
  id: string;
  question_id: string;
  source: 'RULE' | 'LLM' | 'NEIGHBOUR' | 'HUMAN';
  status: 'draft' | 'confirmed' | 'superseded';
  model_version: string | null;
  taxonomy_version: string;

  topic_l1: string | null;
  subtopic_l2: string | null;
  keywords_l3: string[];
  secondary_l2: string[];
  entity_type: string | null;
  city_name: string | null;
  geo_region: string | null;
  india_international: 'IN' | 'INTL' | 'MIXED' | null;
  shelf_life: 'EVERGREEN' | 'REVIEW_YEARLY' | 'TIME_SENSITIVE' | null;
  sensitivity: 'NONE' | 'POLITICAL' | 'MATURE_REFERENCE' | null;
  fit: 'good' | 'weak' | 'none' | null;
  search_summary: string | null;

  confidence: number | null;
  verified_by: string | null;
  verified_at: string | null;
  verification_notes: string | null;
  fact_check_url: string | null;

  tokens_in: number | null;
  tokens_out: number | null;
  thinking_tokens: number | null;
  latency_ms: number | null;
  created_at: string | null;
}

export interface QshalaTagHistory {
  current: QshalaTag | null;
  history: QshalaTag[];
  changes: {
    id: string;
    change_type: 'PROMOTE' | 'SUPERSEDE' | 'HUMAN_OVERRIDE' | 'ROLLBACK';
    actor: string | null;
    reason: string | null;
    from_tag_id: string | null;
    to_tag_id: string | null;
    changed_at: string | null;
  }[];
}

export interface QshalaHumanTagInput {
  subtopic_l2: string;
  secondary_l2?: string[];
  keywords_l3?: string[];
  entity_type?: string;
  india_international?: 'IN' | 'INTL' | 'MIXED';
  city_name?: string;
  geo_region?: string;
  shelf_life?: 'EVERGREEN' | 'REVIEW_YEARLY' | 'TIME_SENSITIVE';
  sensitivity?: 'NONE' | 'POLITICAL' | 'MATURE_REFERENCE';
  fit?: 'good' | 'weak' | 'none';
  search_summary?: string;
  fact_check_url?: string;
  actor: string;
  notes?: string;
}

export interface QshalaTaxonomyDomain {
  l1: string;
  subtopics: {
    l2: string;
    description: string;
  }[];
}

export interface QshalaTaxonomy {
  version: string;
  domains: QshalaTaxonomyDomain[];
  l2_to_l1: Record<string, string>;
  l2_descriptions: Record<string, string>;
}

export interface QshalaSearchResponse {
  total: number;
  items: {
    question: {
      id: string;
      question_text: string;
      answer: string;
      document_id?: string;
    };
    tag: QshalaTag;
  }[];
}

export interface BatchFileRegisterItem {
  client_item_id: string;
  filename: string;
  size_bytes: number;
}

export interface BatchRegisterPayload {
  files: BatchFileRegisterItem[];
  client_id?: string;
}

export interface RejectedDuplicateItem {
  filename: string;
  existing_document_id: string | null;
  existing_title: string | null;
}

export interface BatchRegisterResponse {
  batch_id: string;
  rejected_duplicates?: RejectedDuplicateItem[];
}

export interface ActiveBatchResponse {
  batch_id: string | null;
}

export interface BatchTotals {
  total: number;
  completed: number;
  held?: number;
  processing: number;
  queued: number;
  waiting: number;
  failed: number;
  cancelled: number;
}

export type BatchItemPhase =
  | 'WAITING'
  | 'UPLOADING'
  | 'QUEUED'
  | 'PROCESSING'
  | 'COMPLETED'
  | 'HELD'
  | 'FAILED'
  | 'CANCELLED';

export interface BatchItemStatus {
  client_item_id: string;
  filename: string;
  status: 'WAITING' | 'QUEUED' | 'PROCESSING' | 'COMPLETED' | 'HELD' | 'FAILED' | 'CANCELLED' | 'CANCELLING';
  document_id: string | null;
  job_id: string | null;
  queue_position: number | null;
  slides: number;
  questions: number;
  step: string | null;
  percentage: number;
  error: string | null;
  size_bytes: number;
}

export interface BatchStatusResponse {
  batch_id: string;
  created_at: string | null;
  totals: BatchTotals;
  items: BatchItemStatus[];
}

export interface CancelPendingResponse {
  batch_id: string;
  cancelled_count: number;
}

export interface BatchLocalItem {
  clientItemId: string;
  file?: File;
  filename: string;
  size: number;
  phase: BatchItemPhase;
  docId?: string | null;
  jobId?: string | null;
  queuePosition?: number | null;
  slides?: number;
  questions?: number;
  savedQuestions?: number;   // already searchable while AI tagging is still running
  step?: string | null;
  percentage: number;
  error?: string | null;
  isDuplicate?: boolean;
}

export interface SpNotImportedFile {
  id: string;
  drive_id: string;
  name: string;
  folder_id?: string | null;
  folder_path: string;
  size: number;
  last_modified: string | null;
  root?: string | null;
  bucket?: 'likely' | 'other' | 'excluded';
}

export interface SpBuckets {
  likely: number;
  other: number;
  excluded: number;
}

export interface SpIndexState {
  last_full_at: string | null;
  status: string;
  items_indexed: number;
}

export interface SpIndexStepResponse {
  status: string;
  items_indexed: number;
  finished: boolean;
  last_full_at: string | null;
}

export interface SpNotImportedResponse {
  count: number;
  total: number;
  files: SpNotImportedFile[];
  buckets: SpBuckets;
  index: SpIndexState;
}

export interface SpHideFolderResponse {
  success: boolean;
  folder_id: string;
  message?: string;
}

// ---- SharePoint selective importer ----
export type SpItemStatus = 'NEW' | 'CHANGED' | 'RETRY' | 'ALREADY_IMPORTED' | 'IN_PROGRESS' | 'POSSIBLE_DUPLICATE' | 'HELD';
export interface SpConfig {
  configured: boolean;
  has_credentials: boolean;
  has_site: boolean;
  has_drive: boolean;
  root_folder?: string | null;
  root_folders?: string[] | null;
  is_custom_folders?: boolean;
  allowed_folders_count?: number;
  admin_configured?: boolean;
  max_file_mb: number;
  supported_extensions: string[];
}
export interface SpDrive { id: string; name?: string | null; web_url?: string | null }
export interface SpFolder {
  id: string;
  name: string | null;
  child_count?: number | null;
  is_root?: boolean;
  imported_count?: number | null;
  not_imported_count?: number | null;
}
export interface SpBrowseFile { id: string; name: string; size: number; status: SpItemStatus; modified?: string | null; match_document_id?: string | null }
export interface SpBrowse { drive_id: string; folder_id?: string | null; next_url?: string | null; other_files_hidden: number; folders: SpFolder[]; files: SpBrowseFile[] }
export interface SpFilters { name_contains?: string; folder_contains?: string; modified_after?: string; modified_before?: string }
export interface SpSelection {
  drive_id: string;
  items: { id: string; kind: 'file' | 'folder' }[];
  recursive?: boolean;
  filters?: SpFilters;
  include_possible_duplicates?: boolean;
  exclude_ids?: string[];
}
export interface SpPlanFile { id: string; name: string; size: number; folder_path: string; modified?: string | null; status: SpItemStatus; will_import: boolean; match_document_id?: string | null }
export interface SpPlan { total_found: number; truncated: boolean; counts: Record<string, number>; to_import: number; bytes_to_import: number; files: SpPlanFile[]; batch_capped?: boolean; leftover?: number; message?: string | null }
export interface SpStage { batch_id: string; selected: number; counts: Record<string, number>; truncated: boolean; bytes: number; batch_capped?: boolean; leftover?: number; message?: string | null }
export interface SpTransfer { queued: number; skipped_duplicate: number; failed: number; job_ids: string[]; remaining: number }
export interface SpImportStatus {
  batch_id?: string | null;
  counts: Record<string, number>;
  remaining: number;
  failed: { id: string; name: string; error?: string | null }[];
  skipped_duplicates: { id: string; name: string; message?: string | null; match_document_id?: string | null }[];
}

export interface SpAdminVerifyResponse {
  success: boolean;
  token: string;
  expires_in: number;
}

export interface SpAdminFolder {
  id: string;
  drive_id: string;
  folder_id: string;
  folder_name: string;
  folder_path: string;
  display_name?: string | null;
  is_active: boolean;
  added_by?: string;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface SpAdminBrowseFolder {
  id: string;
  name: string | null;
  path: string;
  child_count?: number | null;
  is_allowed: boolean;
  is_inherited?: boolean;
  inherited_from?: string | null;
  allowed_id?: string | null;
  display_name?: string | null;
}

export interface SpAdminBrowseFile {
  id: string;
  name: string | null;
  size: number;
  modified?: string | null;
}

export interface SpAdminBrowse {
  drive_id: string;
  folder_id?: string | null;
  next_url?: string | null;
  folders: SpAdminBrowseFolder[];
  files: SpAdminBrowseFile[];
}

export interface SpAdminSearchFile {
  id: string;
  name: string;
  size: number;
  modified?: string | null;
  parent_folder_id?: string | null;
  parent_folder_path?: string;
  parent_folder_name?: string;
  parent_is_allowed?: boolean;
}

export interface SpAdminSearchResult {
  drive_id: string;
  query: string;
  total_results: number;
  folders: SpAdminBrowseFolder[];
  files: SpAdminSearchFile[];
}

// ---- Custom PPT Templates ----
export interface CustomPptTemplate {
  id: string;
  name: string;
  category: 'qshala_school' | 'zvq';
  description?: string | null;
  aspect_ratio: string;
  slide_width_in?: number | null;
  slide_height_in?: number | null;
  title_font?: string | null;
  title_size_pt?: number | null;
  title_color_hex?: string | null;
  body_font?: string | null;
  body_size_pt?: number | null;
  body_color_hex?: string | null;
  header_font?: string | null;
  header_size_pt?: number | null;
  header_color_hex?: string | null;
  has_preview?: boolean;
  files_ok?: boolean;
  file_size_bytes?: number | null;
  layout_metadata?: {
    layouts?: {
      cover_layout?: string | null;
      question_layout?: string | null;
      divider_layout?: string | null;
      answer_layout?: string | null;
      geometry?: {
        question_box?: { left: number; top: number; width: number; height: number };
        media_box?: { left: number; top: number; width: number; height: number };
        answer_box?: { left: number; top: number; width: number; height: number };
      };
    };
    backgrounds?: Record<string, string>;
    theme?: {
      theme_name?: string;
      name?: string;
      color_scheme?: Record<string, string>;
      fonts?: { major?: string; minor?: string };
      typeface_scheme?: { major?: string; minor?: string };
    };
    theme_fonts?: { major?: string; minor?: string };
  } | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export const cleanSteps = [
  'Uploading',
  'Pre-parser',
  'Extracting slides',
  'Identifying questions',
  'Indexing knowledge',
  'Ready',
] as const;

export function getActiveStageIndex(percentage: number, stepText?: string): number {
  if (percentage >= 100) return 5;
  const s = (stepText || '').toLowerCase();
  if (
    s.includes('upload') ||
    s.includes('download') ||
    s.includes('queued') ||
    s.includes('transferring') ||
    s.includes('waiting')
  ) {
    return 0;
  }
  if (s.includes('pre-parser') || s.includes('preparser') || s.includes('1. pre-parser')) {
    return 1;
  }
  if (
    s.includes('extract') ||
    s.includes('slide') ||
    s.includes('visual asset') ||
    s.includes('ocr') ||
    s.includes('2.')
  ) {
    return 2;
  }
  if (
    s.includes('detect') ||
    s.includes('question') ||
    s.includes('pattern') ||
    s.includes('answer') ||
    s.includes('3.') ||
    s.includes('4.')
  ) {
    return 3;
  }
  if (
    s.includes('tag') ||
    s.includes('embed') ||
    s.includes('vector') ||
    s.includes('dedup') ||
    s.includes('multimodal') ||
    s.includes('inspection') ||
    s.includes('5.') ||
    s.includes('6.') ||
    s.includes('7.') ||
    s.includes('8.')
  ) {
    return 4;
  }
  if (s.includes('storing') || s.includes('ready') || s.includes('complet') || s.includes('held')) {
    return 5;
  }
  return Math.min(5, Math.floor((Math.max(0, percentage) / 100) * 6));
}

// GET /questions/anomalies/summary (backend/app/services/ingestion/anomaly_scan.py)
export interface AnomalyCode {
  code: string;
  severity: 'HIGH' | 'MEDIUM' | 'LOW';
  count: number;
  examples: { id: string; text: string; detail: string }[];
}
export interface AnomalySummary {
  total: number;
  rows_with_anomalies: number;
  rows_with_high: number;
  codes: AnomalyCode[];
  top_documents: { document_id: string; title: string; anomalies: number; high: number }[];
}

// ---------------------------------------------------------------- Cost Ledger
export interface CostLineItem {
  key: string;
  label: string;
  inr: number;
  approx?: boolean;
}

export interface CostsSimpleResponse {
  period: string;
  gemini: number;
  database: number;
  storage: number;
  compute: number;
  other: number;
  total: number;
  total_inr: number;
  currency: string;
  lines: CostLineItem[];
  approx?: boolean;
  last_refresh_at?: string | null;
  fx_stale?: boolean;
  price_notice?: string | null;
}

export interface GeminiStageBreakdown {
  vision: number;
  tagging: number;
  embedding: number;
  total: number;
}

export interface GeminiQuizBreakdown {
  intent: number;
  curator: number;
  interpreter: number;
  total: number;
}

export interface CostPeriodSummary {
  headline_inr: number;
  measured_inr: number;
  billed_inr: number;
  gap_inr: number;
  categories: Record<string, { headline_inr: number; measured_inr: number; billed_inr: number }>;
  gemini_breakdown: {
    ingestion: GeminiStageBreakdown;
    quiz: GeminiQuizBreakdown;
    other: number;
    total: number;
  };
  sources: {
    measured: number;
    accrued: number;
    billed: number;
    estimated: number;
  };
}

export interface CostsSummaryResponse {
  period?: string;
  current_month?: CostPeriodSummary;
  last_month?: CostPeriodSummary;
  all_time?: CostPeriodSummary;
  periods?: {
    current_month: CostPeriodSummary;
    last_month: CostPeriodSummary;
    all_time: CostPeriodSummary;
  };
  approx?: boolean;
  last_refresh_at?: string | null;
  fx_rate?: number;
  fx_source?: string;
  fx_stale?: boolean;
}

export interface DocumentsCostResponse {
  total: number;
  items?: DocumentCostItem[];
  documents?: DocumentCostItem[];
  limit?: number;
  offset?: number;
}

export interface DocumentCostItem {
  document_id: string;
  filename: string;
  title?: string | null;
  total_inr: number;
  inr_per_question?: number;
  cost_per_question_inr?: number;
  question_count: number;
  vision_inr: number;
  tagging_inr: number;
  embedding_inr?: number;
  embed_inr?: number;
  job_compute_inr: number;
  r2_inr: number;
  has_estimated?: boolean;
  created_at?: string | null;
  first_seen?: string | null;
}

export interface CostRefreshStatusResponse {
  last_refresh_at: string | null;
  finished_at?: string | null;
  fx_rate?: number;
  fx_source?: string;
  fx_stale: boolean;
  active_rate_card_version: number;
  proposed_rate_card_version?: number | null;
  price_notice?: string | null;
  status: string;
}

export interface NeedsReviewCounts {
  questions_count: number;
  held_decks_count: number;
  deferred_decks_count?: number;
}

export type HeldDeckStatus =
  | 'held'
  | 'shadow'
  | 'resolved_rerun'
  | 'resolved_fixed'
  | 'resolved_salvaged'
  | 'resolved_deleted'
  | 'archived' | 'deferred' | 'resolved_admitted';

export interface HeldDeckCandidate {
  id: string;
  held_deck_id: string;
  position: number;
  slide_range?: string | null;
  question_text: string;
  answer_text: string;
  payload?: Record<string, unknown> | null;
  fault_codes: string[];
  salvageable: boolean;
  salvaged_question_id?: string | null;
}

export interface HeldDeckItem {
  id: string;
  filename: string;
  source_sha256: string;
  quarantine_r2_key?: string | null;
  parser_version: string;
  gate_version: string;
  reason_code: string;
  reason_text: string;
  slide_count: number;
  candidate_count: number;
  status: HeldDeckStatus | string;
  document_id?: string | null;
  held_at: string;
  resolved_at?: string | null;
  resolved_by?: string | null;
  resolution?: string | null;
  reasons?: HoldReason[];
  last_rerun?: HeldDeckLastRerun | null;
}

/** One rule that held the deck, with the numbers it measured and the limits (backend: deck_gate._hold_facts). */
export interface HoldReason {
  code: string;
  text: string;
  facts: Record<string, number | string | string[] | undefined>;
}

export interface HeldDeckLastRerun {
  at: string;
  parser_version: string;
  passes_gate: boolean;
  now_clean: number;
  still_failing: number;
  newly_held: number;
  newly_found: number;
  changed_unmatched: number;
}

export interface HeldDeckAdmitResponse {
  held_deck_id: string;
  document_id: string;
  status: string;
  admitted_count: number;
  already_in_bank: number;
  needs_review_count: number;
  question_ids: string[];
}

export interface HeldDeckDetail extends HeldDeckItem {
  candidates: HeldDeckCandidate[];
}

export interface HeldDeckRerunDiffItem {
  bucket: 'now_clean' | 'still_failing' | 'newly_held' | 'newly_found' | 'changed_unmatched';
  candidate_id?: string | null;
  slide_range?: string | null;
  question_text: string;
  answer_text: string;
  old_fault_codes: string[];
  new_fault_codes: string[];
  salvageable: boolean;
}

export interface HeldDeckRerunResponse {
  held_deck_id: string;
  status: string;
  parser_version: string;
  now_clean: number;
  still_failing: number;
  newly_held: number;
  changed_unmatched: number;
  newly_found: number;
  passes_gate: boolean;
  reason_code: string;
  reason_text: string;
  candidate_count: number;
  items: HeldDeckRerunDiffItem[];
}

export interface HeldDeckSalvageResponse {
  held_deck_id: string;
  document_id: string;
  status: string;
  salvaged_count: number;
  question_ids: string[];
  document_question_count: number;
  held_candidate_count: number;
}

export interface HeldDeckDeleteResponse {
  id: string;
  status: string;
  quarantine_r2_key?: string | null;
  resolved_at?: string | null;
  resolved_by?: string | null;
  resolution?: string | null;
}

