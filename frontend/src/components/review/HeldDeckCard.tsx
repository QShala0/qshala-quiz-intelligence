'use client';

import { useEffect, useRef, useState } from 'react';
import { ChevronDown, ChevronUp } from 'lucide-react';
import { api } from '../../lib/api';
import { bringBackText, rerunText, type DeckView } from '../../lib/heldDecks';
import { explainHold } from '../../lib/holdReasons';
import { HeldDeckDetail, HeldDeckItem } from '../../lib/types';

export type DeckAction = 'admit' | 'salvage' | 'rerun' | 'defer' | 'discard';

export interface HeldDeckCardProps {
  deck: HeldDeckItem;
  view: DeckView;
  /** undefined while loading, null when loading failed */
  detail: HeldDeckDetail | null | undefined;
  isAdmin: boolean;
  busy: boolean;
  picked: boolean;
  onPick: (picked: boolean) => void;
  onAction: (action: DeckAction, deck: HeldDeckItem, candidateIds: string[]) => void;
  onRetry: () => void;
}

const plural = (n: number, one: string) => `${n} ${n === 1 ? one : `${one}s`}`;
const day = (iso: string) =>
  new Date(iso).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'Asia/Kolkata' });

const TILE = 'flex h-9 w-full items-center justify-center whitespace-nowrap rounded-lg border px-3 text-[13px] font-bold transition-colors';
const TILE_LOOK = {
  primary: 'border-[#1E222D] bg-[#1E222D] text-[#FFF9EA] hover:bg-[#2B3040]',
  plain: 'border-[#D8CBB0] bg-[#FFFCF5] text-[#1E222D] hover:bg-[#FFF6E0]',
  danger: 'border-[#C24138] bg-[#FFFCF5] text-[#C24138] hover:bg-[#C24138] hover:text-[#FFF9EA]',
} as const;

function ActionTile({ label, help, look = 'plain', disabled, onClick, href }: {
  label: string; help: string; look?: keyof typeof TILE_LOOK; disabled?: boolean; onClick?: () => void; href?: string;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      {href && !disabled ? (
        <a href={href} target="_blank" rel="noreferrer" className={`${TILE} ${TILE_LOOK[look]}`}>{label}</a>
      ) : (
        <button type="button" disabled={disabled} onClick={onClick} className={`${TILE} ${TILE_LOOK[look]} cursor-pointer disabled:pointer-events-none disabled:opacity-45`}>
          {label}
        </button>
      )}
      <p className="text-[11.5px] leading-snug text-[#686D7B]">{help}</p>
    </div>
  );
}

function PickAll({ checked, some, disabled, onChange }: { checked: boolean; some: boolean; disabled: boolean; onChange: () => void }) {
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (ref.current) ref.current.indeterminate = some && !checked;
  }, [some, checked]);
  return <input ref={ref} type="checkbox" checked={checked} disabled={disabled} onChange={onChange} className="h-4 w-4 accent-[#1E222D]" />;
}

