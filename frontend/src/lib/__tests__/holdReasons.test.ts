import { readFileSync } from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import { explainHold, explainReason, HOLD_CODES } from '../holdReasons';
import type { HeldDeckItem } from '../types';

const d = { slide_count: 14 };
const say = (code: string, facts = {}) => explainReason({ code, text: '', facts }, d);

describe('why a deck is held', () => {
  it('covers every rule the backend can hold a deck for', () => {
    const dir = path.resolve(__dirname, '../../../../backend/app/services/ingestion');
    const gate = readFileSync(path.join(dir, 'deck_gate.py'), 'utf8');
    const pre = readFileSync(path.join(dir, 'pre_parser.py'), 'utf8');
    const codes = new Set([...gate.matchAll(/by_code\["([A-Z_]+)"\]/g), ...pre.matchAll(/reason_code="([A-Z_]+)"/g)].map((m) => m[1]));
    expect(codes.size).toBeGreaterThanOrEqual(8);
    expect([...codes].sort()).toEqual([...HOLD_CODES].sort());
  });

  it('gives every rule a sentence, a meaning and a next step, also without numbers', () => {
    for (const code of HOLD_CODES) {
      const e = say(code);
      for (const s of [e.sentence, e.meaning, e.next]) expect(s.length, code).toBeGreaterThan(15);
      expect(JSON.stringify(e), code).not.toMatch(/undefined|null short|NaN/);
    }
  });

  it('says how far off the deck was', () => {
    expect(say('YIELD_GAP', { found: 6, question_slides: 12, minimum: 8, maximum: 17 }).measurement).toEqual({
      measured: '6 questions for 12 question slides', limit: 'Between 8 and 17', gap: '2 short' });
    const twice = say('YIELD_GAP', { found: 19, question_slides: 10, minimum: 7, maximum: 14 });
    expect(twice.sentence).toContain('read twice');
    expect(twice.measurement?.gap).toBe('5 too many');
    expect(say('BULK_FAULT', { found: 6, without_answer: 6, unpaired_answers: 0, flagged: 6 }).sentence).toBe('None of the 6 questions found has an answer.');
    expect(say('BULK_FAULT', { found: 6, without_answer: 1, unpaired_answers: 4, flagged: 6 }).measurement?.measured)
      .toBe('1 of 6 without an answer, 4 answer slides with no question');
    expect(say('SECRET_IN_DECK', { slides_with_login: ['9', '12'] }).sentence).toContain('slides 9, 12');
    expect(say('PREFLIGHT_NON_QUIZ_PDF', { detail: 'filename_collateral:Curriculum' }).measurement?.measured).toContain('"Curriculum"');
  });

  it('falls back to the stored text for a rule it does not know', () => {
    const e = explainHold({ reason_code: 'NEW_RULE', reason_text: 'Something new', slide_count: 3 } as HeldDeckItem);
    expect(e).toHaveLength(1);
    expect(e[0].sentence).toBe('Something new');
  });
});
