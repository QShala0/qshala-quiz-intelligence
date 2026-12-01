import { describe, it, expect } from 'vitest';
import { diffText, diffOptions, optionIsAnswer, optionKey, wordKey, type DiffSegment } from '../textDiff';

const changedText = (segs: DiffSegment[]) => segs.filter((s) => s.changed).map((s) => s.text.trim());
const joined = (segs: DiffSegment[]) => segs.map((s) => s.text).join('');

describe('diffText', () => {
  it('marks nothing when the texts are the same', () => {
    const d = diffText('Which is the first step?', 'Which is the first step?');
    expect(d.identical).toBe(true);
    expect(d.changedWords).toBe(0);
    expect(changedText(d.a)).toEqual([]);
  });

  it('ignores case and punctuation', () => {
    expect(diffText('Which is the first step?', 'which is the FIRST step').identical).toBe(true);
  });

  it('highlights only the words that differ, on both sides', () => {
    const d = diffText('Which of the following is the very first step', 'Which of the following is the first step');
    expect(changedText(d.a)).toEqual(['very']);
    expect(changedText(d.b)).toEqual([]);
    expect(d.identical).toBe(false);
  });

  it('a replaced word shows on both sides', () => {
    const d = diffText('Merchant Discount Rate is a fee', 'Merchant Service Charge is a fee');
    expect(changedText(d.a)).toEqual(['Discount Rate']);
    expect(changedText(d.b)).toEqual(['Service Charge']);
  });

  it('keeps the original text intact, spaces and all', () => {
    const a = 'The  name\nof the game';
    const d = diffText(a, 'The name of a game');
    expect(joined(d.a)).toBe(a);
    expect(joined(d.b)).toBe('The name of a game');
  });

  it('handles empty and missing text', () => {
    expect(diffText('', '').identical).toBe(true);
    expect(diffText(null, 'Saving').b.every((s) => s.changed)).toBe(true);
    expect(diffText(undefined, undefined).identical).toBe(true);
  });

  it('works on non-English text', () => {
    const d = diffText('भारत की राजधानी क्या है', 'भारत की राजधानी कौन सी है');
    expect(d.identical).toBe(false);
    expect(changedText(d.a)).toContain('क्या');
  });

  it('copes with very long text without highlighting', () => {
    const long = Array.from({ length: 2000 }, (_, i) => `w${i}`).join(' ');
    const d = diffText(long, long + ' extra');
    expect(d.identical).toBe(false);
    expect(d.changedWords).toBe(0);
  });
});

describe('wordKey / optionKey', () => {
  it('strips edge punctuation and option letters', () => {
    expect(wordKey('"Saving,"')).toBe('saving');
    expect(optionKey('A. Saving')).toBe('saving');
    expect(optionKey('(b) Saving')).toBe('saving');
    expect(optionKey('Saving')).toBe('saving');
  });
});

describe('diffOptions', () => {
  it('matches the same options in any order and any lettering', () => {
    const d = diffOptions(['A. Saving', 'B. Investing', 'C. Borrowing'], ['A. Borrowing', 'B. Saving', 'C. Investing']);
    expect(d.identical).toBe(true);
    expect(d.a.every((o) => o.status === 'same')).toBe(true);
  });

  it('pairs a changed option with its counterpart and shows the word difference', () => {
    const d = diffOptions(['A. Saving for emergencies', 'B. Investing'], ['A. Saving for retirement', 'B. Investing']);
    expect(d.identical).toBe(false);
    expect(d.a[0].status).toBe('changed');
    expect(changedText(d.a[0].segments)).toEqual(['emergencies']);
    expect(changedText(d.b[0].segments)).toEqual(['retirement']);
    expect(d.a[1].status).toBe('same');
  });

  it('marks an extra option as only on that side', () => {
    const d = diffOptions(['A. Saving', 'B. Investing', 'C. Borrowing'], ['A. Saving', 'B. Investing']);
    expect(d.a[2].status).toBe('only-here');
    expect(d.a[2].segments.every((s) => s.changed)).toBe(true);
    expect(d.b.every((o) => o.status === 'same')).toBe(true);
    expect(d.identical).toBe(false);
  });

  it('is identical when neither side has options', () => {
    expect(diffOptions(null, undefined).identical).toBe(true);
    expect(diffOptions([], ['']).identical).toBe(true);
  });
});

describe('optionIsAnswer', () => {
  it('recognises the answer by text', () => {
    expect(optionIsAnswer('A. Saving for Emergencies', 'Saving for Emergencies')).toBe(true);
    expect(optionIsAnswer('B. Investing', 'Saving for Emergencies')).toBe(false);
  });
  it('recognises the answer given as a letter', () => {
    expect(optionIsAnswer('B. Investing', 'B')).toBe(true);
    expect(optionIsAnswer('B. Investing', '(b)')).toBe(true);
    expect(optionIsAnswer('A. Saving', 'B')).toBe(false);
  });
  it('is false without an answer', () => {
    expect(optionIsAnswer('A. Saving', '')).toBe(false);
    expect(optionIsAnswer('A. Saving', null)).toBe(false);
  });
});
