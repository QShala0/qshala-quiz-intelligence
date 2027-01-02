'use client';

import { useEffect, useState } from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { HelpCircle, Layers } from 'lucide-react';
import ImportTabsBar from '../ImportTabsBar';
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
    <div className="p-6 sm:p-8 lg:p-10 max-w-6xl mx-auto space-y-6">
      {/* Import parent header + 3-way sub-tabs */}
      <div className="space-y-4">
        <div>
          <h1 className="text-[28px] sm:text-[32px] font-bold tracking-tight text-slate-900 leading-tight">
            Upload Center
          </h1>
          <p className="mt-1 text-[14px] text-slate-500 font-normal leading-relaxed">
            Upload presentation decks from your computer, import from SharePoint, or review held questions and decks.
          </p>
        </div>

        <ImportTabsBar activeTab="review" />
      </div>

      <div className="border-b border-[#E9DFC9] pb-5 space-y-4">
        <div className="flex flex-col gap-1">
          <p className="text-[14px] text-[#4B5263] tabular-nums" data-testid="needs-review-summary">
            {counts
              ? `${qCount.toLocaleString()} ${qCount === 1 ? 'question' : 'questions'} · ${dCount.toLocaleString()} ${dCount === 1 ? 'deck' : 'decks'}`
              : countsUnavailable
                ? 'Sign in to view review counts'
                : 'Loading review counts…'}
          </p>
        </div>

        <div className="flex flex-col gap-2.5 sm:flex-row sm:items-center sm:justify-between">
          <nav
            className="inline-flex flex-wrap items-center gap-1.5 rounded-2xl border border-[#D8CBB0] bg-[#FFFCF5] p-1.5 shadow-sm w-fit"
            aria-label="Needs Review sections"
          >
            <Link
              href="/review/questions"
              aria-current={!isDecksTab ? 'page' : undefined}
              className={`inline-flex items-center gap-2.5 rounded-xl border px-4 py-2 text-[14px] transition-all ${
                !isDecksTab
                  ? 'border-[#F8B42C] bg-[#FFF0C7] font-bold text-[#1E222D] shadow-xs'
                  : 'border-transparent font-semibold text-[#4B5263] hover:bg-[#FFF6E0] hover:text-[#1E222D]'
              }`}
            >
              <HelpCircle className="h-4 w-4 shrink-0" />
              <span>Questions</span>
              <span
                className={`rounded-full px-2 py-0.5 text-[11.5px] font-bold tabular-nums leading-none ${
                  !isDecksTab
                    ? 'bg-[#FFFCF5] text-[#1E222D] border border-[#F8B42C]/50'
                    : 'bg-[#E9DFC9]/70 text-[#4B5263]'
                }`}
              >
                {counts ? qCount.toLocaleString() : '—'}
              </span>
            </Link>

            <Link
              href="/review/decks"
              aria-current={isDecksTab ? 'page' : undefined}
              className={`inline-flex items-center gap-2.5 rounded-xl border px-4 py-2 text-[14px] transition-all ${
                isDecksTab
                  ? 'border-[#F8B42C] bg-[#FFF0C7] font-bold text-[#1E222D] shadow-xs'
                  : 'border-transparent font-semibold text-[#4B5263] hover:bg-[#FFF6E0] hover:text-[#1E222D]'
              }`}
            >
              <Layers className="h-4 w-4 shrink-0" />
              <span>Decks</span>
              <span
                className={`rounded-full px-2 py-0.5 text-[11.5px] font-bold tabular-nums leading-none ${
                  isDecksTab
                    ? 'bg-[#FFFCF5] text-[#1E222D] border border-[#F8B42C]/50'
                    : dCount > 0
                      ? 'bg-[#FFF0C7] text-[#1E222D] border border-[#F8B42C]/60'
                      : 'bg-[#E9DFC9]/70 text-[#4B5263]'
                }`}
              >
                {counts ? dCount.toLocaleString() : '—'}
              </span>
            </Link>
          </nav>

          <p className="text-[12.5px] text-[#686D7B]">
            {isDecksTab
              ? 'Whole decks stopped before entering the bank.'
              : 'Individual bank questions flagged for format, answer, or media checks.'}
          </p>
        </div>
      </div>

      <div>{children}</div>
    </div>
  );
}
