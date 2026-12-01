'use client';

import React from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { Loader2, CheckCircle2, AlertCircle, X, ArrowRight } from 'lucide-react';
import { useUpload } from '../context/UploadContext';
import { batchBoxState, canDismissBatch } from '../lib/uploadBatchState';

export default function UploadProgressWidget() {
  const pathname = usePathname();
  const {
    activeBatchId,
    items,
    summary,
    pipelineProgress,
    activeFileName,
    dismissProgress,
  } = useUpload();

  // If user is already on the uploads page, don't show the floating widget
  if (pathname === '/uploads') return null;

  const hasBatch = Boolean(activeBatchId && items.length > 0);
  if (!hasBatch && !pipelineProgress) return null;

  const completedCount = items.filter((it) => it.phase === 'COMPLETED').length;
  const state = hasBatch ? batchBoxState(items) : 'working';
  const isAllBatchDone = state !== 'working';
  // The box can be closed whenever this tab is not still sending files. Files already on the server keep processing.
  const canClose = hasBatch ? canDismissBatch(items) : false;

  const pct =
    hasBatch && items.length > 0
      ? Math.round((completedCount / items.length) * 100)
      : pipelineProgress?.percentage || 0;

  const tone = {
    working: { border: 'border-slate-200/90 shadow-slate-900/10', text: 'text-blue-600', bar: 'bg-blue-600' },
    done: { border: 'border-emerald-200 shadow-emerald-500/10', text: 'text-emerald-600', bar: 'bg-emerald-600' },
    failed: { border: 'border-rose-200 shadow-rose-500/10', text: 'text-rose-600', bar: 'bg-rose-600' },
    stopped: { border: 'border-amber-200 shadow-amber-500/10', text: 'text-amber-600', bar: 'bg-amber-500' },
  }[state];

  const title = hasBatch ? (state === 'stopped' ? 'Upload stopped' : 'Batch Ingestion') : activeFileName || 'Slide Deck';
  const subtitle = hasBatch
    ? state === 'stopped'
      ? 'The files were not sent. Add them again from the uploads page.'
      : summary
    : pipelineProgress?.step || 'Processing...';

  return (
    <div className="fixed bottom-5 right-5 z-50 w-96 max-w-[calc(100vw-2rem)] animate-in fade-in slide-in-from-bottom-4 duration-300">
      <div className={`rounded-2xl border bg-white/95 p-4 shadow-xl backdrop-blur-md transition-all ${tone.border}`}>
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-start gap-2.5 min-w-0">
            <div className="mt-0.5 shrink-0">
              {state === 'working' ? (
                <Loader2 className="h-5 w-5 animate-spin text-blue-600" />
              ) : state === 'done' ? (
                <CheckCircle2 className="h-5 w-5 text-emerald-600" />
              ) : (
                <AlertCircle className={`h-5 w-5 ${state === 'failed' ? 'text-rose-600' : 'text-amber-600'}`} />
              )}
            </div>
            <div className="min-w-0">
              <h4 className="text-[13px] font-semibold text-slate-900 truncate">{title}</h4>
              <p className="text-[11.5px] text-slate-500 mt-0.5 line-clamp-2">{subtitle}</p>
            </div>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            <span className={`text-[13px] font-bold tabular-nums ${tone.text}`}>{pct}%</span>

            {canClose && (
              <button
                type="button"
                onClick={dismissProgress}
                className="rounded-md p-1 text-slate-400 hover:text-slate-600 hover:bg-slate-100 transition-colors cursor-pointer"
                title={isAllBatchDone ? 'Dismiss' : 'Hide (files already uploaded keep processing)'}
                aria-label={isAllBatchDone ? 'Dismiss' : 'Hide'}
              >
                <X className="h-4 w-4" />
              </button>
            )}
          </div>
        </div>

        {/* Progress bar */}
        <div className="mt-3 h-1.5 w-full overflow-hidden rounded-full bg-slate-100">
          <div
            className={`h-full transition-all duration-300 ${tone.bar}`}
            style={{ width: `${Math.max(pct, 5)}%` }}
          />
        </div>

        {/* Link to view uploads queue */}
        <div className="mt-3 flex items-center justify-between border-t border-slate-100 pt-2.5 text-[11.5px]">
          <Link
            href="/uploads"
            className="inline-flex items-center gap-1 font-semibold text-blue-600 hover:text-blue-700 transition-colors"
          >
            <span>View batch queue</span>
            <ArrowRight className="h-3 w-3" />
          </Link>
          {hasBatch && (
            <span className="text-slate-400">
              {completedCount} of {items.length} completed
            </span>
          )}
        </div>
      </div>
    </div>
  );
}
