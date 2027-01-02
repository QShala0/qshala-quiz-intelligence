'use client';

import { Fragment, useState, useCallback } from 'react';
import dynamic from 'next/dynamic';
import { useSearchParams } from 'next/navigation';
import { AlertTriangle, RefreshCw, X } from 'lucide-react';
import { resolveMediaUrl, getFallbackMediaUrl } from '../../lib/api';
import { HistoricalQuestion } from '../../lib/types';
import QT from '../ui/QT';
const SlideViewerModal = dynamic(() => import('../SlideViewerModal'), { ssr: false });
const TagManagerModal = dynamic(() => import('../TagManagerModal'), { ssr: false });
const MediaViewerModal = dynamic(() => import('../MediaViewerModal'), { ssr: false });
import TableSkeleton from '../TableSkeleton';
import VaultFilters from './VaultFilters';
import QuestionRow from './QuestionRow';
const DuplicateReviewModal = dynamic(() => import('./DuplicateReviewModal'), { ssr: false });
import { useVaultQuestions } from '../../hooks/useVaultQuestions';
import { useReviewQueue } from '../../hooks/useReviewQueue';
import { canAccept } from '../../lib/reviewGroups';
import { isPlaceholderIcon } from '../../lib/placeholderIcons';

interface VaultQuestionsViewProps {
  mode: 'vault' | 'review';
}

