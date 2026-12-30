'use client';

import { LvcPayload, LvcSet, ladderText, lvcClueAnswers } from '../../lib/formatPayloads';

interface Props {
  payload: LvcPayload;
  getImageSrc: (url: string) => string;
  handleImgError: (url: string) => void;
  setPreviewImage: (url: string) => void;
}

function Thumb({ url, alt, getImageSrc, handleImgError, setPreviewImage }: { url: string; alt: string } & Omit<Props, 'payload'>) {
  return (
    <button type="button" onClick={() => setPreviewImage(url)} className="shrink-0 overflow-hidden rounded-md border border-indigo-200 bg-white cursor-pointer">
      <img loading="lazy" decoding="async" src={getImageSrc(url)} onError={() => handleImgError(url)} alt={alt} className="h-14 w-20 object-contain" />
    </button>
  );
}

function setLabel(st: LvcSet, single: boolean): string {
  const pts = st.points != null ? ladderText(st.points, st.wrong ?? null) : '';
  if (single && !pts) return 'Clues';
  return `Set ${st.set_no}${pts ? ` · ${pts}` : ''}`;
}

// Long Visual Connect: every set with its clues and each clue's own answer, then the theme. Shown all at once, like
// the other format views: the card is for reading and curating a round, not for playing it.
export default function LvcView({ payload, getImageSrc, handleImgError, setPreviewImage }: Props) {
  const sets = payload.sets.filter((st) => st.clues.length > 0);
  const total = sets.reduce((n, st) => n + st.clues.length, 0);
  const thumbProps = { getImageSrc, handleImgError, setPreviewImage };
  const cover = lvcClueAnswers(payload);
  return (
    <div className="space-y-2 mt-1" data-testid="lvc-view">
      <div className="text-[11.5px] text-slate-500">
        {total} clues in {sets.length} set{sets.length === 1 ? '' : 's'}
        {payload.stated_clue_count != null && payload.stated_clue_count !== total && (
          <span className="ml-1 font-semibold text-amber-700">(rules say {payload.stated_clue_count})</span>
        )}
      </div>
      {(cover === 'NONE' || cover === 'PICTURE_ONLY') && (
        <div className="rounded-md border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-[11.5px] text-amber-800" data-testid="lvc-no-clue-answers">
          {cover === 'NONE'
            ? 'Per-clue answers are not available for this round: only the theme answer.'
            : 'Per-clue answers are pictures only (no text) for this round.'}
        </div>
      )}
      {sets.map((st) => (
        <div key={st.set_no} className="rounded-lg border border-indigo-200 bg-indigo-50/60 px-3 py-2">
          <span className="mb-1.5 inline-block rounded bg-indigo-200 px-2 py-0.5 font-mono text-[11px] font-bold text-indigo-900">
            {setLabel(st, sets.length === 1)}
          </span>
          <ol className="space-y-1.5">
            {st.clues.map((c) => (
              <li key={c.n} className="flex items-start gap-2.5 text-[12.5px]">
                <span className="shrink-0 w-6 text-right font-mono font-bold text-indigo-800">{c.n}.</span>
                <div className="flex min-w-0 flex-1 flex-wrap items-start gap-1.5">
                  {c.images.slice(0, 3).map((img) => <Thumb key={img} url={img} alt={`Clue ${c.n}`} {...thumbProps} />)}
                  {c.text && <span className="min-w-0 flex-1 leading-snug text-slate-800">{c.text}</span>}
                  {!c.text && c.images.length === 0 && <span className="text-slate-400">(no picture or text)</span>}
                </div>
                <div className="flex shrink-0 items-start gap-1.5 text-right">
                  {(c.answer_images || []).slice(0, 1).map((img) => <Thumb key={img} url={img} alt={`Answer ${c.n}`} {...thumbProps} />)}
                  <span className="max-w-[10rem] font-semibold text-slate-900">{c.answer || ((c.answer_images || []).length ? '' : '—')}</span>
                </div>
              </li>
            ))}
          </ol>
        </div>
      ))}
      <div className="text-[12.5px]" data-testid="lvc-answer">
        <span className="font-bold text-indigo-800">Theme:</span> <span className="font-semibold text-slate-900">{payload.theme_answer}</span>
      </div>
    </div>
  );
}
