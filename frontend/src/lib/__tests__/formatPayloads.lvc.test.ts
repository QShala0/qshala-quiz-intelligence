import { describe, expect, it } from 'vitest';
import { formatStyle, hasStructuredView, isConnect, isLvc } from '../formatPayloads';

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
