import { describe, expect, it } from 'vitest';
import {
  cleanLvcClueText, formatLvcClueParts, formatStyle, hasStructuredView, isConnect, isLvc, lvcClueAnswers, LvcPayload,
} from '../formatPayloads';

const extraction = { confidence: 0.9, needs_review: false, route: 'accept', reasons: [] };

describe('isLvc (kept in step with backend canonical_gate / format_slides)', () => {
  it('accepts a payload with extraction and at least one set holding clues', () => {
    const p = {
      type: 'LVC', theme_answer: 'Banks', extraction,
      sets: [{ set_no: 1, points: 30, clues: [{ n: 1, images: ['/m/1.png'], text: '', answer: '' }] }],
    };
    expect(isLvc(p)).toBe(true);
    expect(hasStructuredView(p)).toBe(true);
    expect(isConnect(p)).toBe(false);
  });

  it('rejects a payload without extraction, without sets, or with only empty sets', () => {
    expect(isLvc({ type: 'LVC', theme_answer: 'x', sets: [{ set_no: 1, clues: [{ n: 1 }] }] })).toBe(false);
    expect(isLvc({ type: 'LVC', theme_answer: 'x', extraction, sets: [] })).toBe(false);
    expect(isLvc({ type: 'LVC', theme_answer: 'x', extraction, sets: [{ set_no: 1, clues: [] }] })).toBe(false);
  });

  it('has its own label', () => {
    expect(formatStyle('LVC').label).toBe('Long Visual Connect');
  });
});

describe('lvcClueAnswers (kept in step with backend lvc.per_clue_answers)', () => {
  const round = (answers: (string | true)[], stored?: LvcPayload['per_clue_answers']): LvcPayload => ({
    type: 'LVC', theme_answer: 'Theme', extraction, per_clue_answers: stored,
    sets: [{ set_no: 1, points: 30, clues: answers.map((a, i) => ({
      n: i + 1, images: [], text: 'clue', answer: a === true ? '' : a, answer_images: a === true ? ['/m/a.png'] : [],
    })) }],
  } as LvcPayload);
  it('derives the same classes as the backend', () => {
    expect(lvcClueAnswers(round(['a', 'b', 'c', 'd']))).toBe('TEXT');
    expect(lvcClueAnswers(round(['a', 'b', '', '']))).toBe('MOSTLY_TEXT');
    expect(lvcClueAnswers(round([true, true, '', 'a']))).toBe('PICTURE_ONLY');
    expect(lvcClueAnswers(round(['', '', '', 'a']))).toBe('NONE');
  });
  it('prefers the value stored at ingestion', () => {
    expect(lvcClueAnswers(round(['a', 'b'], 'NONE'))).toBe('NONE');
  });
});

describe('cleanLvcClueText and formatLvcClueParts', () => {
  it('strips glitching SET headers while keeping normal English words starting with set', () => {
    expect(cleanLvcClueText('SET 1')).toBe('');
    expect(cleanLvcClueText('Set - 2 +30/-15')).toBe('');
    expect(cleanLvcClueText('ANSWER? SET 1 +30')).toBe('');
    expect(cleanLvcClueText('SET 3 According to Hindu mythology, the father of')).toBe(
      'According to Hindu mythology, the father of',
    );
    expect(cleanLvcClueText('SET 3\nAccording to Hindu mythology, the father of')).toBe(
      'According to Hindu mythology, the father of',
    );
    expect(cleanLvcClueText('Set of three monuments')).toBe('Set of three monuments');
    expect(cleanLvcClueText('Sunset over the sea')).toBe('Sunset over the sea');
  });

  it('normalizes tabs and organizes multi-part clues cleanly', () => {
    expect(cleanLvcClueText('Himalayas\t\tParliament House')).toBe('Himalayas \u00b7 Parliament House');
    expect(formatLvcClueParts('Bye Bye / Famous book of Megasthanes / 10-9')).toEqual({
      kind: 'bullets',
      items: ['Bye Bye', 'Famous book of Megasthanes', '10-9'],
    });
    expect(formatLvcClueParts('Electrical Grids by Regen Energy\nA problem with complex grids.')).toEqual({
      kind: 'lines',
      items: ['Electrical Grids by Regen Energy', 'A problem with complex grids.'],
    });
  });
});
