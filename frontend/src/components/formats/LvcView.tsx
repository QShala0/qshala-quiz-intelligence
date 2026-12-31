'use client';

import {
  LvcPayload, LvcSet, formatLvcClueParts, ladderText, lvcClueAnswers,
} from '../../lib/formatPayloads';

interface Props {
  payload: LvcPayload;
  getImageSrc: (url: string) => string;
  handleImgError: (url: string) => void;
  setPreviewImage: (url: string) => void;
}

function Thumb({ url, alt, getImageSrc, handleImgError, setPreviewImage }: { url: string; alt: string } & Omit<Props, 'payload'>) {
  return (
    <button
      type="button"
      onClick={() => setPreviewImage(url)}
      className="shrink-0 overflow-hidden rounded-md border border-indigo-200/90 bg-white hover:border-indigo-400 transition-colors cursor-pointer"
      title={`${alt} — click to enlarge`}
    >
      <img loading="lazy" decoding="async" src={getImageSrc(url)} onError={() => handleImgError(url)} alt={alt} className="h-14 w-20 object-contain" />
    </button>
  );
}

function setLabel(st: LvcSet, single: boolean): string {
  const pts = st.points != null ? ladderText(st.points, st.wrong ?? null) : '';
  if (single && !pts) return 'Clues';
  return `Set ${st.set_no}${pts ? ` · ${pts}` : ''}`;
}

function ClueTextBlock({ text }: { text: string }) {
  const parts = formatLvcClueParts(text);
  if (parts.items.length === 0) return null;
  if (parts.kind === 'bullets') {
    return (
      <ul className="list-disc pl-4 space-y-0.5 text-[12.5px] leading-snug text-slate-800 break-words">
        {parts.items.map((item, idx) => (
          <li key={idx}>{item}</li>
        ))}
      </ul>
    );
  }
  const hasHeading = parts.items.length >= 2 && parts.items[0].length <= 75 && !/[.?!]$/.test(parts.items[0]);
  return (
    <div className="space-y-1 text-[12.5px] leading-relaxed text-slate-800 break-words">
      {parts.items.map((line, idx) => (
        <p key={idx} className={hasHeading && idx === 0 ? 'font-semibold text-slate-900 leading-snug' : undefined}>
          {line}
        </p>
      ))}
    </div>
  );
}

// Long Visual Connect: every set with its clues and each clue's own answer, then the theme. Each clue keeps its pictures
// in their own row above readable text, alongside a fixed-width Answer column so multi-picture clues never collide.
export default function LvcView({ payload, getImageSrc, handleImgError, setPreviewImage }: Props) {
  const sets = payload.sets.filter((st) => st.clues.length > 0);
  const total = sets.reduce((n, st) => n + st.clues.length, 0);
  const thumbProps = { getImageSrc, handleImgError, setPreviewImage };
  const cover = lvcClueAnswers(payload);
  return (
    <div className="space-y-2.5 mt-1" data-testid="lvc-view">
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
        <div key={st.set_no} className="rounded-lg border border-indigo-200 bg-indigo-50/50 px-3 py-2.5">
          <div className="mb-2 flex items-center justify-between gap-2">
            <span className="inline-block rounded bg-indigo-200 px-2 py-0.5 font-mono text-[11px] font-bold text-indigo-900">
              {setLabel(st, sets.length === 1)}
            </span>
            <span className="hidden sm:inline-block sm:w-48 md:w-56 shrink-0 pl-3 text-[10px] font-bold uppercase tracking-wider text-indigo-700/70">
              Answer
            </span>
          </div>
          <ol className="divide-y divide-indigo-200/60">
            {st.clues.map((c) => {
              const parts = formatLvcClueParts(c.text);
              const ansImages = c.answer_images || [];
              return (
                <li key={c.n} className="py-2 first:pt-0.5 last:pb-0 flex flex-col gap-2 sm:flex-row sm:items-start sm:gap-3 text-[12.5px]">
                  <div className="flex min-w-0 flex-1 items-start gap-2">
                    <span className="shrink-0 w-5 pt-0.5 text-right font-mono font-bold text-indigo-800">{c.n}.</span>
                    <div className="min-w-0 flex-1 space-y-1.5">
                      {c.images.length > 0 && (
                        <div className="flex flex-wrap items-center gap-1.5">
                          {c.images.slice(0, 4).map((img) => <Thumb key={img} url={img} alt={`Clue ${c.n}`} {...thumbProps} />)}
                        </div>
                      )}
                      {parts.items.length > 0 ? (
                        <ClueTextBlock text={c.text} />
                      ) : (
                        c.images.length === 0 && <span className="italic text-slate-400">(no picture or text)</span>
                      )}
                    </div>
                  </div>
                  <div className="pl-7 sm:pl-3 sm:w-48 md:w-56 shrink-0 flex flex-col items-start gap-1 sm:border-l sm:border-indigo-200/70">
                    {ansImages.length > 0 && (
                      <div className="flex flex-wrap items-center gap-1.5">
                        {ansImages.slice(0, 2).map((img) => <Thumb key={img} url={img} alt={`Answer ${c.n}`} {...thumbProps} />)}
                      </div>
                    )}
                    {c.answer ? (
                      <span className="font-semibold leading-snug text-slate-900 break-words">{c.answer}</span>
                    ) : (
                      ansImages.length === 0 && <span className="text-slate-400">—</span>
                    )}
                  </div>
                </li>
              );
            })}
          </ol>
        </div>
      ))}
      <div className="inline-flex flex-wrap items-baseline gap-1.5 rounded-md border border-indigo-200/80 bg-indigo-50/70 px-2.5 py-1 text-[12.5px]" data-testid="lvc-answer">
        <span className="font-bold text-indigo-800">Theme:</span>
        <span className="font-semibold text-slate-900">{payload.theme_answer}</span>
      </div>
    </div>
  );
}
