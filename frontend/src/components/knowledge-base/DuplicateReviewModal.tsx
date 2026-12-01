import { useEffect, useMemo, useState } from 'react';
import { AlertTriangle, X, CheckCircle, Copy, Check } from 'lucide-react';
import { HistoricalQuestion } from '../../lib/types';
import { diffOptions, diffText, optionIsAnswer, type DiffSegment, type OptionDiff } from '../../lib/textDiff';
import { diffFormat, formatImages, summarizeFormat, type FormatRowDiff, type FormatSummary } from '../../lib/formatDiff';
import { formatStyle } from '../../lib/formatPayloads';
import DuplicateFormat, { Marked } from './DuplicateFormat';
import DuplicateMedia, {
  hasMedia, mediaCounts, mediaOfDetails, mediaOfQuestion, useMediaSrc, type Enlarged, type MediaSet,
} from './DuplicateMedia';

// The side-by-side duplicate-candidate review popup (QShala priority plan P3-1). Takes the candidate question as a prop
// and calls back up for both actions -- the actual resolve logic (including what happens to selectedDuplicateForReview
// on success vs error) stays owned by the page/hook, not this component.
//
// Both sides show the question, answer, answer options and picture/audio/video snippets (click one to enlarge), and the
// words that differ are highlighted so the quiz master does not have to read both in full.
export interface DuplicateReviewModalProps {
  question: HistoricalQuestion;
  resolvingId: string | null;
  onClose: () => void;
  onResolve: (id: string, action: 'DISMISS_UNIQUE' | 'CONFIRM_DUPLICATE', keep?: 'EXISTING' | 'CANDIDATE') => void;
}

type Keep = 'EXISTING' | 'CANDIDATE';

