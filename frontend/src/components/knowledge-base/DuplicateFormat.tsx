import { Check, X } from 'lucide-react';
import type { DiffSegment } from '../../lib/textDiff';
import type { FormatRowDiff, FormatSummary } from '../../lib/formatDiff';
import type { Enlarged } from './DuplicateMedia';

// The format-specific part of one side of the duplicate review dialog: the clues of a 3 clue question, the items of an
// arrange-the-order question, the options of a list it question, the pictures of a connect question. Rows that differ from
// the other side are marked. Pictures enlarge on click, like the media strip.

export function Marked({ segments, on, tone }: { segments: DiffSegment[]; on: boolean; tone: 'amber' | 'blue' }) {
  const markCls = tone === 'amber' ? 'bg-amber-200/90' : 'bg-emerald-200/80';
  return (
    <>
      {segments.map((s, i) =>
        s.changed && on ? (
          <mark key={i} className={`rounded-sm ${markCls} px-0.5 text-slate-900`}>{s.text}</mark>
        ) : (
          <span key={i}>{s.text}</span>
        ),
      )}
    </>
  );
}

interface Props {
  summary: FormatSummary;
  rows: FormatRowDiff[];
  highlight: boolean;
  tone: 'amber' | 'blue';
  src: (raw: string) => string;
  onError: (raw: string) => void;
  onEnlarge: (item: Enlarged) => void;
}

export default function DuplicateFormat({ summary, rows, highlight, tone, src, onError, onEnlarge }: Props) {
  if (rows.length === 0) return null;
  const changedBorder = tone === 'amber' ? 'border-amber-300 bg-amber-50/70' : 'border-emerald-300 bg-emerald-50/70';
  const badge = tone === 'amber' ? 'bg-amber-200 text-amber-900' : 'bg-emerald-200 text-emerald-900';
  const grid = summary.kind === 'LIST_IT';
  // Pictures with no text (the Connect pictures, the Image Reveal covers) sit side by side instead of one per line.
  const tiles = rows.filter((r) => !r.text && r.images.length > 0);
  const lines = rows.filter((r) => r.text || r.images.length === 0);
  const bigClick = (u: string) => (e: React.MouseEvent) => { e.stopPropagation(); onEnlarge({ kind: 'image', url: u }); };
  return (
    <div data-testid="duplicate-format">
      <span className="text-[11px] font-semibold text-slate-400 uppercase tracking-wider">{summary.title}</span>
      <ul className={`mt-1 ${grid ? 'grid grid-cols-1 gap-1 sm:grid-cols-2' : 'space-y-1'}`}>
        {lines.map((r) => {
          const marked = highlight && r.status !== 'same';
          return (
            <li
              key={r.key}
              className={`flex items-start gap-2 rounded-md border px-2 py-1 text-[12.5px] ${
                marked ? changedBorder : 'border-slate-200 bg-white/70'
              }`}
            >
              {r.tag === 'correct' && <Check className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-600" aria-label="correct" />}
              {r.tag === 'wrong' && <X className="mt-0.5 h-3.5 w-3.5 shrink-0 text-rose-600" aria-label="wrong" />}
              <div className="min-w-0 flex-1">
                {r.label && (
                  <span className="mr-1.5 rounded bg-slate-100 px-1.5 py-px text-[10px] font-bold uppercase text-slate-600">{r.label}</span>
                )}
                {r.note && <span className="mr-1.5 font-mono text-[10.5px] text-slate-500">{r.note}</span>}
                <span className="text-slate-800"><Marked segments={r.segments} on={highlight} tone={tone} /></span>
                {r.images.length > 0 && (
                  <div className="mt-1 flex flex-wrap gap-1">
                    {r.images.map((u, i) => (
                      <button
                        key={`${u}-${i}`}
                        type="button"
                        onClick={(e) => { e.stopPropagation(); onEnlarge({ kind: 'image', url: u }); }}
                        className="h-12 w-16 cursor-pointer overflow-hidden rounded border border-slate-200 bg-white hover:border-blue-400"
                        title="Click to enlarge"
                      >
                        <img loading="lazy" decoding="async" src={src(u)} onError={() => onError(u)} alt={r.label || 'Picture'} className="h-full w-full object-contain" />
                      </button>
                    ))}
                  </div>
                )}
              </div>
              {marked && (
                <span className={`shrink-0 rounded ${badge} px-1 text-[9.5px] font-bold uppercase`}>
                  {r.status === 'only-here' ? 'Only here' : 'Changed'}
                </span>
              )}
            </li>
          );
        })}
      </ul>
      {tiles.length > 0 && (
        <div className="mt-1.5 flex flex-wrap gap-1.5">
          {tiles.map((r) => {
            const marked = highlight && r.status !== 'same';
            return (
              <div key={r.key} className={`w-[84px] rounded-md border p-1 ${marked ? changedBorder : 'border-slate-200 bg-white/70'}`}>
                {r.images.map((u, i) => (
                  <button
                    key={`${u}-${i}`}
                    type="button"
                    onClick={bigClick(u)}
                    className="block h-12 w-full cursor-pointer overflow-hidden rounded border border-slate-200 bg-white hover:border-blue-400"
                    title="Click to enlarge"
                  >
                    <img loading="lazy" decoding="async" src={src(u)} onError={() => onError(u)} alt={r.label} className="h-full w-full object-contain" />
                  </button>
                ))}
                <div className="mt-0.5 truncate text-center text-[10px] font-bold uppercase text-slate-600">{r.label}</div>
                {marked && <div className="text-center text-[9px] font-bold uppercase text-slate-700">{r.status === 'only-here' ? 'Only here' : 'Changed'}</div>}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
