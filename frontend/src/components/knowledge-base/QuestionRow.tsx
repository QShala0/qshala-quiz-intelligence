import React, { useState } from 'react';
import {
  AlertTriangle, Star, Play, Volume2, Image as ImageIcon, Video, Layers,
  CheckCircle, Tag, ExternalLink, Pencil, Trash2,
} from 'lucide-react';
import { HistoricalQuestion } from '../../lib/types';
import { isPlaceholderIcon } from '../../lib/placeholderIcons';
import QuestionFormatDisplay from './QuestionFormatDisplay';
import FormatReviewBar from '../formats/FormatReviewBar';
import { formatStyle, isLvc, playModeLabel, ROUND_OPTIONS } from '../../lib/formatPayloads';
import { deriveQuestionReviewReason } from '../../lib/reviewReasons';
import { api } from '../../lib/api';
import { useConfirm, useToast } from '../ui';

// A single question's <tr> in the Knowledge Base table (QShala priority plan P3-1). Named
// QuestionRow rather than the plan's suggested "QuestionCard" since it renders a table row, not a
// standalone card -- extracted unchanged (same markup, same conditions) from the big
// `questions.map((q) => ...)` block that used to live inline in knowledge-base/page.tsx.
export interface QuestionRowProps {
  q: HistoricalQuestion;
  activeTab: string;
  getImageSrc: (url: string) => string;
  handleImgError: (url: string) => void;
  setPreviewImage: (url: string) => void;
  setSelectedQuestionForMedia: (q: HistoricalQuestion) => void;
  onEditImages?: (q: HistoricalQuestion) => void;
  setSelectedQuestionForTags: (q: HistoricalQuestion) => void;
  setSelectedDuplicateForReview: (q: HistoricalQuestion) => void;
  handleViewSlide: (q: HistoricalQuestion) => void;
  handleAcceptReview: (id: string) => void;
  handleConfirmFormat: (id: string) => void;
  onQuestionUpdated: (q: HistoricalQuestion) => void;
  onQuestionDeleted?: (id: string) => void;
  resolvingId: string | null;
  tagFilter: string;
  setTagFilter: (v: string) => void;
  highlight?: string;
  showReasonColumn?: boolean;
  /** Needs Review only: the row the keys act on, and actions that can be undone. */
  isCurrent?: boolean;
  onRemove?: (id: string) => void;
  onSkip?: (id: string) => void;
}

