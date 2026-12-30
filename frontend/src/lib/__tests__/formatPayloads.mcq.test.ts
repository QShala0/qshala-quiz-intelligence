import { describe, it, expect } from 'vitest';
import { mcqInferredNote, mcqOptionText } from '../formatPayloads';

const opts = (texts: string[]) => texts.map((t, i) => ({ letter: 'ABCD'[i], text: t }));

describe('mcqOptionText', () => {
  it('drops a leading copy of the option letter', () => {
    expect(mcqOptionText({ letter: 'A', text: 'A. Alpha' })).toBe('Alpha');
    expect(mcqOptionText({ letter: 'B', text: '(B) Beta' })).toBe('Beta');
    expect(mcqOptionText({ letter: 'C', text: 'C: Gamma' })).toBe('Gamma');
  });
  it('keeps text that only starts with the letter', () => {
    expect(mcqOptionText({ letter: 'B', text: 'B.Sc degree' })).toBe('B.Sc degree');
    expect(mcqOptionText({ letter: 'A', text: 'A-ha' })).toBe('A-ha');
    expect(mcqOptionText({ letter: 'A', text: 'Apple' })).toBe('Apple');
    expect(mcqOptionText({ letter: 'A', text: 'B. Other' })).toBe('B. Other');
    expect(mcqOptionText({ letter: 'A', text: 'A. ' })).toBe('A. ');
  });
});

describe('mcqInferredNote', () => {
  it('names the real letter range', () => {
    expect(mcqInferredNote({ letters_inferred: true, options: opts(['x', 'y']) })).toContain('A\u2013B follow');
    expect(mcqInferredNote({ letters_inferred: true, options: opts(['w', 'x', 'y', 'z']) })).toContain('A\u2013D follow');
  });
  it('is hidden when the texts carry their own letters or letters were printed', () => {
    expect(mcqInferredNote({ letters_inferred: true, options: opts(['A. w', 'B. x', 'C. y', 'D. z']) })).toBeNull();
    expect(mcqInferredNote({ letters_inferred: false, options: opts(['w', 'x']) })).toBeNull();
  });
});
