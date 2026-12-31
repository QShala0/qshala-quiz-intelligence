'use client';

import { Suspense, useEffect, useState } from 'react';
import { useSearchParams } from 'next/navigation';
import NeedsReviewShell from '../../../components/review/NeedsReviewShell';
import { api } from '../../../lib/api';
import { HeldDeckItem } from '../../../lib/types';
import { EmptyState } from '../../../components/ui';

function ReviewDecksContent() {
  const searchParams = useSearchParams();
  const statusParam = searchParams.get('status');
  const statusFilter = statusParam === 'shadow' ? 'shadow' : 'held';

  const [decks, setDecks] = useState<HeldDeckItem[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    setLoading(true);
    api
      .listHeldDecks(statusFilter, controller.signal)
      .then((rows) => {
        if (active) setDecks(rows);
      })
      .catch(() => {
        if (active) setDecks([]);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
      controller.abort();
    };
  }, [statusFilter]);

  return (
    <NeedsReviewShell>
      {statusFilter === 'shadow' && (
        <div className="mb-4 rounded-xl border border-slate-300 bg-slate-50 px-4 py-3 text-[12.5px] font-medium text-slate-700">
          shadow — this deck ingested normally
        </div>
      )}
      {loading ? (
        <div className="rounded-xl border border-[#E9DFC9] bg-[#FFFCF5] p-8 text-center text-sm text-slate-500">
          Loading held decks…
        </div>
      ) : decks.length === 0 ? (
        <div className="rounded-xl border border-[#E9DFC9] bg-[#FFFCF5] p-8">
          <EmptyState
            pose="happy"
            title={statusFilter === 'shadow' ? 'No shadow runs recorded' : 'Nothing held'}
            hint={
              statusFilter === 'shadow'
                ? 'Shadow-mode deck observations (?status=shadow) will appear here without holding ingestion.'
                : 'Decks that fail a check will appear here before they reach the bank.'
            }
          />
        </div>
      ) : (
        <div className="rounded-xl border border-[#E9DFC9] bg-[#FFFCF5] divide-y divide-[#E9DFC9]">
          {decks.map((d) => (
            <div key={d.id} className="flex items-center justify-between gap-4 px-5 py-4 text-[13px]">
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <p className="font-semibold text-[#1E222D] truncate">{d.filename}</p>
                  {d.status === 'shadow' && (
                    <span className="inline-flex items-center rounded-full border border-slate-300 bg-slate-100 px-2.5 py-0.5 text-[11px] font-medium text-slate-700">
                      shadow — this deck ingested normally
                    </span>
                  )}
                </div>
                <p className="text-[12.5px] text-slate-600 mt-0.5">{d.reason_text}</p>
              </div>
              <span className="shrink-0 rounded-full border border-amber-300 bg-amber-50 px-2.5 py-0.5 text-[11px] font-semibold text-amber-900">
                {d.candidate_count} candidates
              </span>
            </div>
          ))}
        </div>
      )}
    </NeedsReviewShell>
  );
}

export default function ReviewDecksPage() {
  return (
    <Suspense
      fallback={
        <NeedsReviewShell>
          <div className="rounded-xl border border-[#E9DFC9] bg-[#FFFCF5] p-8 text-center text-sm text-slate-500">
            Loading held decks…
          </div>
        </NeedsReviewShell>
      }
    >
      <ReviewDecksContent />
    </Suspense>
  );
}
