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
