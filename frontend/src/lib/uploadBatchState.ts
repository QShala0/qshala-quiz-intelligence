// What the upload progress box should do, decided from the items of the batch alone (kept apart from React so it can be
// tested). A file that is "WAITING" without the file in this tab can never be sent: the browser forgot it on reload.

export interface BatchItemLike {
  phase: string;
  file?: unknown;
}

const TERMINAL = new Set(['COMPLETED', 'HELD', 'FAILED', 'CANCELLED']);

export const isTerminalPhase = (phase: string): boolean => TERMINAL.has(phase);

export function allTerminal(items: BatchItemLike[]): boolean {
  return items.length > 0 && items.every((it) => isTerminalPhase(it.phase));
}

/** This tab still holds files it has to send. Only then must it keep the batch alive on the server and stay on screen. */
export function hasLocalUploadWork(items: BatchItemLike[]): boolean {
  return items.some((it) => it.phase === 'UPLOADING' || (it.phase === 'WAITING' && Boolean(it.file)));
}

/** On page load: a batch with nothing left to do is not brought back as a floating box. */
export function shouldAdoptRestoredBatch(items: BatchItemLike[]): boolean {
  return items.length > 0 && !allTerminal(items);
}

/** The box can be closed unless this very tab is still sending files (closing then would lose them). */
export function canDismissBatch(items: BatchItemLike[]): boolean {
  return !hasLocalUploadWork(items);
}

export type BatchBoxState = 'working' | 'done' | 'failed' | 'stopped';

export function batchBoxState(items: BatchItemLike[]): BatchBoxState {
  if (!allTerminal(items)) return 'working';
  if (items.some((it) => it.phase === 'FAILED')) return 'failed';
  return items.some((it) => it.phase === 'COMPLETED' || it.phase === 'HELD') ? 'done' : 'stopped';
}

const countOf = (items: BatchItemLike[], phase: string) => items.filter((it) => it.phase === phase).length;

/** Files that are finished, whatever the outcome. A held deck is finished: it waits for a person, not for the upload. */
export function batchPercent(items: BatchItemLike[]): number {
  if (items.length === 0) return 0;
  return Math.round((items.filter((it) => isTerminalPhase(it.phase)).length / items.length) * 100);
}

/** "3 of 18 done · 1 held for review · 1 processing", and once finished "1 of 1 processed · 1 held for review". */
export function batchSummary(items: BatchItemLike[]): string {
  const total = items.length;
  if (total === 0) return 'No active batch';
  const finished = allTerminal(items);
  const held = countOf(items, 'HELD');
  const failed = countOf(items, 'FAILED');
  const done = countOf(items, 'COMPLETED') + held;
  const parts = [finished ? `${done + failed} of ${total} processed` : `${done} of ${total} done`];
  const add = (n: number, label: string) => {
    if (n > 0) parts.push(`${n} ${label}`);
  };
  add(held, 'held for review');
  add(countOf(items, 'PROCESSING'), 'processing');
  add(countOf(items, 'QUEUED'), 'queued');
  add(countOf(items, 'UPLOADING'), 'uploading');
  add(countOf(items, 'WAITING'), 'waiting to upload');
  add(failed, 'failed');
  add(countOf(items, 'CANCELLED'), 'cancelled');
  return parts.join(' · ');
}

export const BATCH_BOX_CLOSE_AFTER_MS = 12_000;

/** A finished batch closes its own box. A failed one stays until it is read and closed by hand. */
export function closesByItself(items: BatchItemLike[]): boolean {
  return allTerminal(items) && batchBoxState(items) !== 'failed';
}
