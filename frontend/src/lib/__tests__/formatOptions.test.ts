import { describe, expect, it } from 'vitest';
import { FORMAT_FILTER_OPTIONS, ROUND_OPTIONS, formatStyle, isThreeClue } from '../formatPayloads';

describe('format and round lists', () => {
  it('lists every format once and no rounds', () => {
    const labels = FORMAT_FILTER_OPTIONS.map((o) => o.label);
    expect(new Set(labels).size).toBe(labels.length);
    expect(FORMAT_FILTER_OPTIONS.map((o) => o.value)).not.toEqual(expect.arrayContaining(['BUZZER']));
    expect(FORMAT_FILTER_OPTIONS.map((o) => o.value)).not.toEqual(expect.arrayContaining(['POTPOURRI']));
    expect(ROUND_OPTIONS.map((o) => o.value)).toEqual(['BUZZER', 'POTPOURRI']);
  });
  it('reads questions saved under the old 3 Clue name', () => {
    expect(formatStyle('STEPPED_CLUE').label).toBe('3 Clue');
    expect(isThreeClue({ type: 'STEPPED_CLUE', extraction: {}, clues: [{}], scoring_ladder_ok: true })).toBe(true);
  });
});