function QuestionRow({
  q,
  activeTab,
  getImageSrc,
  handleImgError,
  setPreviewImage,
  setSelectedQuestionForMedia,
  onEditImages,
  setSelectedQuestionForTags,
  setSelectedDuplicateForReview,
  handleViewSlide,
  handleAcceptReview,
  handleConfirmFormat,
  onQuestionUpdated,
  onQuestionDeleted,
  resolvingId,
  tagFilter,
  setTagFilter,
  highlight,
  showReasonColumn = false,
  isCurrent = false,
  onRemove,
  onSkip,
}: QuestionRowProps) {
  const confirm = useConfirm();
  const toast = useToast();
  const [isDeleting, setIsDeleting] = useState(false);
  const [isEditingText, setIsEditingText] = useState(false);
  const [draftText, setDraftText] = useState(q.question_text);
  const [isSavingText, setIsSavingText] = useState(false);

  const startEditingText = () => {
    setDraftText(q.question_text);
    setIsEditingText(true);
  };

  const handleSaveText = async () => {
    const trimmed = draftText.trim();
    if (!trimmed) {
      toast.error('Question text cannot be empty.');
      return;
    }
    if (trimmed === q.question_text.trim()) {
      setIsEditingText(false);
      return;
    }
    try {
      setIsSavingText(true);
      const updated = await api.updateQuestionContent(q.id, { question_text: trimmed });
      onQuestionUpdated(updated);
      toast.success('Question text saved.');
      setIsEditingText(false);
    } catch (err) {
      console.error('Failed to update question text:', err);
      toast.error(err instanceof Error && err.message ? err.message : 'Could not save question text.');
    } finally {
      setIsSavingText(false);
    }
  };

  const handleDelete = async () => {
    if (onRemove) {
      onRemove(q.id);
      return;
    }
    const confirmed = await confirm({
      title: 'Delete this question?',
      message: 'This question will be permanently removed from the question bank. This cannot be undone.',
      confirmLabel: 'Delete question',
      cancelLabel: 'Keep question',
      danger: true,
    });
    if (!confirmed) return;

    try {
      setIsDeleting(true);
      await api.deleteQuestionFromBank(q.id);
      toast.success('Question removed from the bank.');
      onQuestionDeleted?.(q.id);
    } catch (err) {
      console.error('Failed to delete question:', err);
      toast.error('QT could not remove that question. Give it another go?');
    } finally {
      setIsDeleting(false);
    }
  };

  const rawQImgs = (q.question_images && q.question_images.length > 0 ? q.question_images : q.image_refs || []);
  const cleanQImgs = rawQImgs.filter(x => !isPlaceholderIcon(x));
  const cleanAnsImgs = (q.answer_images || []).filter(x => !isPlaceholderIcon(x));
  const round = ROUND_OPTIONS.find((r) => r.value === q.round_type);
  const hasVideoClue = Boolean(
    ((q.video_refs && q.video_refs.length > 0 && !q.video_refs.some(r => r.toLowerCase().includes('timer') || q.question_format === 'ARRANGE_ORDER')) ||
     (q.question_videos && q.question_videos.length > 0 && !q.question_videos.some(r => r.toLowerCase().includes('timer') || q.question_format === 'ARRANGE_ORDER')) ||
     (q.raw_media_refs && q.raw_media_refs.some(r => (r.endsWith('.mp4') || r.endsWith('.webm') || r.endsWith('.mov')) && !r.toLowerCase().includes('timer') && q.question_format !== 'ARRANGE_ORDER')))
  );

  const rowAccentClass =
    q.duplicate_status === 'POSSIBLE_DUPLICATE'
      ? 'border-l-4 border-l-amber-400 bg-amber-50/20 hover:bg-amber-50/40'
      : q.format_needs_review
        ? 'border-l-4 border-l-sky-400 bg-sky-50/15 hover:bg-sky-50/30'
        : 'hover:bg-amber-50/20';

  return (
    <tr
      id={onSkip ? `review-${q.id}` : undefined}
      aria-current={isCurrent || undefined}
      className={`${rowAccentClass} transition-colors group ${isCurrent ? 'bg-[#FFF6E0] outline-2 -outline-offset-2 outline-[#F2C265]' : ''}`}
    >
      <td className="py-3.5 px-4">
        {/* Duplicate Alert Banner */}
        {q.duplicate_status === 'POSSIBLE_DUPLICATE' && (
          <div className="mb-2 flex items-center justify-between rounded-md bg-amber-50 border border-amber-200 px-2.5 py-1.5 text-[11.5px] text-amber-800">
            <span className="flex items-center gap-1.5 font-semibold">
              <AlertTriangle className="h-3.5 w-3.5 text-amber-600" />
              Possible Duplicate ({Math.round((q.duplicate_similarity || 0.92) * 100)}% Match)
            </span>
            <button
              type="button"
              onClick={() => setSelectedDuplicateForReview(q)}
              className="rounded bg-amber-600 px-2 py-0.5 font-semibold text-white hover:bg-amber-700 transition-colors text-[11px] cursor-pointer"
            >
              Review Match
            </button>
          </div>
        )}

        <div className="flex items-start gap-2.5">
          {/* The question number and format stack in a narrow column, so the question itself keeps the width. */}
          {(q.question_label || q.question_format) && (
            <div className="flex shrink-0 flex-col items-start gap-1 pt-0.5">
              {q.question_label && (
                <span className="rounded bg-slate-100 border border-slate-200 px-1.5 py-0.5 text-[10.5px] font-bold text-slate-600 whitespace-nowrap">
                  {q.question_label}
                </span>
              )}
              {q.question_format && (
                <span
                  className={`rounded-full border px-2 py-0.5 text-[10.5px] font-bold whitespace-nowrap ${formatStyle(q.question_format).chip}`}
                  title={`Format: ${q.question_format}`}
                >
                  {formatStyle(q.question_format).label}
                </span>
              )}
            </div>
          )}
          <div className="flex-1 min-w-0">
            {isEditingText ? (
              <div className="space-y-2">
                <textarea
                  value={draftText}
                  onChange={(e) => setDraftText(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Escape') {
                      e.preventDefault();
                      setIsEditingText(false);
                    }
                  }}
                  rows={3}
                  disabled={isSavingText}
                  autoFocus
                  className="w-full rounded-lg border border-amber-300 bg-[#FFFCF5] px-3 py-2 text-[13.5px] text-slate-900 leading-relaxed focus:border-amber-400 focus:outline-none focus:ring-2 focus:ring-amber-400/20 disabled:opacity-60"
                />
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={handleSaveText}
                    disabled={isSavingText}
                    className="rounded-md bg-[#1E222D] px-3 py-1 text-[12px] font-semibold text-[#FFFCF5] hover:bg-[#2B3040] transition-colors cursor-pointer disabled:opacity-50"
                  >
                    {isSavingText ? 'Saving...' : 'Save'}
                  </button>
                  <button
                    type="button"
                    onClick={() => setIsEditingText(false)}
                    disabled={isSavingText}
                    className="rounded-md border border-slate-200 bg-white px-2.5 py-1 text-[12px] font-medium text-slate-600 hover:bg-slate-50 transition-colors cursor-pointer disabled:opacity-50"
                  >
                    Cancel
                  </button>
                </div>
              </div>
            ) : (
              <QuestionFormatDisplay
                q={q}
                getImageSrc={getImageSrc}
                setPreviewImage={setPreviewImage}
                handleImgError={handleImgError}
                onQuestionUpdated={onQuestionUpdated}
                highlight={highlight}
              />
            )}
          </div>
          {q.star_marked && (
            <span className="mt-0.5 inline-flex shrink-0 items-center gap-0.5 rounded bg-amber-50 border border-amber-200 px-1.5 py-0.5 text-[10.5px] font-bold text-amber-700">
              <Star className="h-3 w-3 fill-amber-400 text-amber-500" />Star
            </span>
          )}
        </div>

        {/* Where it sits in the quiz: slot, how it is played, the deck's own topic label */}
        {(q.slot && q.slot !== 'LIVE') || q.play_mode || q.round_type || q.topic_label ? (
          <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[10.5px] font-semibold" data-testid="row-meta">
            {q.slot && q.slot !== 'LIVE' && (
              <span className={`rounded-full border px-2 py-0.5 ${q.slot === 'RESERVE' ? 'bg-amber-50 border-amber-300 text-amber-800' : 'bg-slate-100 border-slate-300 text-slate-700'}`}>
                {q.slot === 'RESERVE' ? 'Reserve' : 'Example'}
              </span>
            )}
            {round && <span className={`rounded-full border px-2 py-0.5 ${round.chip}`}>{round.label} round</span>}
            {q.play_mode !== q.round_type && playModeLabel(q.play_mode, (q.format_payload as { team?: number | null } | null)?.team) && (
              <span className="rounded-full border border-slate-200 bg-white px-2 py-0.5 text-slate-600">
                {playModeLabel(q.play_mode, (q.format_payload as { team?: number | null } | null)?.team)}
              </span>
            )}
            {q.topic_label && <span className="rounded-full border border-slate-200 bg-slate-100 px-2 py-0.5 text-slate-700">{q.topic_label}</span>}
          </div>
        ) : null}

        {(activeTab === 'review' || q.format_needs_review) && (
          <FormatReviewBar q={q} busy={resolvingId === q.id} onConfirm={handleConfirmFormat} />
        )}

        {/* Video Clue Prominent Button */}
        {hasVideoClue && (
          <div className="mt-2.5 flex items-center gap-2">
            <button
              type="button"
              onClick={() => setSelectedQuestionForMedia(q)}
              className="inline-flex items-center gap-2 rounded-lg bg-emerald-600 px-3 py-1.5 text-[12px] font-bold text-white shadow-xs hover:bg-emerald-700 hover:shadow transition-all cursor-pointer group"
              title="Watch and hear embedded video clue"
            >
              <div className="flex h-5 w-5 items-center justify-center rounded-full bg-white/20 group-hover:scale-110 transition-transform">
                <Play className="h-3 w-3 fill-white text-white ml-0.5" />
              </div>
              <span>Watch Video Clue</span>
            </button>
          </div>
        )}

        {/* Clue and Answer Images Thumbnails (LvcView already shows every clue & answer picture inline) */}
        {!isLvc(q.format_payload) && (cleanQImgs.length > 0 || cleanAnsImgs.length > 0) && (
          <div className="mt-2 flex flex-wrap items-center gap-1.5">
            {cleanQImgs.slice(0, 3).map((imgUrl, i) => (
              <button
                key={i}
                type="button"
                onClick={() => setPreviewImage(imgUrl)}
                className="relative rounded-md overflow-hidden border border-slate-200 hover:border-amber-400 bg-white transition-all cursor-pointer group shadow-xs"
                title="Question image: click to view"
              >
                <img loading="lazy" decoding="async"
                  src={getImageSrc(imgUrl)}
                  onError={() => handleImgError(imgUrl)}
                  alt={`Question image ${i + 1}`}
                  className="h-9 w-13 object-cover group-hover:scale-105 transition-transform"
                />
                <span className="absolute inset-x-0 bottom-0 bg-slate-800/85 text-center text-[8px] font-bold uppercase leading-3 text-white">Question</span>
              </button>
            ))}
            {cleanAnsImgs.slice(0, 2).map((imgUrl, i) => (
              <button
                key={`ans-${i}`}
                type="button"
                onClick={() => setPreviewImage(imgUrl)}
                className="relative rounded-md overflow-hidden border border-emerald-300 ring-1 ring-emerald-400/50 hover:border-emerald-500 bg-white transition-all cursor-pointer group shadow-xs"
                title="Answer image: click to view"
              >
                <img loading="lazy" decoding="async"
                  src={getImageSrc(imgUrl)}
                  onError={() => handleImgError(imgUrl)}
                  alt={`Answer image ${i + 1}`}
                  className="h-9 w-13 object-cover group-hover:scale-105 transition-transform"
                />
                <span className="absolute inset-x-0 bottom-0 bg-emerald-700/80 text-center text-[8px] font-bold uppercase leading-3 text-white">Answer</span>
              </button>
            ))}
          </div>
        )}

        {/* Audio Clue Inline Player (if question has audio) */}
        {((q.question_audio && q.question_audio.length > 0) || (q.audio_refs && q.audio_refs.length > 0)) && (
          <div className="mt-2 flex items-center gap-2 p-1.5 rounded-lg bg-teal-50/80 border border-teal-200/80 max-w-sm">
            <Volume2 className="h-4 w-4 text-teal-600 shrink-0 ml-1" />
            <audio
              controls
              src={getImageSrc((q.question_audio && q.question_audio.length > 0 ? q.question_audio : q.audio_refs || [])[0])}
              onError={() => handleImgError((q.question_audio && q.question_audio.length > 0 ? q.question_audio : q.audio_refs || [])[0])}
              className="w-full h-7 text-xs accent-teal-600"
              preload="none"
            />
          </div>
        )}

        {/* Multimodal Badges: Images, Audio, Video */}
        <div className="mt-2 flex flex-wrap items-center gap-1.5">
          {((cleanQImgs.length > 0) ||
            (cleanAnsImgs.length > 0) ||
            hasVideoClue ||
            (q.question_audio && q.question_audio.length > 0) ||
            (q.answer_audio && q.answer_audio.length > 0) ||
            (q.audio_refs && q.audio_refs.length > 0) ||
            q.visual_clues ||
            q.audio_transcript ||
            q.video_transcript ||
            (q.raw_media_refs && q.raw_media_refs.length > 0)) && (
            <button
              type="button"
              onClick={() => setSelectedQuestionForMedia(q)}
              className="inline-flex items-center gap-1.5 rounded-md bg-sky-50/80 hover:bg-sky-100 border border-sky-200/90 hover:border-sky-300 px-2 py-0.5 text-[11px] font-bold text-sky-800 transition-colors cursor-pointer shadow-2xs"
              title="Click to view slide images, audio, video & transcripts in a popup"
            >
              <ImageIcon className="h-3 w-3 text-sky-600" />
              <span>View Media</span>
              {cleanQImgs.length + cleanAnsImgs.length > 0 && (
                <span className="rounded-full bg-sky-200/70 text-sky-900 text-[10px] px-1 py-0.2 font-mono">
                  {cleanQImgs.length + cleanAnsImgs.length}
                </span>
              )}
              {((q.question_audio && q.question_audio.length > 0) || (q.audio_refs && q.audio_refs.length > 0) || q.audio_transcript) && (
                <Volume2 className="h-2.5 w-2.5 text-emerald-600" />
              )}
              {hasVideoClue && <Video className="h-2.5 w-2.5 text-sky-600" />}
            </button>
          )}

          {onEditImages && (
            <button
              type="button"
              onClick={() => onEditImages(q)}
              className="inline-flex items-center gap-1.5 rounded-md bg-amber-50/75 hover:bg-amber-100 border border-amber-200/90 hover:border-amber-300 px-2 py-0.5 text-[11px] font-bold text-amber-900 transition-colors cursor-pointer shadow-2xs"
              title="Add or remove this question's images"
            >
              <Pencil className="h-3 w-3 text-amber-700" />
              <span>Edit images</span>
            </button>
          )}

          {(hasVideoClue || Boolean(q.video_transcript) || q.question_format === 'VIDEO_CLUE' || q.question_type === 'VIDEO_CLUE') && (
            <button
              type="button"
              onClick={() => setSelectedQuestionForMedia(q)}
              className="inline-flex items-center gap-1 rounded bg-slate-50 hover:bg-slate-100 border border-slate-200 px-1.5 py-0.5 text-[10.5px] font-semibold text-slate-700 max-w-[200px] truncate cursor-pointer"
              title={q.video_transcript || "Click to watch embedded video clue"}
            >
              <Video className="h-2.5 w-2.5 flex-shrink-0 text-slate-500" />
              <span className="truncate">{q.video_transcript ? `Video: ${q.video_transcript}` : 'Text + Video'}</span>
            </button>
          )}

          {((q.question_audio && q.question_audio.length > 0) || (q.audio_refs && q.audio_refs.length > 0)) && (
            <button
              type="button"
              onClick={() => setSelectedQuestionForMedia(q)}
              className="inline-flex items-center gap-1 rounded bg-slate-50 hover:bg-slate-100 border border-slate-200 px-1.5 py-0.5 text-[10.5px] font-semibold text-slate-700 cursor-pointer"
              title="Click to play audio clue"
            >
              <Volume2 className="h-2.5 w-2.5 text-slate-500" />
              Text + Audio
            </button>
          )}
          {q.answer_audio && q.answer_audio.length > 0 && (
            <button
              type="button"
              onClick={() => setSelectedQuestionForMedia(q)}
              className="inline-flex items-center gap-1 rounded bg-emerald-50 hover:bg-emerald-100 border border-emerald-200 px-1.5 py-0.5 text-[10.5px] font-semibold text-emerald-700 cursor-pointer"
              title="Click to play answer reveal audio"
            >
              <Volume2 className="h-2.5 w-2.5" />
              Reveal Audio
            </button>
          )}
        {q.audio_transcript && (
          <button
            type="button"
            onClick={() => setSelectedQuestionForMedia(q)}
            className="inline-flex items-center gap-1 rounded bg-slate-50 hover:bg-slate-100 border border-slate-200 px-1.5 py-0.5 text-[10.5px] font-semibold text-slate-700 max-w-[200px] truncate cursor-pointer"
            title={q.audio_transcript}
          >
            <Volume2 className="h-2.5 w-2.5 flex-shrink-0 text-slate-500" />
            <span className="truncate">{q.audio_transcript}</span>
          </button>
        )}
        {(q.repeated_count ?? 0) > 0 && (
          <button
            type="button"
            onClick={() => setSelectedQuestionForTags(q)}
            className="rounded bg-emerald-50 hover:bg-emerald-100 border border-emerald-200 px-1.5 py-0.5 text-[10.5px] font-semibold text-emerald-700 flex items-center gap-1 cursor-pointer"
            title={(q.repeated || []).map((r) => r.label).join('\n')}
          >
            <Layers className="h-2.5 w-2.5" />
            Repeated ×{q.repeated_count}
          </button>
        )}
      </div>

      {/* Source deck, so a wrong question can be traced to its PPT */}
      {(q.document_filename || q.document_title) && (
        <div className="mt-2 inline-block max-w-full rounded-lg border border-sky-200/90 bg-sky-50/85 px-2.5 py-1 text-[12px] leading-snug">
          <span className="mr-1.5 font-bold text-sky-800">Source —</span>
          <span className="break-words font-medium text-slate-900">{q.document_filename || q.document_title}</span>
        </div>
      )}
    </td>

    {/* Topics */}
    <td className="py-3.5 pl-9 pr-4 align-top">
      <div className="flex flex-col gap-2">
        {(q.topic_paths && q.topic_paths.length > 0) ? (
          <>
            {q.topic_paths.slice(0, 3).map((p, pi) => (
              <div key={pi} className="flex flex-col gap-1">
                <div className="flex flex-wrap items-center gap-1 text-[11px]">
                  <span className="rounded-md bg-amber-50 border border-amber-200 px-2 py-0.5 font-semibold text-amber-800">{p.l1}</span>
                  {p.l2 && <><span className="text-slate-300">›</span><span className="font-medium text-slate-600">{p.l2}</span></>}
                </div>
                {p.keywords && p.keywords.length > 0 && (
                  <div className="flex flex-wrap gap-1">
                    {p.keywords.slice(0, 5).map((k) => (
                      <button
                        key={k}
                        type="button"
                        onClick={() => setTagFilter(tagFilter.toLowerCase() === k.toLowerCase() ? '' : k)}
                        className={`rounded px-1.5 py-0.5 text-[10.5px] font-medium cursor-pointer transition-colors ${tagFilter.toLowerCase() === k.toLowerCase() ? 'bg-sun text-slate-900 font-bold' : 'bg-slate-100 text-slate-600 hover:bg-amber-50 hover:text-amber-900'}`}
                        title={`Filter by ${k}`}
                      >
                        {k}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            ))}
            {q.topic_paths.length > 3 && <span className="text-[11px] text-slate-400">+{q.topic_paths.length - 3} more</span>}
          </>
        ) : (
          <>
            <span className="rounded-md bg-amber-50 border border-amber-200 px-2 py-0.5 text-[11px] font-semibold text-amber-800 w-fit">{q.topic && q.topic !== "Uncategorised" ? q.topic : "General Knowledge"}</span>
            {q.subtopic && !q.subtopic.toLowerCase().includes('round') && !q.subtopic.toLowerCase().includes('closing bell') && !q.subtopic.toLowerCase().includes('market indicators') && (
              <span className="text-[11px] text-slate-500 font-medium">{q.subtopic.replace(/^[–—\-:\s]+/, '')}</span>
            )}
          </>
        )}
      </div>
    </td>

    {showReasonColumn && (
      <td className="py-3.5 px-4 align-top">
        <p className="text-[12.5px] leading-snug text-slate-700" data-testid="review-reason-cell">
          {deriveQuestionReviewReason(q)}
        </p>
      </td>
    )}

    <td className="py-3.5 px-4 text-right align-top">
      <div className="flex flex-wrap items-center justify-end gap-x-2 gap-y-1.5">
        {q.duplicate_status === 'POSSIBLE_DUPLICATE' ? (
          <>
            <button
              onClick={() => setSelectedDuplicateForReview(q)}
              className="inline-flex items-center gap-1 rounded-md bg-sun px-2.5 py-1 text-[11px] font-bold text-slate-900 hover:bg-amber-400 transition-colors cursor-pointer"
            >
              <span>Resolve</span>
            </button>
            <div className="flex flex-col items-end gap-1">
              <button
                type="button"
                onClick={() => handleViewSlide(q)}
                className="inline-flex items-center gap-1 whitespace-nowrap rounded-md border border-sky-200/80 bg-sky-50/80 px-2 py-0.5 text-[12px] font-semibold text-sky-800 hover:border-sky-300 hover:bg-sky-100 transition-colors cursor-pointer"
              >
                <span>View slide</span>
                <ExternalLink className="h-3 w-3 text-sky-600" />
              </button>
              <button
                type="button"
                onClick={handleDelete}
                disabled={isDeleting}
                className="inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-[11px] font-medium text-slate-400 hover:bg-red-50 hover:text-red-600 transition-colors cursor-pointer group disabled:opacity-50"
                title="Delete question from question bank"
                aria-label="Delete question"
              >
                <Trash2 className="h-3 w-3 text-slate-400 group-hover:text-red-600 transition-colors" />
                <span className="text-[10px] leading-none">Delete</span>
              </button>
            </div>
          </>
        ) : (
          <>
            {activeTab === 'review' && (
              <button
                disabled={resolvingId === q.id}
                onClick={() => handleAcceptReview(q.id)}
                className="inline-flex items-center gap-1 rounded-md bg-emerald-600 px-2.5 py-1 text-[11px] font-bold text-white hover:bg-emerald-700 transition-colors cursor-pointer disabled:opacity-50"
                title="Confirm the AI tag as-is"
              >
                <CheckCircle className="h-3 w-3" />
                <span>Accept</span>
              </button>
            )}
            {onSkip && (
              <button
                type="button"
                onClick={() => onSkip(q.id)}
                className="inline-flex items-center rounded-md border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-bold text-slate-700 hover:bg-amber-50 transition-colors cursor-pointer"
                title="Decide later: moves it to the end of the list"
              >
                Skip
              </button>
            )}
            <button
              type="button"
              onClick={startEditingText}
              className="inline-flex items-center justify-center rounded-md border border-slate-200 bg-white p-1.5 text-slate-500 hover:border-amber-300 hover:bg-amber-50 hover:text-amber-800 transition-colors cursor-pointer"
              title="Edit question text"
              aria-label="Edit question text"
            >
              <Pencil className="h-3 w-3" />
            </button>
            <button
              onClick={() => setSelectedQuestionForTags(q)}
              className="inline-flex items-center gap-1 whitespace-nowrap rounded-md border border-amber-200/80 bg-amber-50/80 px-2 py-1 text-[12px] font-semibold text-amber-900 hover:border-amber-300 hover:bg-amber-100 transition-colors cursor-pointer"
              title={activeTab === 'review' ? 'Correct the tag (confirms a human label)' : 'View and edit every tag on this question'}
            >
              <Tag className="h-3 w-3 text-amber-700" />
              <span>{activeTab === 'review' ? 'Correct' : 'Edit tags'}</span>
            </button>
            <div className="flex flex-col items-end gap-1">
              <button
                type="button"
                onClick={() => handleViewSlide(q)}
                className="inline-flex items-center gap-1 whitespace-nowrap rounded-md border border-sky-200/80 bg-sky-50/80 px-2 py-0.5 text-[12px] font-semibold text-sky-800 hover:border-sky-300 hover:bg-sky-100 transition-colors cursor-pointer"
              >
                <span>View slide</span>
                <ExternalLink className="h-3 w-3 text-sky-600" />
              </button>
              <button
                type="button"
                onClick={handleDelete}
                disabled={isDeleting}
                className="inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-[11px] font-medium text-slate-400 hover:bg-red-50 hover:text-red-600 transition-colors cursor-pointer group disabled:opacity-50"
                title="Delete question from question bank"
                aria-label="Delete question"
              >
                <Trash2 className="h-3 w-3 text-slate-400 group-hover:text-red-600 transition-colors" />
                <span className="text-[10px] leading-none">{onRemove ? 'Remove' : 'Delete'}</span>
              </button>
            </div>
          </>
        )}
      </div>
    </td>
    </tr>
  );
}

export default React.memo(QuestionRow);
