import { describe, expect, it } from 'vitest';
import { deriveQuestionReviewReason } from '../reviewReasons';
import { HistoricalQuestion } from '../types';

function makeQuestion(overrides: Partial<HistoricalQuestion> = {}): HistoricalQuestion {
  return {
    id: 'q-1',
    document_id: 'doc-1',
    question_text: 'Invented sample question text?',
    answer: 'Invented answer',
    topic: 'Science',
    difficulty: 'Medium',
    grade_min: 3,
    grade_max: 12,
    question_type: 'STANDARD_QA',
    image_refs: [],
    audio_refs: [],
    video_refs: [],
    created_at: '2026-12-31T00:00:00Z',
    ...overrides,
  };
}

describe('deriveQuestionReviewReason', () => {
  it('prefers concrete backend review_reasons and ignores generic fallback placeholder', () => {
    const q = makeQuestion({
      format_needs_review: true,
      review_reasons: ['There is no answer.'],
    });
    expect(deriveQuestionReviewReason(q)).toBe('There is no answer.');
  });

  it('returns "—" when only generic placeholder exists and no anomalies or untrusted tags exist', () => {
    const q = makeQuestion({
      format_needs_review: true,
      review_reasons: ['Held for a person to check against the slide.'],
      anomalies_json: [],
      topic: 'History',
      subtopic: 'Maritime',
      topic_paths: [{ l1: 'History', l2: 'Maritime', keywords: [], source: 'LLM' }],
    });
    expect(deriveQuestionReviewReason(q)).toBe('—');
  });

  it('reads untrusted round-name subtopic cleanly', () => {
    const q = makeQuestion({
      format_needs_review: false,
      topic: 'Arts',
      subtopic: 'Potpourri',
      topic_paths: [{ l1: 'Arts', l2: 'Potpourri', keywords: [], source: 'LLM' }],
    });
    expect(deriveQuestionReviewReason(q)).toBe(
      'Tagged with a round or format label instead of a subject topic.'
    );
  });

  it('returns "—" for draft tag rows whose hidden tag confidence is not on the list row', () => {
    const q = makeQuestion({
      format_needs_review: false,
      topic: 'History',
      subtopic: 'Railways',
      topic_paths: [{ l1: 'History', l2: 'Railways', keywords: [], source: 'LLM' }],
    });
    expect(deriveQuestionReviewReason(q)).toBe('—');
  });
});
