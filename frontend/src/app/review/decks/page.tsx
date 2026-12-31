'use client';

import { useEffect, useState } from 'react';
import NeedsReviewShell from '../../../components/review/NeedsReviewShell';
import { api } from '../../../lib/api';
import { HeldDeckItem } from '../../../lib/types';
import { EmptyState } from '../../../components/ui';

export default function ReviewDecksPage() {
  const [decks, setDecks] = useState<HeldDeckItem[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    api
      .listHeldDecks('held', controller.signal)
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
  }, []);

  return (
    <NeedsReviewShell>
      {loading ? (
        <div className="rounded-xl border border-[#E9DFC9] bg-[#FFFCF5] p-8 text-center text-sm text-slate-500">
          Loading held decks…
        </div>
      ) : decks.length === 0 ? (
        <div className="rounded-xl border border-[#E9DFC9] bg-[#FFFCF5] p-8">
          <EmptyState
            pose="happy"
            title="Nothing held"
            hint="Decks that fail a check will appear here before they reach the bank."
          />
        </div>
      ) : (
        <div className="rounded-xl border border-[#E9DFC9] bg-[#FFFCF5] divide-y divide-[#E9DFC9]">
          {decks.map((d) => (
            <div key={d.id} className="flex items-center justify-between gap-4 px-5 py-4 text-[13px]">
              <div className="min-w-0">
                <p className="font-semibold text-[#1E222D] truncate">{d.filename}</p>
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