function Options({ options, answer, on, tone }: { options: OptionDiff[]; answer: string | null; on: boolean; tone: 'amber' | 'blue' }) {
  if (options.length === 0) return null;
  const changedBorder = tone === 'amber' ? 'border-amber-300 bg-amber-50/70' : 'border-emerald-300 bg-emerald-50/70';
  const onlyHereBadge = tone === 'amber' ? 'bg-amber-200 text-amber-900' : 'bg-emerald-200 text-emerald-900';
  return (
    <div>
      <span className="text-[11px] font-semibold text-slate-400 uppercase tracking-wider">Options</span>
      <ul className="mt-1 space-y-1">
        {options.map((o, i) => (
          <li
            key={i}
            className={`flex items-start justify-between gap-2 rounded-md border px-2 py-1 text-[12.5px] ${
              on && o.status !== 'same' ? changedBorder : 'border-slate-200 bg-white/70'
            }`}
          >
            <span className="text-slate-800"><Marked segments={o.segments} on={on} tone={tone} /></span>
            <span className="flex shrink-0 items-center gap-1">
              {on && o.status === 'only-here' && (
                <span className={`rounded px-1 text-[9.5px] font-bold uppercase ${onlyHereBadge}`}>Only here</span>
              )}
              {optionIsAnswer(o.text, answer) && (
                <span className="inline-flex items-center gap-0.5 rounded bg-emerald-100 px-1 text-[9.5px] font-bold uppercase text-emerald-800">
                  <Check className="h-2.5 w-2.5" />Answer
                </span>
              )}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

interface SideProps {
  tone: 'amber' | 'blue';
  title: string;
  active: boolean;
  badge: string;
  onPick: () => void;
  questionSegs: DiffSegment[] | null;
  questionText: string | null;
  missingQuestion: string;
  answerSegs: DiffSegment[] | null;
  answerText: string | null;
  missingAnswer: string;
  options: OptionDiff[];
  format: { summary: FormatSummary; rows: FormatRowDiff[] } | null;
  media: MediaSet;
  src: (raw: string) => string;
  onMediaError: (raw: string) => void;
  onEnlarge: (item: Enlarged) => void;
  highlight: boolean;
  transcripts: { label: string; text: string }[];
  footer: React.ReactNode;
  footerClass?: string;
}

function Side(p: SideProps) {
  const amber = p.tone === 'amber';
  const ring = amber ? 'border-amber-500 bg-amber-50/30 ring-2 ring-amber-500/20' : 'border-blue-500 bg-blue-50/30 ring-2 ring-blue-500/20';
  const hover = amber ? 'hover:border-amber-300' : 'hover:border-blue-300';
  const dot = amber ? 'border-amber-600 bg-amber-600' : 'border-blue-600 bg-blue-600';
  const heading = amber ? 'text-amber-800' : 'text-blue-900';
  const pill = amber ? 'bg-amber-600' : 'bg-blue-600';
  return (
    <div
      onClick={p.onPick}
      className={`rounded-xl border-2 p-4 space-y-3 cursor-pointer transition-all relative shadow-sm ${p.active ? ring : `border-slate-200 bg-white ${hover}`}`}
    >
      <div className="flex items-center justify-between border-b border-slate-100 pb-2.5">
        <div className="flex items-center gap-2">
          <div className={`h-4 w-4 rounded-full border flex items-center justify-center transition-colors ${p.active ? `${dot} text-white` : 'border-slate-300 bg-white'}`}>
            {p.active && <Check className="h-2.5 w-2.5 stroke-[3]" />}
          </div>
          <span className={`text-[11px] font-bold uppercase tracking-wider ${heading}`}>{p.title}</span>
        </div>
        <span className={`text-[10px] font-bold px-2 py-0.5 rounded-full ${p.active ? `${pill} text-white` : 'bg-slate-100 text-slate-500'}`}>
          {p.badge}
        </span>
      </div>

      <div>
        <span className="text-[11px] font-semibold text-slate-400 uppercase tracking-wider">Question</span>
        <p className="text-[13.5px] font-medium text-slate-900 mt-0.5 whitespace-pre-line">
          {p.questionText ? (
            p.questionSegs ? <Marked segments={p.questionSegs} on={p.highlight} tone={p.tone} /> : p.questionText
          ) : (
            <span className="italic text-slate-400 font-normal">{p.missingQuestion}</span>
          )}
        </p>
      </div>

      {p.format ? (
        <DuplicateFormat summary={p.format.summary} rows={p.format.rows} highlight={p.highlight} tone={p.tone} src={p.src} onError={p.onMediaError} onEnlarge={p.onEnlarge} />
      ) : (
        <Options options={p.options} answer={p.answerText} on={p.highlight} tone={p.tone} />
      )}

      <div>
        <span className="text-[11px] font-semibold text-slate-400 uppercase tracking-wider">Answer</span>
        <p className="text-[13.5px] font-bold text-slate-800 mt-0.5">
          {p.answerText ? (
            p.answerSegs ? <Marked segments={p.answerSegs} on={p.highlight} tone={p.tone} /> : p.answerText
          ) : (
            <span className="italic text-slate-400 font-normal">{p.missingAnswer}</span>
          )}
        </p>
      </div>

      {hasMedia(p.media) && (
        <div>
          <span className="text-[11px] font-semibold text-slate-400 uppercase tracking-wider">Media</span>
          <div className="mt-1">
            <DuplicateMedia media={p.media} src={p.src} onError={p.onMediaError} onEnlarge={p.onEnlarge} />
          </div>
        </div>
      )}

      {p.transcripts.map((t) => (
        <div key={t.label} className="rounded bg-white/80 p-2 border border-amber-100 text-[11.5px]">
          <span className="font-bold text-slate-700">{t.label}:</span> {t.text}
        </div>
      ))}

      <div className={`text-[11px] text-slate-500 pt-1 border-t border-slate-100 flex items-center justify-between ${p.footerClass ?? ''}`}>
        {p.footer}
      </div>
    </div>
  );
}

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;
const differ = (n: number, noun: string) => (n === 1 ? `1 ${noun} differs` : `${n} ${noun}s differ`);

function mediaText(m: MediaSet): string {
  const c = mediaCounts(m);
  const parts = [c.images && plural(c.images, 'picture'), c.audio && `${c.audio} audio`, c.videos && plural(c.videos, 'video')].filter(Boolean);
  return parts.length ? parts.join(', ') : 'none';
}

function Chip({ same, children }: { same: boolean; children: React.ReactNode }) {
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-semibold ${
        same ? 'border-emerald-200 bg-emerald-50 text-emerald-800' : 'border-amber-300 bg-amber-50 text-amber-900'
      }`}
    >
      {same ? <Check className="h-3 w-3" /> : <AlertTriangle className="h-3 w-3" />}
      {children}
    </span>
  );
}

export default function DuplicateReviewModal({
  question: selectedDuplicateForReview,
  resolvingId,
  onClose,
  onResolve,
}: DuplicateReviewModalProps) {
  const [keepTarget, setKeepTarget] = useState<Keep>('EXISTING');
  const [highlight, setHighlight] = useState(true);
  const [enlarged, setEnlarged] = useState<Enlarged | null>(null);
  const { src, onError } = useMediaSrc();

  const q = selectedDuplicateForReview;
  const existing = q.duplicate_of_details ?? null;
  const existingText = existing?.question_text ?? q.duplicate_of_text ?? null;
  const existingAnswer = existing?.answer ?? q.duplicate_of_answer ?? null;

  // The format section (clues, items, connect pictures ...) shows its own pictures, so the media strip leaves them out.
  const fmtA = useMemo(() => summarizeFormat(q.format_payload), [q.format_payload]);
  const fmtB = useMemo(() => summarizeFormat(existing?.format_payload), [existing?.format_payload]);
  const fmtDiff = useMemo(() => diffFormat(fmtA, fmtB), [fmtA, fmtB]);
  const withoutFormatImages = (m: MediaSet, used: string[]): MediaSet => {
    const skip = new Set(used);
    return { ...m, questionImages: m.questionImages.filter((u) => !skip.has(u)), answerImages: m.answerImages.filter((u) => !skip.has(u)) };
  };
  const cand = useMemo(() => withoutFormatImages(mediaOfQuestion(q), formatImages(fmtA)), [q, fmtA]);
  const orig = useMemo(() => withoutFormatImages(mediaOfDetails(existing), formatImages(fmtB)), [existing, fmtB]);

  const diff = useMemo(() => ({
    question: diffText(q.question_text, existingText),
    answer: diffText(q.answer, existingAnswer),
    options: diffOptions(q.options, existing?.options),
  }), [q.question_text, q.answer, q.options, existingText, existingAnswer, existing?.options]);

  const cc = mediaCounts(cand);
  const oc = mediaCounts(orig);
  const mediaSame = cc.images === oc.images && cc.audio === oc.audio && cc.videos === oc.videos;
  const hasFormat = Boolean(fmtA || fmtB);
  const formatsDiffer = (q.question_format || existing?.question_format) && q.question_format !== existing?.question_format;
  // Flat options are the answer choices of an MCQ; the other formats show their own parts instead.
  const hasOptions = !hasFormat && (diff.options.a.length > 0 || diff.options.b.length > 0);
  const optionsDiffering = diff.options.a.filter((o) => o.status !== 'same').length + diff.options.b.filter((o) => o.status === 'only-here').length;
  const textSame = diff.question.identical && diff.answer.identical && (hasFormat ? fmtDiff.identical : diff.options.identical);

  useEffect(() => {
    if (!enlarged) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setEnlarged(null);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [enlarged]);

  const transcripts = (audio?: string | null, video?: string | null) => [
    ...(audio ? [{ label: 'Audio transcript', text: audio }] : []),
    ...(video ? [{ label: 'Video transcript', text: video }] : []),
  ];

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 backdrop-blur-xs p-4">
      <div className="w-full max-w-4xl rounded-xl bg-white shadow-xl border border-slate-200 overflow-hidden flex flex-col max-h-[90vh]">
        <div className="flex items-center justify-between border-b border-slate-100 px-6 py-4 bg-amber-50/50">
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-5 w-5 text-amber-600" />
            <h3 className="text-[16px] font-bold text-slate-900">
              Duplicate Candidate Review ({Math.round((q.duplicate_similarity || 0.92) * 100)}% Match)
            </h3>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="text-slate-400 hover:text-slate-600 p-1 rounded-md"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        <div className="p-6 space-y-4 overflow-y-auto">
          <p className="text-[13px] text-slate-600 leading-relaxed">
            This newly ingested question has a cosine similarity score of{' '}
            <span className="font-bold text-amber-700">{(q.duplicate_similarity || 0.92).toFixed(3)}</span>{' '}
            against an existing question in your Knowledge Base.
          </p>

          {/* What differs, at a glance */}
          <div className="rounded-lg border border-slate-200/80 bg-slate-50 px-3.5 py-2.5 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-[12px] font-semibold text-slate-700">
                {textSame
                  ? 'The wording, answer and options are identical.'
                  : 'These differ:'}
              </span>
              <label className="flex cursor-pointer items-center gap-1.5 text-[12px] text-slate-600">
                <input
                  type="checkbox"
                  checked={highlight}
                  onChange={(e) => setHighlight(e.target.checked)}
                  className="h-3.5 w-3.5 accent-amber-600"
                />
                Highlight differences
              </label>
            </div>
            <div className="flex flex-wrap gap-1.5">
              <Chip same={diff.question.identical}>
                Question: {diff.question.identical ? 'identical' : differ(diff.question.changedWords, 'word')}
              </Chip>
              <Chip same={diff.answer.identical}>Answer: {diff.answer.identical ? 'identical' : 'differs'}</Chip>
              {hasOptions && (
                <Chip same={diff.options.identical}>
                  Options: {diff.options.identical ? 'identical' : differ(Math.max(1, optionsDiffering), 'option')}
                </Chip>
              )}
              {hasFormat && (
                <Chip same={fmtDiff.identical && !formatsDiffer}>
                  {(fmtA ?? fmtB)?.title ?? 'Format'}:{' '}
                  {formatsDiffer
                    ? `${formatStyle(q.question_format).label} vs ${formatStyle(existing?.question_format).label}`
                    : fmtDiff.identical ? 'identical' : differ(Math.max(1, fmtDiff.differing), 'part')}
                </Chip>
              )}
              {(hasMedia(cand) || hasMedia(orig)) && (
                <Chip same={mediaSame}>
                  Media: {mediaSame ? mediaText(cand) : `new ${mediaText(cand)} / existing ${mediaText(orig)}`}
                </Chip>
              )}
            </div>
          </div>

          <div className="rounded-lg bg-slate-50 border border-slate-200/80 px-3.5 py-2 text-[12px] text-slate-600 flex items-center justify-between">
            <span>Choose which version to keep as primary in the Knowledge Base:</span>
            <span className="font-semibold text-slate-800">
              Keeping: {keepTarget === 'CANDIDATE' ? 'Newly Ingested Candidate' : 'Existing Knowledge Base Match'}
            </span>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <Side
              tone="amber"
              title="Newly Ingested Candidate"
              active={keepTarget === 'CANDIDATE'}
              badge={keepTarget === 'CANDIDATE' ? 'Keep This' : 'Click to Keep'}
              onPick={() => setKeepTarget('CANDIDATE')}
              questionText={q.question_text}
              questionSegs={diff.question.a}
              missingQuestion="[No question text]"
              answerText={q.answer}
              answerSegs={diff.answer.a}
              missingAnswer="[No answer recorded]"
              options={diff.options.a}
              format={fmtA ? { summary: fmtA, rows: fmtDiff.a } : null}
              media={cand}
              src={src}
              onMediaError={onError}
              onEnlarge={setEnlarged}
              highlight={highlight}
              transcripts={transcripts(q.audio_transcript, q.video_transcript)}
              footer={<span>Source: {q.document_title || 'Current Deck'}</span>}
            />
            <Side
              tone="blue"
              title="Existing Knowledge Base Match"
              active={keepTarget === 'EXISTING'}
              badge={keepTarget === 'EXISTING' ? 'Keep This (Default)' : 'Click to Keep'}
              onPick={() => setKeepTarget('EXISTING')}
              questionText={existingText}
              questionSegs={existingText ? diff.question.b : null}
              missingQuestion="[Visual or media-only slide with no question text extracted]"
              answerText={existingAnswer}
              answerSegs={existingAnswer ? diff.answer.b : null}
              missingAnswer="[No answer recorded]"
              options={diff.options.b}
              format={fmtB ? { summary: fmtB, rows: fmtDiff.b } : null}
              media={orig}
              src={src}
              onMediaError={onError}
              onEnlarge={setEnlarged}
              highlight={highlight}
              transcripts={transcripts(existing?.audio_transcript, existing?.video_transcript)}
              footerClass="font-mono"
              footer={
                <>
                  <span>
                    {existing?.document_title ? `Source: ${existing.document_title} · ` : ''}
                    Match ID: {q.duplicate_of_id?.slice(0, 8) || 'Match'}
                  </span>
                  <span>Historical Tournament Match</span>
                </>
              }
            />
          </div>
        </div>

        <div className="flex items-center justify-end gap-3 border-t border-slate-100 bg-slate-50 px-6 py-4">
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-slate-300 px-4 py-2 text-[13px] font-medium text-slate-700 hover:bg-white transition-colors cursor-pointer"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={resolvingId === q.id}
            onClick={() => onResolve(q.id, 'DISMISS_UNIQUE')}
            className="rounded-lg border border-emerald-300 bg-emerald-50 px-4 py-2 text-[13px] font-semibold text-emerald-800 hover:bg-emerald-100 transition-colors cursor-pointer flex items-center gap-1.5"
          >
            <CheckCircle className="h-4 w-4 text-emerald-600" />
            <span>Dismiss as Unique</span>
          </button>
          <button
            type="button"
            disabled={resolvingId === q.id}
            onClick={() => onResolve(q.id, 'CONFIRM_DUPLICATE', keepTarget)}
            className="rounded-lg bg-blue-600 hover:bg-blue-700 px-4 py-2 text-[13px] font-semibold text-white transition-colors cursor-pointer flex items-center gap-1.5 shadow-sm"
          >
            <Copy className="h-4 w-4" />
            <span>
              Confirm Duplicate (Keep {keepTarget === 'CANDIDATE' ? 'Candidate' : 'Existing'})
            </span>
          </button>
        </div>
      </div>

      {/* Enlarged picture or video */}
      {enlarged && (
        <div
          className="fixed inset-0 z-[60] flex items-center justify-center bg-slate-950/80 backdrop-blur-sm p-4 cursor-pointer"
          onClick={() => setEnlarged(null)}
        >
          <div
            className="relative max-h-[90vh] max-w-4xl overflow-hidden rounded-xl border border-slate-700 bg-white p-2 shadow-2xl cursor-default"
            onClick={(e) => e.stopPropagation()}
          >
            <button
              type="button"
              onClick={() => setEnlarged(null)}
              className="absolute right-3 top-3 z-10 cursor-pointer rounded-full bg-slate-900/70 p-1.5 text-white transition-colors hover:bg-slate-900"
              title="Close (Esc)"
            >
              <X className="h-5 w-5" />
            </button>
            {enlarged.kind === 'image' ? (
              <img
                src={src(enlarged.url)}
                onError={() => onError(enlarged.url)}
                alt="Enlarged question media"
                className="mx-auto max-h-[82vh] w-auto rounded-lg object-contain"
              />
            ) : (
              <video
                src={src(enlarged.url)}
                onError={() => onError(enlarged.url)}
                controls
                autoPlay
                className="mx-auto max-h-[82vh] w-auto rounded-lg"
              />
            )}
          </div>
        </div>
      )}
    </div>
  );
}
