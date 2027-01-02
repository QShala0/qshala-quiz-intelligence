import { useEffect, useRef, useState } from 'react';
import { api, isAbortError } from '../lib/api';
import { HistoricalQuestion, TopicItem, DocumentItem, SourceCatalog } from '../lib/types';
import { isPlaceholderIcon } from '../lib/placeholderIcons';

// Data-fetching + list-mutation logic for the Knowledge Base page (QShala priority plan P3-1).
// Extracted from knowledge-base/page.tsx's filter state, the two mount/topic-change effects,
// fetchQuestions, and the three handlers that mutate the `questions`/count state
// (handleQuestionTagsSaved, handleAcceptReview, handleResolveDuplicate).
//
// Design note on handleResolveDuplicate: in the original component it closes the page-level
// duplicate-review modal (setSelectedDuplicateForReview(null)) ONLY on success, and swallows
// errors without rethrowing -- a caller can't tell success from failure via try/catch, only by
// whether the modal closed. Reproducing that exactly (rather than a "cleaner" wrapper that
// rethrows) means this hook has to take the page's setSelectedDuplicateForReview setter as a
// parameter and call it itself, instead of trying to return a signal the page would act on.
export const PAGE_SIZE = 100;

// M7: what the question bank showed last time is remembered for this browser tab, so coming back to it (or switching a
// filter back) paints at once while the fresh answer is fetched in the background and replaces it. Module scope, so it
// survives moving to another page and back. The list is ALWAYS re-fetched; the remembered copy only fills the gap.
const REMEMBER_MS = 10 * 60 * 1000;
const REMEMBER_MAX_LISTS = 24;
interface RememberedList { at: number; items: HistoricalQuestion[]; total: number | null; hasMore: boolean }
interface RememberedMeta {
  at: number;
  topics: TopicItem[];
  docs: DocumentItem[];
  sources: SourceCatalog | null;
  dups: number;
  review: number;
  reviewFormat?: number;
  reviewTag?: number;
}
const rememberedLists = new Map<string, RememberedList>();
let rememberedMeta: RememberedMeta | null = null;

/** Forget everything remembered (a deck was added, changed or removed, or a question was edited). */
export function clearVaultCache(): void {
  rememberedLists.clear();
  rememberedMeta = null;
}

function recall(key: string): RememberedList | null {
  const hit = rememberedLists.get(key);
  if (!hit || Date.now() - hit.at > REMEMBER_MS) return null;
  rememberedLists.delete(key);       // re-insert: most recently used last
  rememberedLists.set(key, hit);
  return hit;
}

function remember(key: string, value: Omit<RememberedList, 'at'>): void {
  rememberedLists.delete(key);
  rememberedLists.set(key, { ...value, at: Date.now() });
  while (rememberedLists.size > REMEMBER_MAX_LISTS) {
    const oldest = rememberedLists.keys().next().value;
    if (oldest === undefined) break;
    rememberedLists.delete(oldest);
  }
}

function sameList(a: HistoricalQuestion[], b: HistoricalQuestion[]): boolean {
  return a.length === b.length && JSON.stringify(a) === JSON.stringify(b);
}

