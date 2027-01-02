// Why a deck was held, in words. One entry per rule in backend deck_gate.py / pre_parser.py; the numbers come from the API
// (`reasons[].facts`), so limits are never repeated here. Kept apart from React so every rule can be tested.
import { HeldDeckItem, HoldReason } from './types';

export interface Measurement {
  measured: string;
  limit: string;
  gap: string;
}

export interface HoldExplanation {
  code: string;
  sentence: string;
  measurement: Measurement | null;
  meaning: string;
  next: string;
}

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const num = (v: unknown): number | null => (typeof v === 'number' ? v : null);

const PDF_DETAIL: Record<string, string> = {
  empty_pdf: 'The PDF has no readable pages.',
  prose_or_reference_without_quiz_signals: 'Long text with no questions or answers in it.',
  no_answers_found: 'Fewer labelled answers or lettered choices than a quiz needs.',
};

type Writer = (facts: HoldReason['facts'], deck: Pick<HeldDeckItem, 'slide_count'>) => Omit<HoldExplanation, 'code'>;

const WRITERS: Record<string, Writer> = {
  NEAR_ZERO_YIELD: (f, d) => {
    const found = num(f.found);
    const slides = num(f.slides) ?? d.slide_count;
    return {
      sentence: found === 0
        ? `No questions were found in ${plural(slides, 'slide')}.`
        : `Almost no questions were found${found === null ? '.' : `: ${plural(found, 'question')} from ${plural(slides, 'slide')}.`}`,
      measurement: found === null ? null : {
        measured: plural(found, 'question'),
        limit: `At least ${num(f.minimum)} in a deck of ${num(f.from_slides)} slides or more`,
        gap: `${(num(f.minimum) ?? 0) - found} short`,
      },
      meaning: 'Usually a pitch, workshop or training deck and not a quiz. Sometimes a real quiz in a format the parser cannot read yet.',
      next: 'Not a quiz: Discard. A quiz in a format we cannot read: Defer. The questions below are all there is: Admit.',
    };
  },
  ZERO_QUESTIONS: (f, d) => {
    const slides = num(f.slides) ?? d.slide_count;
    return {
      sentence: `No questions were found in this short deck of ${plural(slides, 'slide')}.`,
      measurement: { measured: '0 questions', limit: `At least ${num(f.minimum) ?? 1}`, gap: `${num(f.minimum) ?? 1} short` },
      meaning: 'Usually a title, template or activity deck. It can also be a quiz made only of pictures.',
      next: 'Not a quiz: Discard. Picture-only quiz: Defer. There is nothing to admit yet.',
    };
  },
  YIELD_GAP: (f) => {
    const found = num(f.found);
    const slides = num(f.question_slides);
    const min = num(f.minimum);
    const max = num(f.maximum);
    if (found === null || slides === null || min === null || max === null) {
      return {
        sentence: 'The number of questions found does not match the number of question slides.',
        measurement: null,
        meaning: 'Questions were probably missed, or read more than once.',
        next: 'Compare the questions below with the file, then Admit, Salvage or Defer.',
      };
    }
    const low = found < min;
    return {
      sentence: low
        ? `Questions are probably missing: only ${found} found for ${plural(slides, 'question slide')}.`
        : `Some questions were probably read twice: ${found} found for only ${plural(slides, 'question slide')}.`,
      measurement: {
        measured: `${plural(found, 'question')} for ${plural(slides, 'question slide')}`,
        limit: `Between ${min} and ${max}`,
        gap: low ? `${min - found} short` : `${found - max} too many`,
      },
      meaning: low
        ? 'Often a deck that spreads one question over several slides, or mixes activities with questions. Both can be fine.'
        : 'Often several questions on one slide, or answer slides read as new questions.',
      next: 'Compare the questions below with the file. All there: Admit. Only some are right: tick those and Salvage. Badly read: Defer.',
    };
  },
  BULK_FAULT: (f) => {
    const found = num(f.found);
    const noAnswer = num(f.without_answer) ?? 0;
    const unpaired = num(f.unpaired_answers) ?? 0;
    const all = found !== null && found > 0 && noAnswer === found;
    return {
      sentence: all
        ? found === 1 ? 'The only question found has no answer.' : `None of the ${found} questions found has an answer.`
        : 'Most of this deck could not be read safely, so questions and answers may be mixed up.',
      measurement: found === null ? null : {
        measured: [`${noAnswer} of ${found} without an answer`, ...(unpaired ? [`${plural(unpaired, 'answer slide')} with no question`] : [])].join(', '),
        limit: 'At most half of the questions with a problem',
        gap: all ? 'All of them affected' : `${num(f.flagged) ?? found} of ${found} need checking`,
      },
      meaning: 'The answers may be in the speaker notes, in a separate deck, or laid out in a way the parser does not know.',
      next: 'Answers below look right: Admit. Only some do: tick those and Salvage. Answers missing: Defer, or Discard and import the version with answers.',
    };
  },
  SECRET_IN_DECK: (f) => {
    const slides = Array.isArray(f.slides_with_login) ? f.slides_with_login : [];
    return {
      sentence: slides.length
        ? `A login or password seems to be written on ${slides.length === 1 ? 'slide' : 'slides'} ${slides.join(', ')}.`
        : 'A login or password seems to be written in this deck.',
      measurement: { measured: slides.length ? plural(slides.length, 'slide') : '1 or more slides', limit: 'None allowed', gap: 'One is enough to hold the deck' },
      meaning: 'Someone left account details on a slide. Its questions are not stored here, so the login is not copied.',
      next: 'Remove the login from the file, change that password, then Discard this copy and upload the clean file.',
    };
  },
  CORRUPT_OR_EMPTY: () => ({
    sentence: 'The file could not be opened, or has no slides.',
    measurement: { measured: '0 readable slides', limit: 'At least 1', gap: '1 short' },
    meaning: 'Usually an interrupted upload, a damaged file, or an old .ppt saved with a new name.',
    next: 'Open it in PowerPoint and save it again as .pptx. Discard this copy and upload the new one.',
  }),
  COLLATERAL_DECK: () => ({
    sentence: 'This looks like facilitator or support material: nothing in it reads like a quiz question.',
    measurement: { measured: 'No question or answer wording', limit: 'At least one sign of a quiz', gap: 'None found' },
    meaning: 'Usually a facilitator guide, session plan or handout that was uploaded with the quizzes.',
    next: 'Support material: Discard. Really a quiz: Defer and say what it contains.',
  }),
  PREFLIGHT_NON_QUIZ_PDF: (f) => {
    const detail = typeof f.detail === 'string' ? f.detail : '';
    return {
      sentence: 'This PDF does not look like a quiz.',
      measurement: {
        measured: detail.startsWith('filename_collateral:')
          ? `The file name contains "${detail.slice('filename_collateral:'.length)}"`
          : PDF_DETAIL[detail] ?? 'No quiz questions with answers',
        limit: 'Questions with labelled answers or lettered choices',
        gap: 'Not found',
      },
      meaning: 'Usually a worksheet, curriculum or article. Scanned pages without text also end up here.',
      next: 'Not a quiz: Discard. A real quiz: upload the PowerPoint version, or Defer this one.',
    };
  },
};

export const HOLD_CODES = Object.keys(WRITERS);

export function explainReason(reason: HoldReason, deck: Pick<HeldDeckItem, 'slide_count'>): HoldExplanation {
  const write = WRITERS[reason.code];
  if (write) return { code: reason.code, ...write(reason.facts ?? {}, deck) };
  return {
    code: reason.code,
    sentence: reason.text || 'This deck was held by a check.',
    measurement: null,
    meaning: 'This is a newer check that has no explanation here yet.',
    next: 'Download the file and compare it with the questions below before deciding.',
  };
}

/** Every rule that held the deck, the deciding one first. */
export function explainHold(deck: HeldDeckItem): HoldExplanation[] {
  const reasons = deck.reasons?.length ? deck.reasons : [{ code: deck.reason_code, text: deck.reason_text, facts: {} }];
  return reasons.map((r) => explainReason(r, deck));
}
