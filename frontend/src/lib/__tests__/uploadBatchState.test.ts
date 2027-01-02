import { describe, it, expect } from 'vitest';
import {
  allTerminal, batchBoxState, batchPercent, batchSummary, closesByItself, canDismissBatch, hasLocalUploadWork, isTerminalPhase, shouldAdoptRestoredBatch,
} from '../uploadBatchState';

import { cleanSteps, getActiveStageIndex } from '../types';

const file = {} as unknown;

describe('upload batch box rules', () => {
  it('knows the finished phases', () => {
    expect(['COMPLETED', 'HELD', 'FAILED', 'CANCELLED'].every(isTerminalPhase)).toBe(true);
    expect(['WAITING', 'UPLOADING', 'QUEUED', 'PROCESSING'].some(isTerminalPhase)).toBe(false);
  });

  it('a waiting file with no file in this tab is not local work (the reload case)', () => {
    expect(hasLocalUploadWork([{ phase: 'WAITING' }])).toBe(false);
    expect(hasLocalUploadWork([{ phase: 'WAITING', file }])).toBe(true);
    expect(hasLocalUploadWork([{ phase: 'UPLOADING' }])).toBe(true);
    expect(hasLocalUploadWork([{ phase: 'QUEUED' }, { phase: 'PROCESSING' }])).toBe(false);
  });

  it('the box can always be closed unless this tab is sending files', () => {
    expect(canDismissBatch([{ phase: 'WAITING' }])).toBe(true);
    expect(canDismissBatch([{ phase: 'PROCESSING' }])).toBe(true);
    expect(canDismissBatch([{ phase: 'COMPLETED' }])).toBe(true);
    expect(canDismissBatch([{ phase: 'UPLOADING' }, { phase: 'WAITING', file }])).toBe(false);
  });

  it('does not bring back a batch with nothing left to do', () => {
    expect(shouldAdoptRestoredBatch([])).toBe(false);
    expect(shouldAdoptRestoredBatch([{ phase: 'COMPLETED' }, { phase: 'CANCELLED' }])).toBe(false);
    expect(shouldAdoptRestoredBatch([{ phase: 'COMPLETED' }, { phase: 'PROCESSING' }])).toBe(true);
    expect(shouldAdoptRestoredBatch([{ phase: 'WAITING' }])).toBe(true);
  });

  it('describes the box state', () => {
    expect(allTerminal([])).toBe(false);
    expect(batchBoxState([{ phase: 'WAITING' }])).toBe('working');
    expect(batchBoxState([{ phase: 'COMPLETED' }, { phase: 'COMPLETED' }])).toBe('done');
    expect(batchBoxState([{ phase: 'COMPLETED' }, { phase: 'FAILED' }])).toBe('failed');
    expect(batchBoxState([{ phase: 'CANCELLED' }])).toBe('stopped');
    expect(batchBoxState([{ phase: 'COMPLETED' }, { phase: 'CANCELLED' }])).toBe('done');
    expect(batchBoxState([{ phase: 'HELD' }])).toBe('done');
  });

  it('counts a held deck as finished, so the bar reaches the end and closes', () => {
    const held = [{ phase: 'HELD' }];
    expect(batchPercent(held)).toBe(100);
    expect(batchSummary(held)).toBe('1 of 1 processed · 1 held for review');
    expect(closesByItself(held)).toBe(true);
    const running = [{ phase: 'HELD' }, { phase: 'COMPLETED' }, { phase: 'PROCESSING' }];
    expect(batchPercent(running)).toBe(67);
    expect(batchSummary(running)).toBe('2 of 3 done · 1 held for review · 1 processing');
    expect(closesByItself(running)).toBe(false);
  });

  it('keeps a failed batch on screen until it is closed by hand', () => {
    const items = [{ phase: 'HELD' }, { phase: 'FAILED' }];
    expect(batchSummary(items)).toBe('2 of 2 processed · 1 held for review · 1 failed');
    expect(closesByItself(items)).toBe(false);
  });

  it('includes Pre-parser in cleanSteps and maps pre-parser progress to stage 1', () => {
    expect(cleanSteps).toContain('Pre-parser');
    expect(getActiveStageIndex(12, '1. Pre-parser check: validating deck structure & safety')).toBe(1);
    expect(getActiveStageIndex(100, 'Deck gate: held (NEAR_ZERO_YIELD)')).toBe(5);
  });
});
