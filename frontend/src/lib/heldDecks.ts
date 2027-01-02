// Rules of the Decks review page that do not need React.
import { HeldDeckItem, HeldDeckRerunResponse } from './types';

export type DeckView = 'held' | 'deferred' | 'discarded' | 'shadow';

export const VIEW_STATUS: Record<DeckView, string> = {
  held: 'held',
  deferred: 'deferred',
  discarded: 'resolved_deleted',
  shadow: 'shadow',
};

export const viewFromParam = (param: string | null): DeckView =>
  param === 'deferred' || param === 'discarded' || param === 'shadow' ? param : 'held';

/** Can a discarded deck come back? There is no undo; uploading the same file puts it in review again. */
export function bringBackText(deck: Pick<HeldDeckItem, 'quarantine_r2_key'>): string {
  return deck.quarantine_r2_key
    ? 'You can bring it back: download the file from the Discarded list and upload it again.'
    : 'We have no copy of the file, so you can only bring it back if you still have it and upload it again.';
}

export function rerunText(r: Pick<HeldDeckRerunResponse, 'passes_gate' | 'now_clean' | 'still_failing' | 'newly_held' | 'newly_found'>): string {
  const found = r.now_clean + r.newly_found;
  const problems = r.still_failing + r.newly_held;
  const counts = `${found} ${found === 1 ? 'question reads' : 'questions read'} cleanly, ${problems} with a problem${r.newly_found ? `, ${r.newly_found} new` : ''}`;
  return r.passes_gate ? `Would pass now: ${counts}. Admit it if the questions look right.` : `Still held: ${counts}.`;
}

export interface BulkResult {
  done: string[];
  failed: { deck: HeldDeckItem; message: string }[];
  stopped: boolean;
}

/** One deck after another: a re-run reads a whole file on the server, and one failure must not stop the rest. */
export async function runOnDecks(
  decks: HeldDeckItem[],
  action: (deck: HeldDeckItem) => Promise<unknown>,
  onStep: (index: number, deck: HeldDeckItem) => void = () => {},
  shouldStop: () => boolean = () => false,
): Promise<BulkResult> {
  const result: BulkResult = { done: [], failed: [], stopped: false };
  for (const [i, deck] of decks.entries()) {
    if (shouldStop()) {
      result.stopped = true;
      break;
    }
    onStep(i, deck);
    try {
      await action(deck);
      result.done.push(deck.id);
    } catch (err) {
      result.failed.push({ deck, message: err instanceof Error ? err.message : 'Failed' });
    }
  }
  return result;
}

export function bulkText(verb: string, r: BulkResult): string {
  const n = r.done.length;
  const parts = [`${verb} ${n} ${n === 1 ? 'deck' : 'decks'}`];
  if (r.failed.length) parts.push(`${r.failed.length} failed (${r.failed[0].deck.filename}: ${r.failed[0].message})`);
  if (r.stopped) parts.push('stopped before the rest');
  return parts.join(' · ');
}
