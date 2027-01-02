'use client';

import { useEffect, useState } from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { AlertCircle, ArrowRight, CheckCircle2, Loader2, ShieldAlert, X } from 'lucide-react';
import { useUpload } from '../context/UploadContext';
import {
  BATCH_BOX_CLOSE_AFTER_MS, batchBoxState, batchPercent, canDismissBatch, closesByItself,
} from '../lib/uploadBatchState';

const TONE = {
  working: { Icon: Loader2, icon: 'text-blue-700 animate-spin', bar: 'bg-blue-600' },
  held: { Icon: ShieldAlert, icon: 'text-amber-700', bar: 'bg-[#F8B42C]' },
  done: { Icon: CheckCircle2, icon: 'text-emerald-700', bar: 'bg-emerald-600' },
  failed: { Icon: AlertCircle, icon: 'text-rose-700', bar: 'bg-rose-600' },
  stopped: { Icon: AlertCircle, icon: 'text-amber-700', bar: 'bg-amber-500' },
} as const;

/** Slim bar under the top bar while an upload runs. It sits in the page flow, so it can never cover anything. */
export default function UploadProgressWidget() {
  const pathname = usePathname();
  const { activeBatchId, items, summary, pipelineProgress, activeFileName, progressHidden, hideProgress } = useUpload();
  const [reading, setReading] = useState(false);

  const hasBatch = Boolean(activeBatchId && items.length > 0);
  const autoClose = hasBatch && !progressHidden && closesByItself(items);

  // Closes after a while, but never under the pointer or while a link in it has focus. Runs on the uploads page too, so a
  // batch that finished there does not pop up on the next page.
  useEffect(() => {
    if (!autoClose || reading) return;
    const timer = setTimeout(hideProgress, BATCH_BOX_CLOSE_AFTER_MS);
    return () => clearTimeout(timer);
  }, [autoClose, reading, hideProgress]);

  if (pathname === '/uploads' || progressHidden || (!hasBatch && !pipelineProgress)) return null;

  const state = hasBatch ? batchBoxState(items) : 'working';
  const held = hasBatch ? items.filter((it) => it.phase === 'HELD').length : 0;
  const finished = state !== 'working';
  const { Icon, icon, bar } = TONE[state === 'done' && held > 0 ? 'held' : state];
  const percent = hasBatch ? batchPercent(items) : pipelineProgress?.percentage || 0;
  const title = { working: 'Importing decks', done: 'Import finished', failed: 'Import finished with errors', stopped: 'Upload stopped' }[state];
  const text = hasBatch
    ? state === 'stopped'
      ? 'The files were not sent. Add them again from the uploads page.'
      : summary
    : `${activeFileName || 'Slide deck'}: ${pipelineProgress?.step || 'processing'}`;
  const link = finished && held > 0
    ? { href: '/review/decks', label: held === 1 ? 'Review the held deck' : `Review ${held} held decks` }
    : { href: '/uploads', label: 'View uploads' };

  return (
    <section
      role="status"
      aria-label="Upload progress"
      data-testid="upload-progress"
      onMouseEnter={() => setReading(true)}
      onMouseLeave={() => setReading(false)}
      onFocus={() => setReading(true)}
      onBlur={() => setReading(false)}
      className="border-b border-[#E9DFC9] bg-[#FFFCF5]"
    >
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 px-6 py-2.5">
        <Icon className={`h-5 w-5 shrink-0 ${icon}`} aria-hidden />
        <p className="min-w-0 flex-1 text-[13px] text-[#4B5263]">
          <span className="font-bold text-[#1E222D]">{title}</span>
          <span className="mx-2" aria-hidden>·</span>
          <span className="tabular-nums">{text}</span>
        </p>
        {!finished && <span className="text-[13px] font-bold tabular-nums text-[#1E222D]">{percent}%</span>}
        <Link href={link.href} className="inline-flex items-center gap-1 text-[13px] font-bold text-[#1F6F96] hover:underline">
          {link.label}
          <ArrowRight className="h-3.5 w-3.5" aria-hidden />
        </Link>
        {(!hasBatch || canDismissBatch(items)) && (
          <button
            type="button"
            onClick={hideProgress}
            title={finished ? 'Close' : 'Hide. Files already uploaded keep processing.'}
            className="inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-lg border border-[#1E222D] bg-[#FFFCF5] px-3 text-[12.5px] font-bold text-[#1E222D] hover:bg-[#FFF0C7]"
          >
            <X className="h-4 w-4" aria-hidden />
            {finished ? 'Close' : 'Hide'}
          </button>
        )}
      </div>
      <div className="h-1 w-full bg-[#E9DFC9]">
        <div className={`h-full transition-all duration-300 ${bar}`} style={{ width: `${finished ? 100 : Math.max(percent, 3)}%` }} />
      </div>
    </section>
  );
}
