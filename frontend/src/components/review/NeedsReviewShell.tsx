'use client';

import { useEffect, useState } from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { api } from '../../lib/api';
import { NeedsReviewCounts } from '../../lib/types';

interface NeedsReviewShellProps {
  children: React.ReactNode;
}

export default function NeedsReviewShell({ children }: NeedsReviewShellProps) {
  const pathname = usePathname();
  const [counts, setCounts] = useState<NeedsReviewCounts | null>(null);
  const [countsUnavailable, setCountsUnavailable] = useState(false);

  useEffect(() => {
    let active = true;
    const controller = new AbortController();

    const load = () => {
      api
        .getNeedsReviewCounts(controller.signal)
        .then((res) => {
          if (active) {
            setCounts(res);
            setCountsUnavailable(false);
          }
        })
        .catch(() => {
          if (active) setCountsUnavailable(true);
        });
    };

    load();
    window.addEventListener('qshala:review-counts-changed', load);
    return () => {
      active = false;
      controller.abort();
      window.removeEventListener('qshala:review-counts-changed', load);
    };
  }, []);

  const isDecksTab = pathname.startsWith('/review/decks');
  const qCount = counts?.questions_count ?? 0;
  const dCount = counts?.held_decks_count ?? 0;

  return (
    <div className="p-6 sm:p-8 lg:p-10 max-w-7xl mx-auto space-y-6">
      <div className="border-b border-slate-200/70 pb-4 space-y-3">
        <div>
          <h1 className="text-[28px] sm:text-[32px] font-bold tracking-tight text-slate-900 leading-tight">
            Needs Review
          </h1>
          <p className="mt-1 text-[14px] text-slate-600 tabular-nums" data-testid="needs-review-summary">
            {counts
              ? `${qCount.toLocaleString()} ${qCount === 1 ? 'question' : 'questions'} · ${dCount.toLocaleString()} ${dCount === 1 ? 'deck' : 'decks'}`
              : countsUnavailable
                ? 'Sign in to view review counts'
                : 'Loading review counts…'}
          </p>
        </div>

        <nav className="flex items-center gap-1 border-b border-transparent -mb-4" aria-label="Needs Review sections">
          <Link
            href="/review/questions"
            className={`px-4 py-2 text-[13.5px] font-semibold border-b-2 transition-colors ${
              !isDecksTab
                ? 'border-amber-500 text-slate-900'
                : 'border-transparent text-slate-500 hover:text-slate-800'
            }`}
          >
            Questions
          </Link>
          <Link
            href="/review/decks"
            className={`px-4 py-2 text-[13.5px] font-semibold border-b-2 transition-colors inline-flex items-center gap-2 ${
              isDecksTab
                ? 'border-amber-500 text-slate-900'
                : 'border-transparent text-slate-500 hover:text-slate-800'
            }`}
          >
            <span>Decks</span>
            {counts && dCount > 0 && (
              <span className="rounded-full bg-amber-100 px-1.5 py-0.5 text-[10.5px] font-bold leading-none text-amber-900">
                {dCount}
              </span>
            )}
          </Link>
        </nav>
      </div>

      <div>{children}</div>
    </div>
  );
}
