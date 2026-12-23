import { describe, it, expect } from 'vitest';
import { diffFormat, formatImages, summarizeFormat } from '../formatDiff';

const ex = { confidence: 1, needs_review: false, route: 'accept', reasons: [] };
const stepped = (texts: string[], correct = [3, 2, 1]) => ({
  type: 'STEPPED_CLUE', extraction: ex, scoring_ladder_ok: true, answer: 'x',
  clues: texts.map((t, i) => ({ step: i + 1, text: t, correct: correct[i], wrong: 0, images: [] as string[] })),
});
const changed = <T extends { status: string }>(rows: T[]) => rows.filter((r) => r.status !== 'same');

describe('summarizeFormat', () => {
  it('returns nothing for MCQ, plain and old payloads', () => {
    expect(summarizeFormat(null)).toBeNull();
    expect(summarizeFormat({ type: 'MCQ', options: [] })).toBeNull();
    expect(summarizeFormat({ type: 'STEPPED_CLUE', clues: [{ step: 1 }] })).toBeNull(); // old shape: no scoring_ladder_ok
  });

  it('3 clue: one row per clue with its points', () => {
    const s = summarizeFormat(stepped(['It is big', 'It is red', 'It is Mars']))!;
    expect(s.kind).toBe('STEPPED_CLUE');
    expect(s.rows.map((r) => r.label)).toEqual(['Clue 1', 'Clue 2', 'Clue 3']);
    expect(s.rows[0].note).toBe('+3 / 0');
  });

  it('arrange: items, the correct order and the direction', () => {
    const s = summarizeFormat({
      type: 'ARRANGE_ORDER', extraction: ex, prompt: 'p', direction: 'asc', timer_seconds: null,
      scoring: { all_correct: 4, two_correct: 2, one_correct: 1 }, order_source: 'computed', correct_order: [2, 1, 3, 4],
      items: [
        { label: 2, text: 'Moon', value: '1969', value_num: 1969, image: 'a.png' },
        { label: 1, text: 'Wheel', value: null, value_num: null, image: null },
      ],
    })!;
    expect(s.rows.map((r) => r.key)).toEqual(['item-1', 'item-2', 'order', 'direction']);
    expect(s.rows[1].text).toBe('Moon (1969)');
    expect(s.rows[2].text).toBe('2 – 1 – 3 – 4');
    expect(formatImages(s)).toEqual(['a.png']);
  });

  it('list it: options with their right/wrong mark', () => {
    const s = summarizeFormat({
      type: 'LIST_IT', extraction: ex, prompt: 'p', timer_seconds: null, max_picks: 6, scoring: { per_correct: 1 },
      options: [{ text: 'Tea', correct: true }, { text: 'Rock', correct: false }, { text: 'Salt', correct: null }],
    })!;
    expect(s.matchByText).toBe(true);
    expect(s.rows.map((r) => r.tag)).toEqual(['correct', 'wrong', null]);
  });

  it('connect: hint, numbered pictures and the notes', () => {
    const s = summarizeFormat({
      type: 'CONNECT', extraction: ex, text_hint: 'Born in 1990', item_labels: ['a', 'b'], answer: 'x',
      scoring: { correct: 5, wrong: null }, items: [{ order: 1, image: '1.png' }, { order: 2, image: '2.png' }],
    })!;
    expect(s.rows.map((r) => r.key)).toEqual(['hint', 'pic-1', 'pic-2', 'labels']);
    expect(formatImages(s)).toEqual(['1.png', '2.png']);
  });

  it('image reveal: full picture and the reveal steps', () => {
    const s = summarizeFormat({
      type: 'IMAGE_REVEAL', extraction: ex, prompt: 'p', full_image: 'f.png', timer_seconds: null, answer: 'x',
      reveal_steps: [{ step: 1, cover: 'c1.png', position: 'top-left' }],
    })!;
    expect(s.rows.map((r) => r.label)).toEqual(['Full picture', 'Reveal 1']);
  });
});

