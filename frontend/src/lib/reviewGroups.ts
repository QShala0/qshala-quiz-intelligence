// Needs Review rows sorted by what is wrong, so ten questions with the same fault are one decision.
import { CODE_TO_REASON, deriveQuestionReviewReason } from './reviewReasons';
import { HistoricalQuestion } from './types';

/** quick: the system is probably right, accept it. look: a person has to see the slide. later: skipped. */
export type Effort = 'quick' | 'look' | 'later';

export interface ReviewGroupInfo {
  id: string;
  title: string;
  effort: Effort;
  codes: string[];
}

// In the order they are shown.
const GROUPS: ReviewGroupInfo[] = [
  { id: 'topic', title: 'Topic looks right, but the system was not sure', effort: 'quick', codes: [] },
  { id: 'not-quiz', title: 'Probably not a quiz question', effort: 'look', codes: ['INSTRUCTION_SLIDE', 'COLLATERAL_SLIDE', 'PDF_GARBLED_OR_NON_QUESTION', 'PROMO_SLIDE'] },
  { id: 'repeated', title: 'Stored more than once from the same deck', effort: 'look', codes: ['REPEATED_IN_DECK'] },
  { id: 'no-topic', title: 'No real topic yet', effort: 'look', codes: ['TOPIC_IS_FORMAT_LABEL'] },
  { id: 'format', title: 'May display wrongly', effort: 'look', codes: ['LEGACY_CONNECT_4', 'PAYLOAD_NO_EXTRACTION', 'FORMAT_PAYLOAD_MISMATCH', 'EXTRACTION_NEEDS_REVIEW'] },
  { id: 'steps', title: 'Clues, order or steps are incomplete', effort: 'look', codes: ['ARRANGE_ORDER_INCOMPLETE', 'THREE_CLUE_INCOMPLETE', 'THREE_CLUE_PLACEHOLDER', 'IMAGE_REVEAL_NO_STEPS'] },
  { id: 'merged', title: 'Several questions may be joined together', effort: 'look', codes: ['SLIDES_MERGED', 'THREE_CLUE_TOO_MANY'] },
  { id: 'media', title: 'A picture or clip is missing', effort: 'look', codes: ['IMAGE_FORMAT_NO_IMAGES', 'MEDIA_CUE_NO_MEDIA', 'UNSUPPORTED_MEDIA_EXTENSION', 'EMPTY_MEDIA_AFTER_LOGO_STRIP', 'STUB_QUESTION_TEXT'] },
  { id: 'cut-off', title: 'The text looks cut off', effort: 'look', codes: ['TRUNCATED_TEXT', 'TRUNCATED_MID_PHRASE', 'TEXT_EMPTY'] },
  { id: 'gives-away', title: 'The question gives the answer away', effort: 'look', codes: ['ANSWER_LABEL_IN_QUESTION', 'ANSWER_EQUALS_SLICE_OF_QT', 'ANSWER_ECHO_IN_CONNECT'] },
  { id: 'choices', title: 'The choices do not match the answer', effort: 'look', codes: ['MCQ_ANSWER_MISMATCH'] },
  { id: 'odd-answer', title: 'The answer does not look right', effort: 'look', codes: ['ANSWER_PLACEHOLDER', 'ANSWER_SEE_MEDIA', 'ANSWER_FURNITURE', 'ANSWER_TOO_SHORT', 'ANSWER_EQUALS_QUESTION', 'ANSWER_IS_QUESTION', 'SUSPECT_PAIRING', 'NO_ANSWER_SLIDE'] },
  { id: 'no-answer', title: 'No answer was found', effort: 'look', codes: ['ANSWER_EMPTY'] },
  { id: 'check', title: 'Check against the slide', effort: 'look', codes: [] },
  { id: 'skipped', title: 'Skipped, for later', effort: 'later', codes: [] },
];
const BY_ID = new Map(GROUPS.map((g) => [g.id, g]));
export const GROUPED_CODES = GROUPS.flatMap((g) => g.codes);

// The API sends reasons as sentences. Some have an extra remark at the end, so the start is compared.
const stem = (s: string) => s.replace(/\.$/, '').toLowerCase();

/** One group per question. With several faults it goes to the one that takes the most work (the lowest in the list). */
export function reviewGroupId(q: HistoricalQuestion): string {
  if (!(q.answer || '').trim()) return 'no-answer';
  if (!(q.question_text || '').trim()) return 'cut-off';
  const reasons = deriveQuestionReviewReason(q).toLowerCase().split(' · ');
  const hit = GROUPS.filter((g) => g.codes.some((c) => reasons.some((r) => r.startsWith(stem(CODE_TO_REASON[c]))))).at(-1);
  if (hit) return hit.id;
  if (q.format_needs_review) return 'check';
  if (reasons[0].startsWith('tagged with a round')) return 'no-topic';
  if (reasons[0] !== '—') return 'check';
  // Only the topic is open. Without a subject there is nothing to agree with.
  const topic = (q.topic_paths?.[0]?.l1 ?? q.topic ?? '').trim().toLowerCase();
  return ['', 'general knowledge', 'uncategorised', 'uncategorized'].includes(topic) ? 'no-topic' : 'topic';
}

export interface ReviewGroup extends ReviewGroupInfo {
  questions: HistoricalQuestion[];
}

export function groupForReview(questions: HistoricalQuestion[], skipped: readonly string[] = []): ReviewGroup[] {
  const buckets = new Map<string, HistoricalQuestion[]>();
  for (const q of questions) {
    const id = skipped.includes(q.id) ? 'skipped' : reviewGroupId(q);
    buckets.set(id, [...(buckets.get(id) ?? []), q]);
  }
  buckets.get('skipped')?.sort((a, b) => skipped.indexOf(a.id) - skipped.indexOf(b.id));
  return GROUPS.filter((g) => buckets.has(g.id)).map((g) => ({ ...BY_ID.get(g.id)!, questions: buckets.get(g.id)! }));
}

/** The API refuses to accept a question without text or an answer. */
export const canAccept = (q: HistoricalQuestion) => Boolean((q.answer || '').trim() && (q.question_text || '').trim());

/** The row to stand on after `ids` leave the list: the next one that stays, else the one before. */
export function rowAfter(order: string[], ids: string[]): string | null {
  const gone = new Set(ids);
  const last = Math.max(...ids.map((id) => order.indexOf(id)));
  return order.slice(last + 1).find((id) => !gone.has(id)) ?? order.slice(0, last).reverse().find((id) => !gone.has(id)) ?? null;
}
