import { extractionOf } from './formatPayloads';
import { HistoricalQuestion } from './types';

const GENERIC_FALLBACK_REASON = 'Held for a person to check against the slide.';

const UNTRUSTED_SUBTOPICS = new Set([
  'uncategorized',
  'uncategorised',
  'none',
  'unknown',
  'potpourri',
  'buzzer',
  'rapid fire',
  'kahoot',
  'kahoot/rapid fire',
  'kahoot / rapid fire',
  'list it',
  'list-it',
  "list 'em down",
  'list em down',
  'connect',
  'connects',
  'connect 4',
  'image reveal',
  'stepped clue',
  'stepped-clue',
  'three clue',
  '3 clue',
  'arrange order',
  'arrange the order',
  'ticker tangle',
  'portfolio builder',
  'audience questions',
  'tie breakers',
  'buffer questions',
  'prelims',
  'finals',
  'reserve',
  'visual clue',
  'audio',
  'audio clue',
  'video clue',
  'mcq',
  'multiple choice',
  'standard qa',
  'direct qa',
  'hotspot',
  'hotspot round',
  'hot spot',
]);

export const CODE_TO_REASON: Record<string, string> = {
  ANSWER_EMPTY: 'There is no answer.',
  ANSWER_PLACEHOLDER: 'The answer is a slide or item number, not a real answer.',
  ANSWER_SEE_MEDIA: 'The answer only says to look at a picture or clip. It needs the answer in words.',
  ANSWER_FURNITURE: 'The answer is a heading or divider from the slide, not an answer.',
  ANSWER_TOO_SHORT: 'The answer is too short to be right.',
  ANSWER_EQUALS_QUESTION: 'The answer is the same as the question.',
  TEXT_EMPTY: 'There is no question text.',
  INSTRUCTION_SLIDE: 'This looks like an instructions slide, not a question.',
  PROMO_SLIDE: 'Intro, advert or contact text got into this question.',
  SLIDES_MERGED: 'It covers many slides, so several questions are probably merged.',
  REPEATED_IN_DECK: 'The same question is stored more than once from this deck.',
  ANSWER_LABEL_IN_QUESTION: 'The question text contains the answer line.',
  LEGACY_CONNECT_4: 'Old Connect format that no longer displays properly.',
  PAYLOAD_NO_EXTRACTION: 'Read by the old method, so its format may display wrongly.',
  THREE_CLUE_PLACEHOLDER: 'A clue is filler text, not the real clue.',
  IMAGE_FORMAT_NO_IMAGES: 'A picture format with no pictures.',
  TOPIC_IS_FORMAT_LABEL: 'The topic is the name of a round or format.',
  ANSWER_ECHO_IN_CONNECT: 'The Connect question text or clue labels contain the answer.',
  ANSWER_EQUALS_SLICE_OF_QT: 'The answer is copied verbatim from the question text.',
  ANSWER_IS_QUESTION: 'The stored answer looks like another question rather than an answer.',
  COLLATERAL_SLIDE: 'Workshop, facilitator, sales, or credentials slide instead of a quiz question.',
  PDF_GARBLED_OR_NON_QUESTION: 'Garbled PDF or textbook/syllabus slide rather than a quiz question.',
  EXTRACTION_NEEDS_REVIEW: 'Format extraction flagged this question for human review.',
  FORMAT_PAYLOAD_MISMATCH: 'Stored question format and format payload type disagree.',
  ARRANGE_ORDER_INCOMPLETE: 'Arrange the Order question is missing its items or correct sequence.',
  THREE_CLUE_INCOMPLETE: '3 Clue question has fewer than 2 clues.',
  IMAGE_REVEAL_NO_STEPS: 'Image Reveal question has no reveal steps.',
  MCQ_ANSWER_MISMATCH: 'Multiple-choice answer does not match any of the listed options.',
  TRUNCATED_TEXT: 'Question text or answer appears cut off mid-sentence.',
  TRUNCATED_MID_PHRASE: "The answer or an option ends mid-phrase (on 'the', 'of', a comma or an open bracket).",
  THREE_CLUE_TOO_MANY: '3 Clue question has more than 3 clues, so several questions may be merged.',
  VISUAL_ANSWER_IN_IMAGE: 'The answer text appears in the question picture.',
  MEDIA_CUE_NO_MEDIA: 'The question refers to a video or advert that is not attached.',
  UNMAPPED_DOC_RECOVERED: 'Recovered from a deck whose slides were not mapped; needs a person to check it.',
  UNSUPPORTED_MEDIA_EXTENSION: 'A picture or clip is in a format browsers cannot show.',
  EMPTY_MEDIA_AFTER_LOGO_STRIP: 'Every picture was a logo and was removed, so the visual question has no picture.',
  STUB_QUESTION_TEXT: 'The question text is only a number or slide label; the real question is in the picture.',
  SUSPECT_PAIRING: 'The answer may belong to a different question.',
  NO_ANSWER_SLIDE: 'No answer slide was linked, so the answer could not be checked.',
};

function cleanLabel(val?: string | null): string {
  return (val || '').replace(/\u2018|\u2019/g, "'").trim().toLowerCase();
}

/**
 * Derive a plain-English Needs Review reason strictly from existing flag data.
 * Returns "—" when today's stored data cannot produce a specific reason.
 */
export function deriveQuestionReviewReason(q: HistoricalQuestion): string {
  const collected: string[] = [];
  const pushUnique = (msg: string | null | undefined) => {
    const clean = (msg || '').trim();
    if (!clean || clean === GENERIC_FALLBACK_REASON || collected.includes(clean)) return;
    collected.push(clean);
  };

  for (const r of q.review_reasons || []) {
    pushUnique(r);
  }

  const ex = extractionOf(q.format_payload);
  if (ex?.needs_review) {
    for (const r of ex.reasons || []) {
      pushUnique(r);
    }
  }

  for (const code of q.anomalies_json || []) {
    if (code && CODE_TO_REASON[code]) {
      pushUnique(CODE_TO_REASON[code]);
    }
  }

  if (collected.length > 0) {
    return collected.join(' · ');
  }

  if (!(q.answer || '').trim()) return CODE_TO_REASON.ANSWER_EMPTY;
  if (!(q.question_text || '').trim()) return CODE_TO_REASON.TEXT_EMPTY;

  const primaryPath = q.topic_paths?.[0];
  const subLow = cleanLabel(primaryPath?.l2 ?? q.subtopic);
  const topLow = cleanLabel(primaryPath?.l1 ?? q.topic);
  if (UNTRUSTED_SUBTOPICS.has(subLow) || UNTRUSTED_SUBTOPICS.has(topLow)) {
    return 'Tagged with a round or format label instead of a subject topic.';
  }

  return '—';
}
