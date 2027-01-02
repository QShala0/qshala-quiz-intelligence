import { describe, expect, it } from 'vitest';
import { bulkText, runOnDecks, viewFromParam } from '../heldDecks';
import type { HeldDeckItem } from '../types';

const decks = ['a', 'b', 'c'].map((id) => ({ id, filename: `${id}.pptx` }) as HeldDeckItem);

describe('bulk actions', () => {
  it('goes one by one and carries on after a failure', async () => {
    let running = 0;
    const r = await runOnDecks(decks, async (d) => {
      expect(++running).toBe(1);
      await Promise.resolve();
      running--;
      if (d.id === 'b') throw new Error('already resolved');
    });
    expect(r.done).toEqual(['a', 'c']);
    expect(bulkText('Discarded', r)).toBe('Discarded 2 decks · 1 failed (b.pptx: already resolved)');
  });

  it('stops when asked, without losing what was done', async () => {
    const seen: string[] = [];
    const r = await runOnDecks(decks, async (d) => { seen.push(d.id); }, () => {}, () => seen.length === 1);
    expect(seen).toEqual(['a']);
    expect(bulkText('Re-ran', r)).toBe('Re-ran 1 deck · stopped before the rest');
  });

  it('opens the review list for an unknown address', () => {
    expect([null, 'nonsense', 'deferred', 'discarded', 'shadow'].map(viewFromParam)).toEqual(['held', 'held', 'deferred', 'discarded', 'shadow']);
  });
});
