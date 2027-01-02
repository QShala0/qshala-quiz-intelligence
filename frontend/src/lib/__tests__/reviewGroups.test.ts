import { readFileSync } from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import { canAccept, groupForReview, GROUPED_CODES, reviewGroupId, rowAfter } from '../reviewGroups';
import { CODE_TO_REASON } from '../reviewReasons';
import type { HistoricalQuestion } from '../types';

const q = (id: string, over: Partial<HistoricalQuestion> = {}) =>
  ({ id, question_text: 'Which sea?', answer: 'Red Sea', topic: 'Geography', subtopic: 'Seas', ...over }) as HistoricalQuestion;
const held = (id: string, ...review_reasons: string[]) => q(id, { format_needs_review: true, review_reasons });

describe('Needs Review groups', () => {
  it('gives every reason a group, except the one that never holds a question', () => {
    expect([...GROUPED_CODES].sort()).toEqual(Object.keys(CODE_TO_REASON).filter((c) => !['VISUAL_ANSWER_IN_IMAGE', 'UNMAPPED_DOC_RECOVERED'].includes(c)).sort());
  });

  it('recognises the sentences the API really sends', () => {
    const py = readFileSync(path.resolve(__dirname, '../../../../backend/app/services/ingestion/anomaly_rules.py'), 'utf8');
    const block = py.slice(py.indexOf('REASONS = {'), py.indexOf('SCRIPT_HOLD_CODES'));
    const sent = new Map([...block.matchAll(/"([A-Z_0-9]+)": "([^"]+)"/g)].map((m) => [m[1], m[2]]));
    expect(sent.size).toBeGreaterThan(30);
    for (const code of GROUPED_CODES) {
      expect(reviewGroupId(held('x', sent.get(code)!)), code).not.toBe('check');
    }
  });

  it('puts a question with two faults in the group that takes more work', () => {
    expect(reviewGroupId(held('x', CODE_TO_REASON.PROMO_SLIDE, CODE_TO_REASON.ANSWER_TOO_SHORT))).toBe('odd-answer');
    expect(reviewGroupId(q('x', { answer: ' ' }))).toBe('no-answer');
  });

  it('only offers "accept all" when the topic is the single open point and there is a topic', () => {
    expect(reviewGroupId(q('x'))).toBe('topic');
    expect(reviewGroupId(q('x', { topic: 'General Knowledge', subtopic: '' }))).toBe('no-topic');
    expect(reviewGroupId(q('x', { subtopic: 'Potpourri' }))).toBe('no-topic');
    expect(reviewGroupId(held('x', 'Held for a person to check against the slide.'))).toBe('check');
    expect(groupForReview([q('a'), held('b', CODE_TO_REASON.ANSWER_TOO_SHORT)]).map((g) => g.effort)).toEqual(['quick', 'look']);
  });

  it('keeps every question once, and sends skipped ones to the end in the order they were skipped', () => {
    const groups = groupForReview([q('a'), q('b'), q('c', { answer: '' }), q('d')], ['d', 'a']);
    expect(groups.map((g) => [g.id, g.questions.map((x) => x.id)])).toEqual([['topic', ['b']], ['no-answer', ['c']], ['skipped', ['d', 'a']]]);
  });

  it('moves to the next row, or back when the last one goes', () => {
    expect(rowAfter(['a', 'b', 'c'], ['a'])).toBe('b');
    expect(rowAfter(['a', 'b', 'c'], ['c'])).toBe('b');
    expect(rowAfter(['a', 'b', 'c'], ['a', 'b'])).toBe('c');
    expect(rowAfter(['a'], ['a'])).toBeNull();
  });

  it('cannot accept a question without an answer', () => {
    expect([canAccept(q('a')), canAccept(q('a', { answer: '' }))]).toEqual([true, false]);
  });
});