export default function HeldDeckCard({ deck, view, detail, isAdmin, busy, picked, onPick, onAction, onRetry }: HeldDeckCardProps) {
  const [open, setOpen] = useState(true);
  // Remembers what was unticked, so everything that can be salvaged starts ticked, also after a re-run adds questions.
  const [unticked, setUnticked] = useState<ReadonlySet<string>>(new Set());

  const reasons = explainHold(deck);
  const candidates = detail?.candidates ?? [];
  const salvageable = candidates.filter((c) => c.salvageable && !c.salvaged_question_id).map((c) => c.id);
  const ticked = salvageable.filter((id) => !unticked.has(id));
  const active = view === 'held' || view === 'deferred';
  const locked = busy || !isAdmin;
  const noAnswer = candidates.filter((c) => !c.salvageable).length;

  const toggle = (id: string) =>
    setUnticked((prev) => {
      const next = new Set(prev);
      if (!next.delete(id)) next.add(id);
      return next;
    });

  return (
    <article data-testid="held-deck-card" aria-busy={busy} className="rounded-2xl border border-[#E9DFC9] bg-[#FFFCF5] shadow-sm">
      <header className="flex items-start gap-3 px-5 pt-4">
        {active && isAdmin && (
          <input
            type="checkbox"
            checked={picked}
            disabled={busy}
            onChange={(e) => onPick(e.target.checked)}
            aria-label={`Select ${deck.filename}`}
            className="mt-1 h-4 w-4 shrink-0 accent-[#1E222D]"
          />
        )}
        <div className="min-w-0 flex-1">
          <h3 className="break-words text-[15px] font-bold text-[#1E222D]">{deck.filename}</h3>
          <p className="text-[12.5px] tabular-nums text-[#686D7B]">
            {plural(deck.slide_count, 'slide')}, {plural(deck.candidate_count, 'question')} found, held {day(deck.held_at)}
          </p>
        </div>
      </header>

      <div className="space-y-4 px-5 pb-5 pt-3">
        {view === 'deferred' && (
          <p className="rounded-xl border border-[#9BD4ED] bg-[#E4F3FA] px-4 py-3 text-[13px] text-[#14445D]">
            <span className="font-bold">Deferred{deck.resolved_at ? ` ${day(deck.resolved_at)}` : ''}{deck.resolved_by ? ` by ${deck.resolved_by}` : ''}:</span>{' '}
            {deck.resolution}
          </p>
        )}
        {view === 'discarded' && (
          <p className="rounded-xl border border-[#D8CBB0] bg-[#F6F0E2] px-4 py-3 text-[13px] text-[#4B5263]">
            <span className="font-bold">Discarded{deck.resolved_at ? ` ${day(deck.resolved_at)}` : ''}{deck.resolved_by ? ` by ${deck.resolved_by}` : ''}.</span>{' '}
            {bringBackText(deck)}
          </p>
        )}
        {view === 'shadow' && (
          <p className="rounded-xl border border-[#D8CBB0] bg-[#F6F0E2] px-4 py-3 text-[13px] text-[#4B5263]">
            Recorded only. This deck was imported normally, so there is nothing to decide here.
          </p>
        )}

        <section aria-label="Why this deck is held" className="rounded-xl border border-[#F2C265] bg-[#FFF6E0] px-4 py-3.5">
          <h4 className="text-[12px] font-bold text-[#4B5263]">{active ? 'Why this deck is held' : 'Why this deck was held'}</h4>
          {reasons.map((r, i) => (
            <div key={r.code} className={i > 0 ? 'mt-4 border-t border-[#F2C265]/60 pt-4' : 'mt-1'}>
              <p className="text-[15px] font-bold text-[#1E222D]">{r.sentence}</p>
              {r.measurement && (
                <dl className="mt-2.5 grid gap-x-6 gap-y-2 text-[12.5px] sm:grid-cols-3">
                  {([['Measured', r.measurement.measured], ['Limit', r.measurement.limit], ['Off by', r.measurement.gap]] as const).map(([k, v]) => (
                    <div key={k}>
                      <dt className="text-[#686D7B]">{k}</dt>
                      <dd className="font-bold tabular-nums text-[#1E222D]">{v}</dd>
                    </div>
                  ))}
                </dl>
              )}
              <p className="mt-2.5 text-[13px] text-[#4B5263]"><span className="font-bold text-[#1E222D]">What it usually means:</span> {r.meaning}</p>
              {active && i === 0 && (
                <p className="mt-1 text-[13px] text-[#4B5263]"><span className="font-bold text-[#1E222D]">What to do:</span> {r.next}</p>
              )}
              <p className="mt-2 font-mono text-[11px] text-[#686D7B]">{r.code}</p>
            </div>
          ))}
        </section>

        {deck.last_rerun && active && (
          <p
            data-testid="rerun-result"
            className={`rounded-xl border px-4 py-3 text-[13px] ${deck.last_rerun.passes_gate ? 'border-emerald-200 bg-emerald-50 text-emerald-900' : 'border-[#9BD4ED] bg-[#E4F3FA] text-[#14445D]'}`}
          >
            <span className="font-bold">Re-run {day(deck.last_rerun.at)}.</span> {rerunText(deck.last_rerun)}
          </p>
        )}

        {active && (
          <section aria-label="Actions" className="grid gap-4 lg:grid-cols-[1fr_auto]">
            <div className="grid grid-cols-2 gap-x-3 gap-y-4 md:grid-cols-3 xl:grid-cols-5">
              <ActionTile
                label="Admit deck" look="primary" disabled={locked || deck.candidate_count === 0}
                onClick={() => onAction('admit', deck, [])}
                help={deck.candidate_count === 0 ? 'No questions stored, so nothing to import.' : 'The deck is fine: import every question as trusted.'}
              />
              <ActionTile
                label={`Salvage ${ticked.length} ticked`} disabled={locked || ticked.length === 0}
                onClick={() => onAction('salvage', deck, ticked)}
                help="Import only the ticked ones, into Needs Review."
              />
              <ActionTile
                label="Re-run" disabled={locked || !deck.quarantine_r2_key} onClick={() => onAction('rerun', deck, [])}
                help={deck.quarantine_r2_key ? 'Read the file again and refresh this card.' : 'No copy of the file was kept.'}
              />
              <ActionTile
                label={view === 'deferred' ? 'Edit reason' : 'Defer'} disabled={locked} onClick={() => onAction('defer', deck, [])}
                help={view === 'deferred' ? 'Change what this deck is waiting for.' : 'Park it until we can read this format.'}
              />
              <ActionTile
                label="Download" disabled={!deck.quarantine_r2_key} href={api.getHeldDeckSourceUrl(deck.id)}
                help={deck.quarantine_r2_key ? 'Open the original file to compare.' : 'No copy of the file was kept.'}
              />
            </div>
            <div className="border-t border-[#E9DFC9] pt-4 lg:w-40 lg:border-l lg:border-t-0 lg:pl-4 lg:pt-0">
              <ActionTile label="Discard" look="danger" disabled={locked} onClick={() => onAction('discard', deck, [])} help="Remove from this list. The file is kept." />
            </div>
          </section>
        )}
        {view === 'discarded' && deck.quarantine_r2_key && (
          <div className="w-44"><ActionTile label="Download" href={api.getHeldDeckSourceUrl(deck.id)} help="Get the file to upload it again." /></div>
        )}

        <section aria-label="Questions found" className="rounded-xl border border-[#E9DFC9]">
          <div className="flex min-h-11 items-center gap-3 px-4 py-2">
            {active && salvageable.length > 0 && open && (
              <label className="flex cursor-pointer items-center gap-2 text-[12.5px] text-[#4B5263]">
                <PickAll
                  checked={ticked.length === salvageable.length}
                  some={ticked.length > 0}
                  disabled={locked}
                  onChange={() => setUnticked(ticked.length === salvageable.length ? new Set(salvageable) : new Set())}
                />
                Select all
              </label>
            )}
            <p className="flex-1 text-[13px] font-bold tabular-nums text-[#1E222D]">
              {plural(deck.candidate_count, 'question')} found
              {noAnswer > 0 && <span className="font-normal text-[#686D7B]">, {noAnswer} without an answer</span>}
            </p>
            {deck.candidate_count > 0 && (
              <button
                type="button" onClick={() => setOpen(!open)} aria-expanded={open}
                className="inline-flex cursor-pointer items-center gap-1 text-[12.5px] font-bold text-[#1F6F96] hover:underline"
              >
                {open ? 'Collapse' : 'Show questions'}
                {open ? <ChevronUp className="h-4 w-4" aria-hidden /> : <ChevronDown className="h-4 w-4" aria-hidden />}
              </button>
            )}
          </div>

          {open && deck.candidate_count > 0 && (
            detail === undefined ? (
              <p className="border-t border-[#E9DFC9] px-4 py-3 text-[12.5px] text-[#686D7B]">Loading questions…</p>
            ) : detail === null ? (
              <p className="border-t border-[#E9DFC9] px-4 py-3 text-[12.5px] text-[#686D7B]">
                The questions could not be loaded.{' '}
                <button type="button" onClick={onRetry} className="cursor-pointer font-bold text-[#1F6F96] hover:underline">Try again</button>
              </p>
            ) : (
              <ul className="max-h-96 divide-y divide-[#E9DFC9] overflow-y-auto border-t border-[#E9DFC9]">
                {candidates.map((c) => {
                  const can = c.salvageable && !c.salvaged_question_id;
                  return (
                    <li key={c.id}>
                      <label className={`flex gap-3 px-4 py-2.5 text-[13px] ${active && can ? 'cursor-pointer hover:bg-[#FFF6E0]' : ''}`}>
                        {active && (
                          <input
                            type="checkbox" checked={can && !unticked.has(c.id)} disabled={!can || locked} onChange={() => toggle(c.id)}
                            aria-label={`Question ${c.position + 1}`} className="mt-0.5 h-4 w-4 shrink-0 accent-[#1E222D]"
                          />
                        )}
                        <span className="min-w-0 flex-1">
                          <span className="block break-words text-[#1E222D]">
                            <span className="font-bold tabular-nums">{c.position + 1}.</span> {c.question_text || '(no question text)'}
                          </span>
                          <span className={`block break-words ${c.answer_text ? 'text-[#4B5263]' : 'font-bold text-[#C24138]'}`}>
                            {c.answer_text ? `Answer: ${c.answer_text}` : active ? 'No answer found, so it cannot be salvaged' : 'No answer found'}
                          </span>
                        </span>
                        {c.slide_range && <span className="shrink-0 text-[12px] tabular-nums text-[#686D7B]">{c.slide_range}</span>}
                      </label>
                    </li>
                  );
                })}
              </ul>
            )
          )}
        </section>
      </div>
    </article>
  );
}