export default function VaultQuestionsView({ mode }: VaultQuestionsViewProps) {
  const searchParams = useSearchParams();
  const initialTopic = searchParams.get('topic') || '';
  const initialDeck = searchParams.get('deck') || '';

  const [selectedSlide, setSelectedSlide] = useState<{
    document_title?: string | null;
    slide_number?: number | null;
    extracted_text?: string;
    speaker_notes?: string | null;
    slide_type?: string;
    image_paths?: string[];
    question?: HistoricalQuestion | null;
  } | null>(null);
  const [selectedQuestionForTags, setSelectedQuestionForTags] = useState<HistoricalQuestion | null>(null);
  const [selectedQuestionForMedia, setSelectedQuestionForMedia] = useState<HistoricalQuestion | null>(null);
  const [questionForImageEdit, setQuestionForImageEdit] = useState<HistoricalQuestion | null>(null);
  const [selectedDuplicateForReview, setSelectedDuplicateForReview] = useState<HistoricalQuestion | null>(null);
  const [previewImage, setPreviewImage] = useState<string | null>(null);
  const [imgFallbackUrls, setImgFallbackUrls] = useState<Record<string, string>>({});

  const {
    activeTab, setActiveTab,
    reviewKind, setReviewKind,
    duplicateCount,
    reviewCount,
    reviewFormatCount,
    reviewTagCount,
    query, setQuery,
    matchMode, setMatchMode, appliedQuery,
    topic, setTopic,
    subtopic, setSubtopic,
    tagFilter, setTagFilter,
    difficulty, setDifficulty,
    formatFilter, setFormatFilter,
    roundFilter, setRoundFilter,
    slotFilter, setSlotFilter,
    selectedDeckIds, setSelectedDeckIds,
    gradeMin, setGradeMin,
    sortBy, setSortBy,
    sortOrder, setSortOrder,
    topicsList, documentsList, sourceCatalog, availableSubtopics,
    questions, loading, loadError, resolvingId,
    total, hasMore, loadingMore, loadMoreError, loadMore,
    retryLoad, handleSearch,
    handleQuestionTagsSaved, handleAcceptReview, handleResolveDuplicate,
    handleQuestionUpdated, handleConfirmFormat, handleQuestionDeleted, handleReviewCleared,
  } = useVaultQuestions(
    initialTopic,
    setSelectedDuplicateForReview,
    initialDeck,
    mode === 'review' ? 'review' : 'all',
  );

  const isReviewMode = mode === 'review';
  const showReasonColumn = isReviewMode;

  const getImageSrc = useCallback((rawUrl: string | null | undefined) => {
    if (!rawUrl) return '';
    if (imgFallbackUrls[rawUrl]) {
      return imgFallbackUrls[rawUrl];
    }
    return resolveMediaUrl(rawUrl);
  }, [imgFallbackUrls]);

  const handleImgError = useCallback((rawUrl: string) => {
    const current = resolveMediaUrl(rawUrl);
    const nextFallback = getFallbackMediaUrl(imgFallbackUrls[rawUrl] || current);
    if (nextFallback && nextFallback !== (imgFallbackUrls[rawUrl] || current)) {
      setImgFallbackUrls((prev) => ({ ...prev, [rawUrl]: nextFallback }));
    }
  }, [imgFallbackUrls]);

  const handleViewSlide = useCallback((q: HistoricalQuestion) => {
    const rawQImgs = (q.question_images && q.question_images.length > 0)
      ? q.question_images
      : (q.image_refs || []);
    const qImgs = rawQImgs.filter((x) => !isPlaceholderIcon(x));
    const ansImgs = (q.answer_images || []).filter((x) => !isPlaceholderIcon(x));
    const allSlideImgs = Array.from(new Set([...qImgs, ...ansImgs]));

    setSelectedSlide({
      document_title: q.document_title,
      slide_number: q.slide_number,
      extracted_text: `${q.question_text}\n\n${(q.options || []).join('\n')}\n\nAnswer: ${q.answer}`,
      speaker_notes: q.explanation,
      slide_type: 'QUESTION',
      image_paths: allSlideImgs,
      question: q,
    });
  }, []);

  const review = useReviewQueue({
    enabled: isReviewMode && !loading,
    keysOff: Boolean(selectedSlide || selectedQuestionForTags || selectedQuestionForMedia || questionForImageEdit
      || selectedDuplicateForReview || previewImage),
    questions,
    onCleared: handleReviewCleared,
    onOpenSlide: handleViewSlide,
  });
  const reviewDone = isReviewMode && questions.length > 0 && review.groups.length === 0;

  const renderRow = (q: HistoricalQuestion) => (
    <QuestionRow
      key={q.id}
      q={q}
      activeTab={activeTab}
      getImageSrc={getImageSrc}
      handleImgError={handleImgError}
      setPreviewImage={setPreviewImage}
      setSelectedQuestionForMedia={setSelectedQuestionForMedia}
      onEditImages={setQuestionForImageEdit}
      setSelectedQuestionForTags={setSelectedQuestionForTags}
      setSelectedDuplicateForReview={setSelectedDuplicateForReview}
      handleViewSlide={handleViewSlide}
      handleAcceptReview={isReviewMode ? (id) => review.accept([id]) : handleAcceptReview}
      handleConfirmFormat={handleConfirmFormat}
      onQuestionUpdated={handleQuestionUpdated}
      onQuestionDeleted={handleQuestionDeleted}
      resolvingId={resolvingId}
      tagFilter={tagFilter}
      setTagFilter={setTagFilter}
      highlight={appliedQuery}
      showReasonColumn={showReasonColumn}
      isCurrent={isReviewMode && q.id === review.currentId}
      onRemove={isReviewMode ? review.remove : undefined}
      onSkip={isReviewMode ? review.skip : undefined}
    />
  );

  return (
    <div className={isReviewMode ? 'space-y-6' : 'p-6 sm:p-8 lg:p-10 max-w-7xl mx-auto space-y-6'}>
      {/* Header (Questions page only; Needs Review header lives in NeedsReviewShell) */}
      {!isReviewMode && (
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between border-b border-slate-200/60 pb-5 gap-4">
          <div>
            <h1 className="text-[28px] sm:text-[32px] font-bold tracking-tight text-slate-900 leading-tight">
              Questions
            </h1>
            <p className="mt-1 text-[14px] text-slate-500 font-normal leading-relaxed">
              Verified, structured, and deduplicated questions across all historical QShala tournaments.
            </p>
          </div>

          {/* View Tabs */}
          <div className="flex items-center bg-slate-100 p-0.5 rounded-lg border border-slate-200/80 gap-0.5">
            <button
              type="button"
              onClick={() => setActiveTab('all')}
              className={`px-2.5 py-1 rounded text-[11.5px] font-semibold transition-all cursor-pointer whitespace-nowrap ${
                activeTab === 'all'
                  ? 'bg-white text-slate-900 shadow-xs'
                  : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              All Questions
            </button>
            <button
              type="button"
              onClick={() => setActiveTab('duplicates')}
              className={`flex items-center gap-1.5 px-2.5 py-1 rounded text-[11.5px] font-semibold transition-all cursor-pointer whitespace-nowrap ${
                activeTab === 'duplicates'
                  ? 'bg-amber-500 text-white shadow-xs'
                  : 'text-amber-700 hover:text-amber-800'
              }`}
            >
              <AlertTriangle className="h-3 w-3 shrink-0" />
              <span>Possible Duplicates</span>
              {duplicateCount > 0 && (
                <span className={`px-1.5 py-0.5 rounded-full text-[10px] font-bold leading-none ${
                  activeTab === 'duplicates' ? 'bg-white text-amber-600' : 'bg-amber-200 text-amber-900'
                }`}>
                  {duplicateCount}
                </span>
              )}
            </button>
          </div>
        </div>
      )}

      {/* Search & Filters Bar */}
      <VaultFilters
        query={query} setQuery={setQuery}
        matchMode={matchMode} setMatchMode={setMatchMode}
        onSearchSubmit={handleSearch}
        topic={topic} setTopic={setTopic}
        subtopic={subtopic} setSubtopic={setSubtopic}
        tagFilter={tagFilter} setTagFilter={setTagFilter}
        difficulty={difficulty} setDifficulty={setDifficulty}
        formatFilter={formatFilter} setFormatFilter={setFormatFilter}
        roundFilter={roundFilter} setRoundFilter={setRoundFilter}
        slotFilter={slotFilter} setSlotFilter={setSlotFilter}
        selectedDeckIds={selectedDeckIds} setSelectedDeckIds={setSelectedDeckIds}
        gradeMin={gradeMin} setGradeMin={setGradeMin}
        sortBy={sortBy} setSortBy={setSortBy}
        sortOrder={sortOrder} setSortOrder={setSortOrder}
        topicsList={topicsList}
        documentsList={documentsList}
        sourceCatalog={sourceCatalog}
        availableSubtopics={availableSubtopics}
      />

      {/* Error Banner if question bank request fails or times out */}
      {loadError && !loading && (
        <div className="mb-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50/90 px-4 py-3 text-[13.5px] text-amber-900">
          <div className="flex items-start gap-2.5">
            <AlertTriangle className="h-4 w-4 shrink-0 text-amber-600 mt-0.5" />
            <div>
              <span className="font-semibold">Unable to load the question bank:</span>{' '}
              <span className="text-amber-800">{loadError}</span>
            </div>
          </div>
          <button
            type="button"
            onClick={retryLoad}
            className="inline-flex items-center gap-1.5 self-start sm:self-auto rounded-lg border border-amber-300 bg-white px-3 py-1.5 text-[12.5px] font-medium text-amber-900 hover:bg-amber-100/70 transition-colors cursor-pointer"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Retry
          </button>
        </div>
      )}

      {activeTab === 'review' && (
        <div className="mb-3 flex flex-wrap items-center gap-2">
          <span className="text-[12px] font-medium text-slate-500 mr-1">Review Bucket:</span>
          {([
            { id: 'all', label: 'All Needs Review', count: reviewCount },
            { id: 'format', label: 'Format & Answer Issues', count: reviewFormatCount },
            { id: 'tag', label: 'Topic Tag Review', count: reviewTagCount },
          ] as const).map((opt) => (
            <button
              key={opt.id}
              type="button"
              onClick={() => setReviewKind(opt.id)}
              className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[12px] font-semibold transition cursor-pointer ${
                reviewKind === opt.id
                  ? 'border-sky-600 bg-sky-600 text-white shadow-xs'
                  : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
              }`}
            >
              <span>{opt.label}</span>
              <span className={`rounded-full px-1.5 py-0.5 text-[10px] font-bold leading-none ${
                reviewKind === opt.id ? 'bg-white/20 text-white' : 'bg-slate-100 text-slate-700'
              }`}>
                {opt.count}
              </span>
            </button>
          ))}
        </div>
      )}

      {activeTab === 'review' && (questions.length > 0 || review.cleared > 0) && (
        <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2 text-[12.5px] text-[#4B5263]" data-testid="review-progress">
          <p className="tabular-nums">
            <b className="text-[#1E222D]">{review.cleared} cleared by you today</b>, {reviewCount.toLocaleString()} left
          </p>
          <p className="flex flex-wrap gap-x-4 gap-y-1">
            {[['J', 'next'], ['K', 'back'], ['A', 'accept'], ['X', 'remove'], ['S', 'skip'], ['O', 'open slide'], ['U', 'undo']].map(([key, what]) => (
              <span key={key}>
                <kbd className="rounded border border-[#D8CBB0] bg-[#FFFCF5] px-1.5 py-0.5 font-mono text-[11px] font-bold text-[#1E222D]">{key}</kbd> {what}
              </span>
            ))}
          </p>
        </div>
      )}

      {/* Professional CMS Data Table */}
      <div className="rounded-xl border border-slate-200/80 bg-white shadow-sm shadow-slate-100/50 overflow-hidden">
        {loading ? (
          <TableSkeleton columns={showReasonColumn ? 4 : 3} />
        ) : (
          <div className="overflow-x-auto">
            <table
              className={`w-full ${showReasonColumn ? 'min-w-[820px]' : 'min-w-[820px]'} table-fixed text-left text-[13px] border-collapse`}
            >
              <thead>
                <tr className="border-b border-slate-200/70 bg-slate-100/70 font-semibold text-[12px] uppercase tracking-wider text-slate-600">
                  <th className={`py-3 px-4 ${showReasonColumn ? 'w-[41%]' : 'w-[56%]'}`}>Question</th>
                  <th className={`py-3 ${showReasonColumn ? 'pl-4 pr-3 w-[18%]' : 'pl-9 pr-4 w-[26%]'}`}>Topics</th>
                  {showReasonColumn && <th className="py-3 px-3 w-[21%]">Reason</th>}
                  <th className={`py-3 px-4 ${showReasonColumn ? 'w-[20%]' : 'w-[18%]'} text-right`}>Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {questions.length === 0 || reviewDone ? (
                  <tr>
                    <td colSpan={showReasonColumn ? 4 : 3} className="py-12 text-center text-slate-500">
                      {loadError ? (
                        <div className="space-y-2">
                          <p className="font-medium text-slate-700">Could not reach the question bank API.</p>
                          <p className="text-xs text-slate-500">{loadError}</p>
                          <button
                            type="button"
                            onClick={retryLoad}
                            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 transition-colors cursor-pointer"
                          >
                            <RefreshCw className="h-3.5 w-3.5" />
                            Retry loading questions
                          </button>
                        </div>
                      ) : activeTab === 'duplicates' ? (
                        'No possible duplicates pending review!'
                      ) : activeTab === 'review' ? (
                        hasMore ? 'This page is done. Load more to go on.' : 'Nothing needs review. All done!'
                      ) : (appliedQuery || query) ? (
                        <div className="flex flex-col items-center justify-center py-6 text-center space-y-2">
                          <div className="relative inline-block">
                            <QT
                              pose="box-yellow"
                              height={54}
                              interactive={true}
                              motion="bob"
                              speechBubble="Looked in every cardboard box — nothing here!"
                              bubblePosition="top"
                              alt="QT sitting in a yellow box looking skeptical"
                            />
                          </div>
                          <p className="text-sm font-semibold text-slate-800">
                            No questions contain &ldquo;{appliedQuery || query}&rdquo;. The cat looked in every box.
                          </p>
                          <p className="text-xs text-slate-500">
                            Try checking for typos or searching with a broader word.
                          </p>
                        </div>
                      ) : (
                        'No questions match your current search and filters.'
                      )}
                    </td>
                  </tr>
                ) : (
                  isReviewMode ? review.groups.map((group) => {
                    const ready = group.questions.filter(canAccept);
                    return (
                      <Fragment key={group.id}>
                        <tr className={{ quick: 'bg-[#E2F0E6]', look: 'bg-[#FFF0C7]', later: 'bg-[#EFE9DB]' }[group.effort]} data-testid="review-group">
                          <th scope="rowgroup" colSpan={4} className="px-4 py-2.5 text-left font-normal">
                            <div className="flex flex-wrap items-center justify-between gap-3">
                              <span className="text-[13.5px] font-bold text-[#1E222D]">
                                {group.title} <span className="tabular-nums text-[#4B5263]">({group.questions.length})</span>
                              </span>
                              {group.effort === 'quick' && ready.length > 1 && (
                                <button
                                  type="button"
                                  onClick={() => review.accept(ready.map((q) => q.id))}
                                  className="rounded-lg bg-[#2D8054] px-3 py-1.5 text-[12.5px] font-bold text-[#FFFCF5] hover:bg-[#256B46] cursor-pointer"
                                >
                                  Accept all {ready.length}
                                </button>
                              )}
                            </div>
                          </th>
                        </tr>
                        {group.questions.map(renderRow)}
                      </Fragment>
                    );
                  }) : questions.map(renderRow)
                )}
              </tbody>
            </table>
          </div>
        )}

        {/* Paging footer */}
        {!loading && !loadError && questions.length > 0 && (
          <div className="flex flex-col sm:flex-row items-center justify-between gap-3 border-t border-slate-100 bg-slate-50/50 px-4 py-3 text-[13px] text-slate-600">
            <span aria-live="polite">
              {total !== null
                ? `Showing ${questions.length.toLocaleString()} of ${total.toLocaleString()} questions`
                : `Showing ${questions.length.toLocaleString()} questions${hasMore ? ' (more available)' : ''}`}
            </span>
            {loadMoreError && (
              <span role="alert" className="text-amber-800">
                {loadMoreError}
              </span>
            )}
            {hasMore && (
              <button
                type="button"
                onClick={loadMore}
                disabled={loadingMore}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-4 py-1.5 text-[13px] font-semibold text-slate-800 hover:bg-slate-50 disabled:opacity-60 transition-colors cursor-pointer"
              >
                {loadingMore ? 'Loading…' : loadMoreError ? 'Try again' : 'Load more'}
              </button>
            )}
          </div>
        )}
      </div>

      {review.pending && (
        <div role="status" data-testid="undo-bar" className="fixed bottom-6 left-1/2 z-40 flex -translate-x-1/2 items-center gap-5 rounded-2xl border-2 border-[#F8B42C] bg-[#1E222D] py-2.5 pl-5 pr-3 text-[14px] font-semibold text-[#FFF9EA] shadow-xl">
          <span>{review.pending.label}</span>
          <button type="button" onClick={review.undo} className="rounded-lg bg-[#F8B42C] px-4 py-2 font-bold text-[#1E222D] hover:bg-[#FFC753] cursor-pointer">
            Undo (U)
          </button>
        </div>
      )}

      {/* Modals */}
      {selectedDuplicateForReview && (
        <DuplicateReviewModal
          question={selectedDuplicateForReview}
          resolvingId={resolvingId}
          onClose={() => setSelectedDuplicateForReview(null)}
          onResolve={handleResolveDuplicate}
        />
      )}

      {selectedSlide && (
        <SlideViewerModal
          isOpen={!!selectedSlide}
          onClose={() => setSelectedSlide(null)}
          slide={selectedSlide}
        />
      )}

      {selectedQuestionForTags && (
        <TagManagerModal
          isOpen={!!selectedQuestionForTags}
          onClose={() => setSelectedQuestionForTags(null)}
          question={selectedQuestionForTags}
          onSaved={handleQuestionTagsSaved}
          onFilterDeck={(id) => setSelectedDeckIds(id ? [id] : [])}
          availableTopics={topicsList.map((t) => t.topic)}
        />
      )}

      {selectedQuestionForMedia && (
        <MediaViewerModal
          question={selectedQuestionForMedia}
          onClose={() => setSelectedQuestionForMedia(null)}
        />
      )}

      {questionForImageEdit && (
        <MediaViewerModal
          question={questionForImageEdit}
          startInEditMode
          onQuestionUpdated={handleQuestionUpdated}
          onClose={() => setQuestionForImageEdit(null)}
        />
      )}

      {previewImage && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 backdrop-blur-sm p-4 cursor-pointer"
          onClick={() => setPreviewImage(null)}
        >
          <div
            className="relative max-w-4xl max-h-[90vh] bg-white rounded-xl shadow-2xl p-2 border border-slate-700 overflow-hidden cursor-default"
            onClick={(e) => e.stopPropagation()}
          >
            <button
              onClick={() => setPreviewImage(null)}
              className="absolute top-3 right-3 z-10 rounded-full bg-slate-900/70 p-1.5 text-white hover:bg-slate-900 transition-colors cursor-pointer"
            >
              <X className="h-5 w-5" />
            </button>
            <img
              src={getImageSrc(previewImage)}
              onError={() => previewImage && handleImgError(previewImage)}
              alt="Vault Visual Asset"
              className="max-h-[82vh] w-auto object-contain rounded-lg mx-auto"
            />
          </div>
        </div>
      )}
    </div>
  );
}
