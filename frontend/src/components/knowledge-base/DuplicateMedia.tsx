import { useCallback, useState } from 'react';
import { Maximize2, Play, Volume2 } from 'lucide-react';
import { DuplicateOfDetails, HistoricalQuestion } from '../../lib/types';
import { isPlaceholderIcon } from '../../lib/placeholderIcons';
import { getFallbackMediaUrl, resolveMediaUrl } from '../../lib/api';

// The pictures, audio and video of one side of the duplicate review dialog, as small snippets like the question list shows.
// Clicking a picture or video asks the dialog to enlarge it.

export interface MediaSet {
  questionImages: string[];
  answerImages: string[];
  audio: string[];
  videos: string[];
}

export interface Enlarged {
  kind: 'image' | 'video';
  url: string;
}

const clean = (urls?: (string | null | undefined)[] | null): string[] =>
  (urls ?? []).filter((u): u is string => Boolean(u) && !isPlaceholderIcon(u));

const withoutTimers = (urls: string[]): string[] => urls.filter((u) => !u.toLowerCase().includes('timer'));

const firstFilled = <T,>(a?: T[] | null, b?: T[] | null): T[] => (a && a.length > 0 ? a : b ?? []);

export function mediaOfQuestion(q: HistoricalQuestion): MediaSet {
  return {
    questionImages: clean(firstFilled(q.question_images, q.image_refs)),
    answerImages: clean(q.answer_images),
    audio: clean(firstFilled(q.question_audio, q.audio_refs)),
    videos: withoutTimers(clean(firstFilled(q.question_videos, q.video_refs))),
  };
}

export function mediaOfDetails(d?: DuplicateOfDetails | null): MediaSet {
  return {
    questionImages: clean(d?.question_images),
    answerImages: clean(d?.answer_images),
    audio: clean(d?.question_audio),
    videos: withoutTimers(clean(d?.question_videos)),
  };
}

export function mediaCounts(m: MediaSet) {
  return { images: m.questionImages.length + m.answerImages.length, audio: m.audio.length, videos: m.videos.length };
}

export const hasMedia = (m: MediaSet): boolean => {
  const c = mediaCounts(m);
  return c.images + c.audio + c.videos > 0;
};

/** Resolves a stored media path to a URL and walks through the fallback addresses when one fails to load. */
export function useMediaSrc() {
  const [fallbacks, setFallbacks] = useState<Record<string, string>>({});
  const src = useCallback((raw: string) => fallbacks[raw] ?? resolveMediaUrl(raw), [fallbacks]);
  const onError = useCallback((raw: string) => {
    const current = fallbacks[raw] ?? resolveMediaUrl(raw);
    const next = getFallbackMediaUrl(current);
    if (next && next !== current) setFallbacks((prev) => ({ ...prev, [raw]: next }));
  }, [fallbacks]);
  return { src, onError };
}

interface Props {
  media: MediaSet;
  src: (raw: string) => string;
  onError: (raw: string) => void;
  onEnlarge: (item: Enlarged) => void;
}

const THUMB = 'relative h-14 w-20 shrink-0 overflow-hidden rounded-md border bg-white shadow-xs cursor-pointer group';

export default function DuplicateMedia({ media, src, onError, onEnlarge }: Props) {
  if (!hasMedia(media)) return null;
  // A click here must not also choose this side as the one to keep.
  const stop = (e: React.MouseEvent) => e.stopPropagation();

  const imageButton = (url: string, kind: 'Question' | 'Answer', i: number) => (
    <button
      key={`${kind}-${i}`}
      type="button"
      onClick={(e) => { stop(e); onEnlarge({ kind: 'image', url }); }}
      className={`${THUMB} ${kind === 'Answer' ? 'border-emerald-300 ring-1 ring-emerald-400/50' : 'border-slate-200 hover:border-blue-400'}`}
      title={`${kind} picture: click to enlarge`}
    >
      <img
        loading="lazy"
        decoding="async"
        src={src(url)}
        onError={() => onError(url)}
        alt={`${kind} picture ${i + 1}`}
        className="h-full w-full object-cover transition-transform group-hover:scale-105"
      />
      <span className={`absolute inset-x-0 bottom-0 text-center text-[8px] font-bold uppercase leading-3 text-white ${kind === 'Answer' ? 'bg-emerald-700/80' : 'bg-sky-700/80'}`}>
        {kind}
      </span>
      <Maximize2 className="absolute right-0.5 top-0.5 h-3 w-3 rounded bg-slate-900/60 p-0.5 text-white opacity-0 group-hover:opacity-100" />
    </button>
  );

  return (
    <div className="space-y-2" onClick={stop}>
      {(media.questionImages.length > 0 || media.answerImages.length > 0 || media.videos.length > 0) && (
        <div className="flex flex-wrap items-center gap-1.5">
          {media.questionImages.map((u, i) => imageButton(u, 'Question', i))}
          {media.answerImages.map((u, i) => imageButton(u, 'Answer', i))}
          {media.videos.map((u, i) => (
            <button
              key={`video-${i}`}
              type="button"
              onClick={(e) => { stop(e); onEnlarge({ kind: 'video', url: u }); }}
              className={`${THUMB} border-violet-300 hover:border-violet-500`}
              title="Video: click to enlarge and play"
            >
              <video src={src(u)} onError={() => onError(u)} preload="metadata" muted playsInline className="h-full w-full object-cover" />
              <span className="absolute inset-0 flex items-center justify-center bg-slate-900/30">
                <Play className="h-5 w-5 fill-white text-white" />
              </span>
              <span className="absolute inset-x-0 bottom-0 bg-violet-700/80 text-center text-[8px] font-bold uppercase leading-3 text-white">Video</span>
            </button>
          ))}
        </div>
      )}
      {media.audio.map((u, i) => (
        <div key={`audio-${i}`} className="flex max-w-sm items-center gap-2 rounded-lg border border-teal-200/80 bg-teal-50/80 p-1.5">
          <Volume2 className="ml-1 h-4 w-4 shrink-0 text-teal-600" />
          <audio controls preload="none" src={src(u)} onError={() => onError(u)} className="h-7 w-full accent-teal-600" />
        </div>
      ))}
    </div>
  );
}