export function useVaultQuestions(
  initialTopic: string,
  setSelectedDuplicateForReview: (q: HistoricalQuestion | null) => void,
  initialDeckId: string = '',
  initialTab: 'all' | 'duplicates' | 'review' = 'all'
) {
  const [activeTab, setActiveTab] = useState<'all' | 'duplicates' | 'review'>(initialTab);
  const [reviewKind, setReviewKind] = useState<'all' | 'format' | 'tag'>('all');
  const [duplicateCount, setDuplicateCount] = useState<number>(() => rememberedMeta?.dups ?? 0);
  const [reviewCount, setReviewCount] = useState<number>(() => rememberedMeta?.review ?? 0);
  const [reviewFormatCount, setReviewFormatCount] = useState<number>(() => rememberedMeta?.reviewFormat ?? 0);
  const [reviewTagCount, setReviewTagCount] = useState<number>(() => rememberedMeta?.reviewTag ?? 0);

  const [query, setQuery] = useState('');
  // exact: every typed word must appear in the question. smart: semantic ranking (can return loosely related questions).
  const [matchMode, setMatchMode] = useState<'exact' | 'smart'>('exact');
  // The query the rows on screen were actually fetched with (the box may already hold newer, unsearched text).
  const [appliedQuery, setAppliedQuery] = useState('');
  const [topic, setTopic] = useState(initialTopic);
  const [subtopic, setSubtopic] = useState('');
  const [tagFilter, setTagFilter] = useState('');
  const [difficulty, setDifficulty] = useState('');
  const [formatFilter, setFormatFilter] = useState('');
  const [roundFilter, setRoundFilter] = useState('');
  const [slotFilter, setSlotFilter] = useState('');
  const [selectedDeckIds, setSelectedDeckIds] = useState<string[]>(() => (initialDeckId ? [initialDeckId] : []));
  const [gradeMin, setGradeMin] = useState<number | ''>('');
  const [sortBy, setSortBy] = useState('created_at');
  const [sortOrder, setSortOrder] = useState<'desc' | 'asc'>('desc');

  const [topicsList, setTopicsList] = useState<TopicItem[]>(() => rememberedMeta?.topics ?? []);
  const [documentsList, setDocumentsList] = useState<DocumentItem[]>(() => rememberedMeta?.docs ?? []);
  const [sourceCatalog, setSourceCatalog] = useState<SourceCatalog | null>(() => rememberedMeta?.sources ?? null);
  const [availableSubtopics, setAvailableSubtopics] = useState<string[]>([]);
  const [questions, setQuestions] = useState<HistoricalQuestion[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  // Paging: the server sends one page at a time plus the true number of matches in X-Total-Count.
  const [total, setTotal] = useState<number | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [loadMoreError, setLoadMoreError] = useState<string | null>(null);
  const [resolvingId, setResolvingId] = useState<string | null>(null);

  // Performance backlog item 4 (QSHALA_PERFORMANCE_IDEAS.md): every filter change fired a full
  // re-fetch without cancelling whatever fetch was already in flight. On a fast typist / fast
  // clicker, several stale requests could land out of order and the last *response to arrive*
  // (not the last filter set) would win, occasionally flashing stale results after the real
  // answer. Track the in-flight request so a new one can cancel it first.
  const inFlightRequest = useRef<AbortController | null>(null);
  const prevQueryRef = useRef<string>('');

  // Fetch topics list, documents list, duplicate count, and review count in parallel on mount (P0-4)
  const loadMetadata = async () => {
    const [topicsResult, docsResult, sourcesResult, dupsResult, reviewResult] = await Promise.allSettled([
      api.getTopics(),
      api.listDocuments(),
      api.getDocumentSources(),
      api.getDuplicateCount(),
      api.getReviewCounts(),
    ]);

    // Keep what came back for next time (a failed part keeps its previously remembered value).
    rememberedMeta = {
      at: Date.now(),
      topics: topicsResult.status === 'fulfilled' ? topicsResult.value : rememberedMeta?.topics ?? [],
      docs: docsResult.status === 'fulfilled' ? docsResult.value : rememberedMeta?.docs ?? [],
      sources: sourcesResult.status === 'fulfilled' ? sourcesResult.value : rememberedMeta?.sources ?? null,
      dups: dupsResult.status === 'fulfilled' ? dupsResult.value.count : rememberedMeta?.dups ?? 0,
      review: reviewResult.status === 'fulfilled' ? reviewResult.value.count : rememberedMeta?.review ?? 0,
      reviewFormat: reviewResult.status === 'fulfilled' ? reviewResult.value.format_count : rememberedMeta?.reviewFormat ?? 0,
      reviewTag: reviewResult.status === 'fulfilled' ? reviewResult.value.tag_count : rememberedMeta?.reviewTag ?? 0,
    };

    if (topicsResult.status === 'fulfilled') {
      setTopicsList(topicsResult.value);
    } else {
      console.error('Failed to load topics:', topicsResult.reason);
    }

    if (docsResult.status === 'fulfilled') {
      setDocumentsList(docsResult.value);
    } else {
      console.error('Failed to load documents:', docsResult.reason);
    }

    if (sourcesResult.status === 'fulfilled') {
      setSourceCatalog(sourcesResult.value);
    } else {
      console.warn('Failed to load document sources:', sourcesResult.reason);
    }

    if (dupsResult.status === 'fulfilled') {
      setDuplicateCount(dupsResult.value.count);
    } else {
      console.error('Failed to load duplicate count:', dupsResult.reason);
    }

    if (reviewResult.status === 'fulfilled') {
      setReviewCount(reviewResult.value.count);
      setReviewFormatCount(reviewResult.value.format_count);
      setReviewTagCount(reviewResult.value.tag_count);
    } else {
      // review count is best-effort
      console.warn('Failed to load review count:', reviewResult.reason);
    }
  };

  useEffect(() => {
    void Promise.resolve().then(loadMetadata);
  }, []);

  // When topic changes, load topic summary for subtopics
  useEffect(() => {
    if (topic) {
      api.getTopicSummary(topic)
        .then((summary) => setAvailableSubtopics(summary.subtopics || []))
        .catch(() => setAvailableSubtopics([]));
    } else {
      setAvailableSubtopics([]);
      setSubtopic('');
    }
  }, [topic]);

  const searchParams = (offset: number, signal: AbortSignal) => ({
    query: query.trim() || undefined,
    match: matchMode,
    topic: topic || undefined,
    subtopic: subtopic || undefined,
    tag: tagFilter.trim() || undefined,
    difficulty: difficulty || undefined,
    question_format: formatFilter || undefined,
    round_type: roundFilter || undefined,
    slot: slotFilter || undefined,
    document_ids: selectedDeckIds.length > 0 ? selectedDeckIds : undefined,
    grade_min: gradeMin !== '' ? Number(gradeMin) : undefined,
    duplicate_status: activeTab === 'duplicates' ? 'POSSIBLE_DUPLICATE' : undefined,
    // All Questions shows only trusted questions; possible duplicates and review items live on their own tabs.
    held: activeTab === 'all' ? ('exclude' as const) : undefined,
    sort_by: sortBy,
    sort_order: sortOrder,
    limit: PAGE_SIZE,
    offset,
    signal,
  });

  // Append the next page to what is already shown. A newer search (filters changed) supersedes it via the same
  // abort controller, and rows already shown are never added twice.
  const loadMore = async () => {
    if (loadingMore || loading || !hasMore) return;
    const controller = new AbortController();
    inFlightRequest.current?.abort();
    inFlightRequest.current = controller;
    setLoadingMore(true);
    setLoadMoreError(null);
    try {
      // `total` already holds the review total for the active bucket and format filter (set by fetchQuestions).
      const { items, total: matches } = activeTab === 'review'
        ? { items: await api.getReviewCandidates(controller.signal, questions.length, PAGE_SIZE, reviewKind, formatFilter || undefined, roundFilter || undefined), total }
        : await api.searchQuestionsPage(searchParams(questions.length, controller.signal));
      if (inFlightRequest.current !== controller) return;
      const seen = new Set(questions.map((q) => q.id));
      const fresh = items.filter((q) => !seen.has(q.id));
      const merged = [...questions, ...fresh];
      setQuestions(merged);
      if (matches !== null) setTotal(matches);
      setHasMore(items.length === 0 ? false : matches !== null ? merged.length < matches : items.length === PAGE_SIZE);
    } catch (err) {
      if (isAbortError(err) || controller.signal.aborted) return;
      console.error(err);
      if (inFlightRequest.current === controller) {
        setLoadMoreError(err instanceof Error && err.message ? err.message : 'Could not load more questions.');
      }
    } finally {
      if (inFlightRequest.current === controller) setLoadingMore(false);
    }
  };

  const fetchQuestions = async () => {
    // Cancel whatever fetch is still in flight before starting a new one -- its response, if it
    // ever arrives, belongs to filters the user has already moved past.
    inFlightRequest.current?.abort();
    const controller = new AbortController();
    inFlightRequest.current = controller;

    // A remembered copy of this exact list fills the screen at once; the fresh answer below replaces it.
    const listKey = activeTab === 'review' ? null : JSON.stringify({ ...searchParams(0, controller.signal), signal: undefined });
    const remembered = listKey ? recall(listKey) : null;
    if (remembered) {
      setAppliedQuery(query.trim());
      setQuestions(remembered.items);
      setTotal(remembered.total);
      setHasMore(remembered.hasMore);
      setLoading(false);
    } else {
      setLoading(true);
    }
    setLoadError(null);
    setLoadMoreError(null);
    setLoadingMore(false);
    try {
      if (activeTab === 'review') {
        const fmt = formatFilter || undefined;
        const rnd = roundFilter || undefined;
        const [data, counts, filtered] = await Promise.all([
          api.getReviewCandidates(controller.signal, 0, PAGE_SIZE, reviewKind, fmt, rnd),
          api.getReviewCounts(undefined, controller.signal),
          fmt || rnd ? api.getReviewCounts(fmt, controller.signal, rnd) : Promise.resolve(null),
        ]);
        if (inFlightRequest.current !== controller) return;
        setQuestions(data);
        setReviewCount(counts.count);
        setReviewFormatCount(counts.format_count);
        setReviewTagCount(counts.tag_count);
        const shown = filtered ?? counts;
        const activeTotal =
          reviewKind === 'format' ? shown.format_count : reviewKind === 'tag' ? shown.tag_count : shown.count;
        setTotal(activeTotal);
        setHasMore(data.length > 0 && data.length < activeTotal);
        return;
      }
      const { items, total: matches } = await api.searchQuestionsPage(searchParams(0, controller.signal));
      if (inFlightRequest.current !== controller) return;
      const more = matches !== null ? items.length < matches : items.length === PAGE_SIZE;
      if (listKey) remember(listKey, { items, total: matches, hasMore: more });
      setAppliedQuery(query.trim());
      // Identical to what is already on screen (the remembered copy was still right): leave it, no re-render flicker.
      if (!remembered || !sameList(remembered.items, items)) setQuestions(items);
      setTotal(matches);
      setHasMore(more);
    } catch (err) {
      // A superseded request aborting itself is expected traffic, not a failure -- don't log it
      // or flip off the loading state on behalf of the request that replaced it.
      if (isAbortError(err) || controller.signal.aborted) return;
      console.error(err);
      if (inFlightRequest.current === controller) {
        const message =
          err instanceof Error && err.message
            ? err.message
            : 'Unable to reach the question bank API.';
        setLoadError(message);
      }
    } finally {
      if (inFlightRequest.current === controller) {
        setLoading(false);
      }
    }
  };

  const retryLoad = () => {
    loadMetadata();
    fetchQuestions();
  };

  useEffect(() => {
    fetchQuestions();
    // Abort on unmount too, not just on the next filter change, so a pending request can't set
    // state on an unmounted component.
    return () => inFlightRequest.current?.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeTab, reviewKind, topic, subtopic, tagFilter, difficulty, formatFilter, roundFilter, slotFilter, selectedDeckIds, gradeMin, sortBy, sortOrder, matchMode]);

  useEffect(() => {
    if (prevQueryRef.current !== '' && query === '') {
      fetchQuestions();
    }
    prevQueryRef.current = query;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query]);

  const handleSearch = (e: React.FormEvent) => {
    e.preventDefault();
    fetchQuestions();
  };

  const handleQuestionTagsSaved = (updated: HistoricalQuestion) => {
    clearVaultCache();
    // Editing tags confirms a human label, so the question leaves the review queue.
    if (activeTab === 'review') {
      setQuestions((prev) => prev.filter((item) => item.id !== updated.id));
      setReviewCount((prev) => Math.max(0, prev - 1));
      window.dispatchEvent(new CustomEvent('qshala:review-counts-changed'));
      return;
    }
    setQuestions((prev) =>
      prev.map((item) => (item.id === updated.id ? { ...item, ...updated } : item))
    );
  };

  // A question was changed in place (e.g. its Arrange order was entered by hand): show the saved version, and in the
  // Needs Review tab refetch so it leaves the queue if nothing else is outstanding.
  const handleQuestionUpdated = (updated: HistoricalQuestion) => {
    clearVaultCache();
    setQuestions((prev) => prev.map((item) => (item.id === updated.id ? { ...item, ...updated } : item)));
    if (activeTab === 'review') {
      fetchQuestions();
    }
  };

  // "Confirm reading": a person checked the flagged format reading.
  const handleConfirmFormat = async (questionId: string) => {
    setResolvingId(questionId);
    try {
      await api.acceptFormatReview(questionId);
      clearVaultCache();
      await fetchQuestions();
      try {
        const counts = await api.getReviewCounts();
        setReviewCount(counts.count);
        setReviewFormatCount(counts.format_count);
        setReviewTagCount(counts.tag_count);
        window.dispatchEvent(new CustomEvent('qshala:review-counts-changed'));
      } catch { /* best-effort */ }
    } catch (err) {
      console.error('Failed to confirm the format reading:', err);
    } finally {
      setResolvingId(null);
    }
  };

  const handleAcceptReview = async (questionId: string) => {
    setResolvingId(questionId);
    try {
      await api.acceptReview(questionId);
      clearVaultCache();
      setQuestions((prev) => prev.filter((q) => q.id !== questionId));
      setReviewCount((prev) => Math.max(0, prev - 1));
      window.dispatchEvent(new CustomEvent('qshala:review-counts-changed'));
    } catch (err) {
      console.error('Failed to accept review question:', err);
    } finally {
      setResolvingId(null);
    }
  };

  const handleResolveDuplicate = async (
    questionId: string,
    action: 'CONFIRM_DUPLICATE' | 'DISMISS_UNIQUE',
    keep: 'EXISTING' | 'CANDIDATE' = 'EXISTING'
  ) => {
    setResolvingId(questionId);
    try {
      await api.resolveDuplicate(questionId, action, undefined, keep);
      clearVaultCache();
      setQuestions((prev) => prev.filter((q) => q.id !== questionId));
      setDuplicateCount((prev) => Math.max(0, prev - 1));
      setSelectedDuplicateForReview(null);
    } catch (err) {
      console.error('Failed to resolve duplicate:', err);
    } finally {
      setResolvingId(null);
    }
  };

  const handleQuestionDeleted = (questionId: string) => {
    clearVaultCache();
    setQuestions((prev) => prev.filter((q) => q.id !== questionId));
    setTotal((prev) => (prev !== null ? Math.max(0, prev - 1) : null));
    if (activeTab === 'duplicates') {
      setDuplicateCount((prev) => Math.max(0, prev - 1));
    } else if (activeTab === 'review') {
      setReviewCount((prev) => Math.max(0, prev - 1));
      window.dispatchEvent(new CustomEvent('qshala:review-counts-changed'));
    }
  };

  // Needs Review: these were accepted or removed, one or many at once.
  const handleReviewCleared = (ids: string[]) => {
    clearVaultCache();
    setQuestions((prev) => prev.filter((q) => !ids.includes(q.id)));
    setTotal((prev) => (prev !== null ? Math.max(0, prev - ids.length) : null));
    window.dispatchEvent(new CustomEvent('qshala:review-counts-changed'));
    api.getReviewCounts()
      .then((counts) => {
        setReviewCount(counts.count);
        setReviewFormatCount(counts.format_count);
        setReviewTagCount(counts.tag_count);
      })
      .catch(() => { /* best-effort */ });
  };

  return {
    activeTab, setActiveTab,
    reviewKind, setReviewKind,
    duplicateCount, setDuplicateCount,
    reviewCount, setReviewCount,
    reviewFormatCount, reviewTagCount,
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
    fetchQuestions, retryLoad, handleSearch,
    handleQuestionTagsSaved, handleAcceptReview, handleResolveDuplicate,
    handleQuestionUpdated, handleConfirmFormat, handleQuestionDeleted, handleReviewCleared,
  };
}

// Re-exported so page.tsx (and QuestionRow) can share the exact same filter without importing
// from two different places.
export { isPlaceholderIcon };
