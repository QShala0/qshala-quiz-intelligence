'use client';

import { Suspense, useCallback, useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import HeldDeckCard, { type DeckAction } from '../../../components/review/HeldDeckCard';
import NeedsReviewShell from '../../../components/review/NeedsReviewShell';
import ReasonDialog, { type ReasonRequest } from '../../../components/review/ReasonDialog';
import { Button, EmptyState, useConfirm, useToast } from '../../../components/ui';
import { useIsAdmin } from '../../../context/AuthContext';
import { api } from '../../../lib/api';
import { bringBackText, bulkText, rerunText, runOnDecks, VIEW_STATUS, viewFromParam, type DeckView } from '../../../lib/heldDecks';
import { HeldDeckDetail, HeldDeckItem } from '../../../lib/types';

const DETAIL_LOADS_AT_ONCE = 4;

const TABS: { view: DeckView; label: string; href: string }[] = [
  { view: 'held', label: 'To review', href: '/review/decks' },
  { view: 'deferred', label: 'Deferred', href: '/review/decks?status=deferred' },
  { view: 'discarded', label: 'Removed', href: '/review/decks?status=discarded' },
];

const EMPTY: Record<DeckView, { title: string; hint: string }> = {
  held: { title: 'Nothing held', hint: 'Decks that fail a check will appear here before they reach the bank.' },
  deferred: { title: 'Nothing deferred', hint: 'Decks you park because we cannot read their format yet wait here for another try.' },
  discarded: { title: 'Nothing removed', hint: 'Removed decks are listed here, with the file if we kept one.' },
  shadow: { title: 'No shadow runs recorded', hint: 'In shadow mode, decks that would have been held are recorded here and still imported.' },
};

const message = (err: unknown, fallback: string) => (err instanceof Error ? err.message : fallback);
const decksWord = (n: number) => `${n} ${n === 1 ? 'deck' : 'decks'}`;

function ReviewDecksContent() {
  const view = viewFromParam(useSearchParams().get('status'));
  const toast = useToast();
  const confirm = useConfirm();
  const isAdmin = useIsAdmin();

  const [state, setState] = useState<{ view: DeckView | null; rows: HeldDeckItem[]; failed?: boolean }>({ view: null, rows: [] });
  const [details, setDetails] = useState<Record<string, HeldDeckDetail | null>>({});
  const [picked, setPicked] = useState<ReadonlySet<string>>(new Set());
  const [busy, setBusy] = useState<ReadonlySet<string>>(new Set());
  const [bulk, setBulk] = useState<{ label: string; index: number; total: number; name: string } | null>(null);
  const [dialog, setDialog] = useState<(ReasonRequest & { key: number }) | null>(null);
  const [reload, setReload] = useState(0);
  const stopBulk = useRef(false);
  const dialogKey = useRef(0);

  const loading = state.view !== view;
  const decks = loading ? [] : state.rows;
  const selected = decks.filter((d) => picked.has(d.id));

  const loadDetail = useCallback(async (id: string, signal?: AbortSignal) => {
    try {
      const detail = await api.getHeldDeck(id, signal);
      setDetails((prev) => ({ ...prev, [id]: detail }));
    } catch {
      if (!signal?.aborted) setDetails((prev) => ({ ...prev, [id]: null }));
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    (async () => {
      let rows: HeldDeckItem[];
      try {
        rows = await api.listHeldDecks(VIEW_STATUS[view], signal);
      } catch {
        if (!signal.aborted) setState({ view, rows: [], failed: true });
        return;
      }
      if (signal.aborted) return;
      setState({ view, rows });
      // Cards are open from the start, so their questions load by themselves, a few decks at a time.
      const queue = rows.filter((d) => d.candidate_count > 0).map((d) => d.id);
      const worker = async () => {
        for (let id = queue.shift(); id && !signal.aborted; id = queue.shift()) await loadDetail(id, signal);
      };
      await Promise.all(Array.from({ length: DETAIL_LOADS_AT_ONCE }, worker));
    })();
    return () => controller.abort();
  }, [view, reload, loadDetail]);

  const changed = () => {
    setReload((n) => n + 1);
    window.dispatchEvent(new Event('qshala:review-counts-changed'));
  };

  const askReason = (request: ReasonRequest) => setDialog({ ...request, key: ++dialogKey.current });

  const runOne = async (deck: HeldDeckItem, work: () => Promise<string>, fallback: string) => {
    setBusy((prev) => new Set(prev).add(deck.id));
    try {
      toast.success(await work());
    } catch (err) {
      toast.error(message(err, fallback));
    } finally {
      setBusy((prev) => {
        const next = new Set(prev);
        next.delete(deck.id);
        return next;
      });
      changed();        // also after an error: someone else may have resolved the deck
    }
  };

  const runBulk = async (label: string, doneWord: string, rows: HeldDeckItem[], action: (d: HeldDeckItem) => Promise<unknown>) => {
    stopBulk.current = false;
    setBusy(new Set(rows.map((d) => d.id)));
    const result = await runOnDecks(
      rows, action,
      (index, deck) => setBulk({ label, index, total: rows.length, name: deck.filename }),
      () => stopBulk.current,
    );
    setBulk(null);
    setBusy(new Set());
    setPicked(new Set());
    if (result.failed.length) toast.error(bulkText(doneWord, result));
    else toast.success(bulkText(doneWord, result));
    changed();
  };

  const onAction = async (action: DeckAction, deck: HeldDeckItem, candidateIds: string[]) => {
    if (action === 'admit') {
      const missing = details[deck.id]?.candidates.filter((c) => !c.salvageable).length ?? 0;
      askReason({
        title: 'Admit this deck?',
        message: (
          <>
            {deck.candidate_count === 1 ? 'The 1 question' : `All ${deck.candidate_count} questions`} from <b>{deck.filename}</b>{' '}
            {deck.candidate_count === 1 ? 'goes' : 'go'} into the Question Bank as trusted, without the review flag.
            {missing > 0 && ` ${missing} without an answer will still wait in Needs Review until someone adds it.`}
          </>
        ),
        label: 'Why is the deck fine?',
        placeholder: 'For example: real quiz, each question covers two slides',
        confirmLabel: 'Admit deck',
        onConfirm: (reason) => runOne(deck, async () => {
          const r = await api.admitHeldDeck(deck.id, reason);
          return [
            `Admitted ${r.admitted_count} ${r.admitted_count === 1 ? 'question' : 'questions'}`,
            ...(r.already_in_bank ? [`${r.already_in_bank} already in the bank`] : []),
            ...(r.needs_review_count ? [`${r.needs_review_count} still need an answer or a topic in Needs Review`] : []),
          ].join(', ');
        }, 'The deck could not be admitted'),
      });
    } else if (action === 'salvage') {
      const left = deck.candidate_count - candidateIds.length;
      const ok = await confirm({
        title: `Keep ${candidateIds.length} ${candidateIds.length === 1 ? 'question' : 'questions'}?`,
        message: `They go into the bank marked Needs Review. ${left > 0 ? `The other ${left} will not be imported. ` : ''}The deck then leaves this list.`,
        confirmLabel: 'Keep',
      });
      if (!ok) return;
      await runOne(deck, async () => {
        const r = await api.salvageHeldDeck(deck.id, candidateIds, 'Salvaged ticked questions from Needs Review');
        return `Kept ${r.salvaged_count} ${r.salvaged_count === 1 ? 'question' : 'questions'} for Needs Review`;
      }, 'The questions could not be imported');
    } else if (action === 'rerun') {
      await runOne(deck, async () => rerunText(await api.rerunHeldDeck(deck.id)), 'The file could not be read again');
    } else if (action === 'defer') {
      askDefer([deck], deck.status === 'deferred' ? deck.resolution ?? '' : '');
    } else {
      await askDiscard([deck]);
    }
  };

  const askDefer = (rows: HeldDeckItem[], initial = '') =>
    askReason({
      title: rows.length === 1 ? 'Defer this deck?' : `Defer ${decksWord(rows.length)}?`,
      message: 'Deferred decks leave the review list and wait under Deferred. Nothing is imported or lost. Try them again once the format can be read.',
      label: 'What are they waiting for?',
      placeholder: 'For example: LVC rounds are not read correctly yet',
      confirmLabel: 'Defer',
      initial,
      onConfirm: (reason) =>
        rows.length === 1
          ? runOne(rows[0], async () => {
              await api.deferHeldDeck(rows[0].id, reason);
              return `Deferred ${rows[0].filename}`;
            }, 'The deck could not be deferred')
          : runBulk('Deferring', 'Deferred', rows, (d) => api.deferHeldDeck(d.id, reason)),
    });

  const askDiscard = async (rows: HeldDeckItem[]) => {
    const withoutFile = rows.filter((d) => !d.quarantine_r2_key).length;
    const ok = await confirm({
      title: rows.length === 1 ? `Remove "${rows[0].filename}"?` : `Remove ${decksWord(rows.length)}?`,
      message: (
        <>
          <p>This takes {rows.length === 1 ? 'the deck' : 'them'} off the review list and adds no questions to the bank. It does not delete the record: {rows.length === 1 ? 'the deck moves' : 'the decks move'} to Removed.</p>
          <p className="mt-2">
            {rows.length === 1
              ? bringBackText(rows[0])
              : `You can bring a deck back by downloading its file from Removed and uploading it again.${withoutFile ? ` For ${withoutFile} of them we have no copy of the file.` : ''}`}
          </p>
        </>
      ),
      confirmLabel: rows.length === 1 ? 'Remove deck' : `Remove ${decksWord(rows.length)}`,
      cancelLabel: 'Keep',
    });
    if (!ok) return;
    const discard = (d: HeldDeckItem) => api.deleteHeldDeck(d.id, 'Discarded from Needs Review');
    if (rows.length > 1) await runBulk('Removing', 'Removed', rows, discard);
    else await runOne(rows[0], async () => {
      await discard(rows[0]);
      return `Removed ${rows[0].filename}. It is listed under Removed.`;
    }, 'The deck could not be removed');
  };

  const rerunMany = (rows: HeldDeckItem[]) => {
    const readable = rows.filter((d) => d.quarantine_r2_key);
    if (readable.length === 0) {
      toast.info('No copy of these files was kept, so they cannot be read again.');
      return;
    }
    runBulk('Trying again:', 'Tried again:', readable, (d) => api.rerunHeldDeck(d.id));
  };

  const canPick = isAdmin && (view === 'held' || view === 'deferred') && decks.length > 0;
  const allPicked = decks.length > 0 && selected.length === decks.length;

  return (
    <NeedsReviewShell>
      <div className="space-y-4">
        <nav aria-label="Deck lists" className="flex flex-wrap items-center gap-1 border-b border-[#E9DFC9]">
          {TABS.map((t) => (
            <Link
              key={t.view} href={t.href} aria-current={view === t.view ? 'page' : undefined} onClick={() => setPicked(new Set())}
              className={`-mb-px border-b-2 px-4 py-2 text-[13.5px] ${view === t.view ? 'border-[#F8B42C] font-bold text-[#1E222D]' : 'border-transparent font-semibold text-[#686D7B] hover:text-[#1E222D]'}`}
            >
              {t.label}{view === t.view && !loading ? ` (${decks.length})` : ''}
            </Link>
          ))}
        </nav>

        {!isAdmin && decks.length > 0 && (
          <p className="text-[13px] text-[#4B5263]">You can read held decks. Only an admin can admit, keep, try again, defer or remove them.</p>
        )}

        {canPick && (
          <div className="flex min-h-14 flex-wrap items-center gap-3 rounded-2xl border border-[#E9DFC9] bg-[#FFFCF5] px-5 py-2.5" data-testid="bulk-bar">
            {bulk ? (
              <>
                <p role="status" className="min-w-0 flex-1 truncate text-[13px] tabular-nums text-[#4B5263]">
                  <b className="text-[#1E222D]">{bulk.label} {bulk.index + 1} of {bulk.total}</b> {bulk.name}
                </p>
                <Button size="sm" variant="secondary" onClick={() => { stopBulk.current = true; }}>Stop after this one</Button>
              </>
            ) : (
              <>
                <label className="flex flex-1 cursor-pointer items-center gap-2.5 text-[13px] text-[#4B5263]">
                  <input
                    type="checkbox" checked={allPicked} className="h-4 w-4 accent-[#1E222D]"
                    onChange={() => setPicked(allPicked ? new Set() : new Set(decks.map((d) => d.id)))}
                  />
                  {selected.length > 0 ? <b className="tabular-nums text-[#1E222D]">{decksWord(selected.length)} selected</b> : 'Select all decks'}
                </label>
                {selected.length > 0 ? (
                  <>
                    <Button size="sm" variant="secondary" onClick={() => rerunMany(selected)}>Try again</Button>
                    <Button size="sm" variant="secondary" onClick={() => askDefer(selected)}>{view === 'deferred' ? 'Edit reason' : 'Defer'}</Button>
                    <span className="mx-1 h-6 w-px bg-[#D8CBB0]" aria-hidden />
                    <Button size="sm" variant="secondary" onClick={() => askDiscard(selected)}>Remove</Button>
                  </>
                ) : view === 'deferred' ? (
                  <Button size="sm" onClick={() => rerunMany(decks)}>Try all again</Button>
                ) : null}
              </>
            )}
          </div>
        )}

        {loading ? (
          <p className="rounded-2xl border border-[#E9DFC9] bg-[#FFFCF5] p-8 text-center text-sm text-[#686D7B]">Loading decks…</p>
        ) : state.failed ? (
          <div className="space-y-3 rounded-2xl border border-[#E9DFC9] bg-[#FFFCF5] p-8 text-center text-sm text-[#4B5263]">
            <p>The list could not be loaded.</p>
            <Button size="sm" variant="secondary" onClick={() => setReload((n) => n + 1)}>Try again</Button>
          </div>
        ) : decks.length === 0 ? (
          <div className="rounded-2xl border border-[#E9DFC9] bg-[#FFFCF5] p-8">
            <EmptyState pose="happy" title={EMPTY[view].title} hint={EMPTY[view].hint} />
          </div>
        ) : (
          decks.map((d) => (
            <HeldDeckCard
              key={d.id}
              deck={d}
              view={view}
              detail={details[d.id]}
              isAdmin={isAdmin}
              busy={busy.has(d.id)}
              picked={picked.has(d.id)}
              onPick={(on) => setPicked((prev) => {
                const next = new Set(prev);
                if (on) next.add(d.id);
                else next.delete(d.id);
                return next;
              })}
              onAction={onAction}
              onRetry={() => loadDetail(d.id)}
            />
          ))
        )}
      </div>
      {dialog && <ReasonDialog key={dialog.key} request={dialog} onClose={() => setDialog(null)} />}
    </NeedsReviewShell>
  );
}

export default function ReviewDecksPage() {
  return (
    <Suspense fallback={<NeedsReviewShell><p className="p-8 text-center text-sm text-[#686D7B]">Loading decks…</p></NeedsReviewShell>}>
      <ReviewDecksContent />
    </Suspense>
  );
}