describe('diffFormat', () => {
  it('identical clues mark nothing', () => {
    const a = summarizeFormat(stepped(['one', 'two', 'three']));
    const d = diffFormat(a, summarizeFormat(stepped(['one', 'two', 'three'])));
    expect(d.identical).toBe(true);
    expect(d.differing).toBe(0);
  });

  it('marks the clue whose words differ, on both sides', () => {
    const d = diffFormat(summarizeFormat(stepped(['one', 'It is red', 'three'])), summarizeFormat(stepped(['one', 'It is blue', 'three'])));
    expect(d.identical).toBe(false);
    expect(changed(d.a).map((r) => r.label)).toEqual(['Clue 2']);
    expect(d.a[1].segments.filter((s) => s.changed).map((s) => s.text.trim())).toEqual(['red']);
    expect(d.b[1].segments.filter((s) => s.changed).map((s) => s.text.trim())).toEqual(['blue']);
  });

  it('a different points ladder counts as a change even when the words match', () => {
    const d = diffFormat(summarizeFormat(stepped(['a', 'b', 'c'])), summarizeFormat(stepped(['a', 'b', 'c'], [5, 3, 1])));
    expect(d.identical).toBe(false);
    expect(d.a[0].status).toBe('changed');
  });

  it('an extra clue is only on one side', () => {
    const d = diffFormat(summarizeFormat(stepped(['a', 'b', 'c'])), summarizeFormat(stepped(['a', 'b'])));
    expect(d.a[2].status).toBe('only-here');
    expect(d.b.every((r) => r.status === 'same')).toBe(true);
  });

  it('list it matches options by text in any order and notices a flipped mark', () => {
    const mk = (opts: [string, boolean | null][]) => summarizeFormat({
      type: 'LIST_IT', extraction: ex, prompt: '', max_picks: 6, scoring: { per_correct: 1 }, timer_seconds: null,
      options: opts.map(([text, correct]) => ({ text, correct })),
    });
    const same = diffFormat(mk([['Tea', true], ['Rock', false]]), mk([['Rock', false], ['Tea', true]]));
    expect(same.identical).toBe(true);
    const flipped = diffFormat(mk([['Tea', true], ['Rock', false]]), mk([['Tea', false], ['Rock', false]]));
    expect(flipped.a[0].status).toBe('changed');
    expect(flipped.a[1].status).toBe('same');
  });

  it('connect pictures are matched by position, not by address', () => {
    const mk = (imgs: string[], hint: string) => summarizeFormat({
      type: 'CONNECT', extraction: ex, text_hint: hint, item_labels: [], answer: 'x', scoring: { correct: null, wrong: null },
      items: imgs.map((image, i) => ({ order: i + 1, image })),
    });
    const d = diffFormat(mk(['a/1.png', 'a/2.png'], 'Born in 1990'), mk(['b/1.png', 'b/2.png', 'b/3.png'], 'Born in 1991'));
    expect(d.a[0].status).toBe('changed'); // the hint
    expect(d.a.slice(1).every((r) => r.status === 'same')).toBe(true);
    expect(d.b[3].status).toBe('only-here'); // third picture
  });

  it('two different formats pair nothing', () => {
    const d = diffFormat(summarizeFormat(stepped(['a'])), summarizeFormat({
      type: 'LIST_IT', extraction: ex, prompt: '', max_picks: 1, scoring: { per_correct: 1 }, timer_seconds: null, options: [{ text: 'a', correct: true }],
    }));
    expect(d.identical).toBe(false);
    expect(d.a.every((r) => r.status === 'only-here')).toBe(true);
  });

  it('handles a side with no format', () => {
    const d = diffFormat(null, summarizeFormat(stepped(['a'])));
    expect(d.identical).toBe(false);
    expect(d.b[0].status).toBe('only-here');
    expect(diffFormat(null, null).identical).toBe(true);
  });
});
