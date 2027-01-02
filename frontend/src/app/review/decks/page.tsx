'use client';

import { Suspense, useCallback, useEffect, useState } from 'react';
import { useSearchParams } from 'next/navigation';
import NeedsReviewShell from '../../../components/review/NeedsReviewShell';
import { api } from '../../../lib/api';
import { HeldDeckDetail, HeldDeckItem, HeldDeckRerunResponse } from '../../../lib/types';
import { EmptyState, useConfirm, useToast } from '../../../components/ui';

function ReviewDecksContent() {
  const searchParams = useSearchParams();
  const statusParam = searchParams.get('status');
  const statusFilter = statusParam === 'shadow' ? 'shadow' : 'held';
  const toast = useToast();
  const confirm = useConfirm();

  const [state, setState] = useState<{ filter: string | null; rows: HeldDeckItem[] }>({
    filter: null,
    rows: [],
  });
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [detailMap, setDetailMap] = useState<Record<string, HeldDeckDetail>>({});
  const [rerunMap, setRerunMap] = useState<Record<string, HeldDeckRerunResponse>>({});
  const [busyId, setBusyId] = useState<string | null>(null);

  const loading = state.filter !== statusFilter;
  const decks = loading ? [] : state.rows;

  const refreshDecks = useCallback(() => {
    api
      .listHeldDecks(statusFilter)
      .then((rows) => setState({ filter: statusFilter, rows }))
      .catch(() => setState({ filter: statusFilter, rows: [] }));
  }, [statusFilter]);

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    api
      .listHeldDecks(statusFilter, controller.signal)
      .then((rows) => {
        if (active) setState({ filter: statusFilter, rows });
      })
      .catch(() => {
        if (active) setState({ filter: statusFilter, rows: [] });
      });
    return () => {
      active = false;
      controller.abort();
    };
  }, [statusFilter]);

  const toggleExpand = async (deckId: string) => {
    if (expandedId === deckId) {
      setExpandedId(null);
      return;
    }
    setExpandedId(deckId);
    if (!detailMap[deckId]) {
      try {
        const detail = await api.getHeldDeck(deckId);
        setDetailMap((prev) => ({ ...prev, [deckId]: detail }));
      } catch (err) {
        toast.error(err instanceof Error ? err.message : 'Could not load deck details');
      }
    }
  };

  const handleRerun = async (deckId: string) => {
    setBusyId(deckId);
    try {
      const res = await api.rerunHeldDeck(deckId);
      setRerunMap((prev) => ({ ...prev, [deckId]: res }));
      toast.info(
        `Re-run: ${res.now_clean} clean, ${res.still_failing} still failing, ${res.newly_held} newly held`
      );
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Re-run failed');
    } finally {
      setBusyId(null);
    }
  };

  const handleSalvageValid = async (deckId: string) => {
    const detail = detailMap[deckId] || (await api.getHeldDeck(deckId));
    const salvageableIds = detail.candidates.filter((c) => c.salvageable).map((c) => c.id);
    if (salvageableIds.length === 0) {
      toast.info('No salvageable candidates with answers in this deck.');
      return;
    }
    setBusyId(deckId);
    try {
      const res = await api.salvageHeldDeck(deckId, salvageableIds, 'Salvaged valid candidates from review queue');
      toast.success(`Salvaged ${res.salvaged_count} question(s) into Question Bank`);
      setExpandedId(null);
      refreshDecks();
      window.dispatchEvent(new Event('qshala:review-counts-changed'));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Salvage failed');
    } finally {
      setBusyId(null);
    }
  };

  const handleDiscard = async (deck: HeldDeckItem) => {
    const ok = await confirm({
      title: `Discard "${deck.filename}"?`,
      message: 'This marks the held deck as discarded without adding any questions to the Question Bank.',
      confirmLabel: 'Discard deck',
      cancelLabel: 'Keep',
      danger: true,
    });
    if (!ok) return;
    setBusyId(deck.id);
    try {
      await api.deleteHeldDeck(deck.id, 'Discarded from Needs Review -> Decks');
      toast.success(`Discarded ${deck.filename}`);
      setExpandedId(null);
      refreshDecks();
      window.dispatchEvent(new Event('qshala:review-counts-changed'));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Discard failed');
    } finally {
      setBusyId(null);
    }
  };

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
          {decks.map((d) => {
            const isExpanded = expandedId === d.id;
            const detail = detailMap[d.id];
            const rerun = rerunMap[d.id];
            const isBusy = busyId === d.id;

            return (
              <div key={d.id} className="px-5 py-4 text-[13px] space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-4">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <p className="font-semibold text-[#1E222D] truncate">{d.filename}</p>
                      <span className="inline-flex items-center rounded border border-amber-300 bg-amber-50 px-2 py-0.5 text-[11px] font-mono font-semibold text-amber-900">
                        {d.reason_code}
                      </span>
                      {d.status === 'shadow' && (
                        <span className="inline-flex items-center rounded-full border border-slate-300 bg-slate-100 px-2.5 py-0.5 text-[11px] font-medium text-slate-700">
                          shadow — this deck ingested normally
                        </span>
                      )}
                    </div>
                    <p className="text-[12.5px] text-slate-600 mt-0.5">
                      {d.reason_text} · {d.slide_count} {d.slide_count === 1 ? 'slide' : 'slides'}
                    </p>
                  </div>

                  <div className="flex flex-wrap items-center gap-2 shrink-0">
                    <span className="rounded-full border border-amber-300 bg-amber-50 px-2.5 py-0.5 text-[11px] font-semibold text-amber-900">
                      {d.candidate_count} {d.candidate_count === 1 ? 'candidate' : 'candidates'}
                    </span>
                    <button
                      type="button"
                      onClick={() => toggleExpand(d.id)}
                      className="rounded-lg border border-[#D8CBB0] bg-white px-2.5 py-1 text-[12px] font-semibold text-[#1E222D] hover:bg-[#FFF6E0] cursor-pointer"
                    >
                      {isExpanded ? 'Hide details' : 'Inspect'}
                    </button>
                    {d.status !== 'shadow' && (
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => handleDiscard(d)}
                        className="rounded-lg border border-rose-200 bg-rose-50 px-2.5 py-1 text-[12px] font-semibold text-rose-700 hover:bg-rose-100 disabled:opacity-50 cursor-pointer"
                      >
                        Discard
                      </button>
                    )}
                  </div>
                </div>

                {isExpanded && (
                  <div className="rounded-lg border border-[#E9DFC9] bg-white p-3.5 space-y-3">
                    {d.status !== 'shadow' && (
                      <div className="flex flex-wrap items-center gap-2">
                        {d.quarantine_r2_key && (
                          <>
                            <a
                              href={api.getHeldDeckSourceUrl(d.id)}
                              target="_blank"
                              rel="noreferrer"
                              className="rounded-lg border border-[#D8CBB0] bg-[#FFFCF5] px-2.5 py-1 text-[12px] font-semibold text-[#1E222D] hover:bg-[#FFF6E0]"
                            >
                              Download Source
                            </a>
                            <button
                              type="button"
                              disabled={isBusy}
                              onClick={() => handleRerun(d.id)}
                              className="rounded-lg border border-sky-200 bg-sky-50 px-2.5 py-1 text-[12px] font-semibold text-sky-800 hover:bg-sky-100 disabled:opacity-50 cursor-pointer"
                            >
                              Re-run Gate
                            </button>
                          </>
                        )}
                        {detail && detail.candidates.some((c) => c.salvageable) && (
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => handleSalvageValid(d.id)}
                            className="rounded-lg border border-emerald-200 bg-emerald-50 px-2.5 py-1 text-[12px] font-semibold text-emerald-800 hover:bg-emerald-100 disabled:opacity-50 cursor-pointer"
                          >
                            Salvage Valid ({detail.candidates.filter((c) => c.salvageable).length})
                          </button>
                        )}
                      </div>
                    )}

                    {rerun && (
                      <div className="rounded border border-sky-200 bg-sky-50/70 px-3 py-2 text-[12px] text-sky-900">
                        Re-run diff ({rerun.parser_version}): {rerun.now_clean} clean · {rerun.still_failing} still failing · {rerun.newly_held} newly held · {rerun.changed_unmatched} changed
                      </div>
                    )}

                    {!detail ? (
                      <p className="text-[12px] text-slate-500">Loading candidate rows…</p>
                    ) : detail.candidates.length === 0 ? (
                      <p className="text-[12px] text-slate-500">0 extracted question candidates stored.</p>
                    ) : (
                      <div className="divide-y divide-slate-100 max-h-72 overflow-y-auto">
                        {detail.candidates.map((c) => (
                          <div key={c.id} className="py-2 space-y-0.5 text-[12px]">
                            <div className="flex items-center justify-between gap-2">
                              <span className="font-semibold text-slate-800">
                                #{c.position + 1} {c.slide_range ? `(${c.slide_range})` : ''}
                              </span>
                              <span
                                className={`rounded px-1.5 py-0.5 text-[10.5px] font-semibold ${
                                  c.salvageable
                                    ? 'bg-emerald-50 text-emerald-700'
                                    : 'bg-rose-50 text-rose-700'
                                }`}
                              >
                                {c.salvageable ? 'Salvageable' : 'Missing answer'}
                              </span>
                            </div>
                            <p className="text-slate-700">{c.question_text || '(empty question)'}</p>
                            <p className="text-slate-500">Answer: {c.answer_text || '(missing)'}</p>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })}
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
