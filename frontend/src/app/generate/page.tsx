'use client';

import { useEffect, useMemo, useRef, useState } from 'react';
import { useRouter } from 'next/navigation';
import { ArrowUp, Check, History, Play, Plus, RefreshCw, Sparkles, Trash2, Star, Volume2, Video, Pin, X } from 'lucide-react';
import { getApiBase, resolveMediaUrl } from '../../lib/api';
import { HistoricalQuestion, SourceCatalog } from '../../lib/types';
import BankPickerDrawer from '../../components/BankPickerDrawer';
import SourceMultiPicker, { summarizeSelectedSources } from '../../components/SourceMultiPicker';
import { FORMAT_FILTER_OPTIONS, hasStructuredView, formatStyle } from '../../lib/formatPayloads';
import StructuredFormatBody from '../../components/formats/StructuredFormatBody';
import QT, { PawIcon } from '../../components/ui/QT';
import QTAnim from '../../components/ui/QTAnim';
import YarnPlayCat from '../../components/mascot/YarnPlayCat';
import VoiceInputButton from '../../components/VoiceInputButton';
import { buildVocabulary } from '../../lib/voiceVocabulary';

type DraftQ = {
  id: string;
  question_text: string;
  answer: string;
  topic_l1?: string | null;
  subtopic_l2?: string | null;
  difficulty?: string | null;
  image_dependent?: boolean;
  question_images?: string[];
  answer_images?: string[];
  image_refs?: string[];
  question_format?: string | null;
  format_payload?: any;
  slot?: string | null;
  play_mode?: string | null;
  topic_label?: string | null;
  document_id?: string | null;
  document_title?: string | null;
  occurrence_count?: number | null;
  repeat_count?: number | null;
  is_varsity?: boolean | null;
  round_stage?: string | null;
  star_marked?: boolean | null;
  source_year?: number | null;
  curiosity_score?: number | null;
  has_audio?: boolean | null;
  has_video?: boolean | null;
};

type FulfillmentSuggestion = {
  action: 'add_adjacent' | 'relax';
  count: number;
  flag?: string;
};

type Fulfillment = {
  requested: number;
  delivered: number;
  short: boolean;
  padded: number;
  off_difficulty: number;
  suggestions: FulfillmentSuggestion[];
  note: string;
};

type BriefData = {
  prompt: string;
  query: string;
  count: number;
  filters: Record<string, unknown>;
  ramp?: boolean;
  hard_bias?: string | null;
  framing?: string | null;
  source?: string;
  format_filter?: string | null;
  locality?: string | null;
  venue_type?: string | null;
  tone?: string[];
  cross_topic_padding?: boolean;
  topics_l1?: string[];
  subtopics_l2?: string[];
  include_reserve?: boolean;
  include_example?: boolean;
};

type EngineStatus = {
  gemini_breaker_open?: boolean;
  gemini_configured?: boolean;
};

type PromptHistoryItem = {
  id: string;
  prompt: string;
  is_refinement: boolean;
  question_count: number;
  engine_used?: string | null;
  created_at?: string | null;
};

function formatRelativeTime(iso?: string | null): string {
  if (!iso) return '';
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return '';
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (diffSec < 60) return 'Just now';
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin}m ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr}h ago`;
  const diffDays = Math.floor(diffHr / 24);
  if (diffDays === 1) return 'Yesterday';
  if (diffDays < 7) return `${diffDays}d ago`;
  return new Date(ts).toLocaleDateString();
}

type Draft = {
  message: string;
  questions: DraftQ[];
  bank_size: number;
  brief: BriefData;
  fulfillment?: Fulfillment;
  stages?: string[];
  narrative_arc?: string | null;
  curator_status?: 'curated' | 'fallback' | 'empty' | 'disabled';
};

const STAGES = ['Reading your brief', 'Searching the archive', 'Weeding out repeats', 'Shaping the order', 'Writing the intro'];
const FALLBACK_STARTERS = [
  '10 evergreen questions on Indian startups',
  'A tough 15-question finals round on banking and money',
  'Warm-up quiz on brands and logos, no images',
];

// (format counts: see components/FormatCounts.tsx)
async function apiFetch<T>(path: string, body?: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${getApiBase()}${path}`, {
      method: body === undefined ? 'GET' : 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
      // A stuck AI call must not leave the screen spinning forever.
      signal: AbortSignal.timeout(120_000),
    });
  } catch (e) {
    if (e instanceof Error && (e.name === 'TimeoutError' || e.name === 'AbortError')) {
      throw new Error('This is taking longer than expected. Please try again in a moment.');
    }
    throw new Error('Could not reach the server. Check your connection and try again.');
  }
  if (!res.ok) {
    const j = await res.json().catch(() => null);
    const d = j && typeof j === 'object' ? (j as { detail?: unknown }).detail : undefined;
    throw new Error(
      typeof d === 'string' && d
        ? d
        : Array.isArray(d)
        ? 'Some of the details you entered are not valid. Please check and try again.'
        : `Something went wrong (${res.status}). Please try again.`,
    );
  }
  try {
    return (await res.json()) as T;
  } catch {
    throw new Error('The server sent an unexpected response. Please try again.');
  }
}

export default function QuizzerHome() {
  const router = useRouter();
  const [prompt, setPrompt] = useState('');
  const [starters, setStarters] = useState<string[]>(FALLBACK_STARTERS);
  const [loading, setLoading] = useState(false);
  const [stage, setStage] = useState(0);
  const [error, setError] = useState('');
  const [draft, setDraft] = useState<Draft | null>(null);
  const [qs, setQs] = useState<DraftQ[]>([]);
  const [checked, setChecked] = useState<Set<string>>(new Set());
  const [lockedIds, setLockedIds] = useState<Set<string>>(new Set());
  const [saving, setSaving] = useState(false);
  const [lastPrompt, setLastPrompt] = useState('');
  // The prompt the quiz was first created from. Follow-ups ("make it harder") change lastPrompt, but the saved
  // quiz is named after, and remembers, this one.
  const [initialPrompt, setInitialPrompt] = useState('');
  const [promptHistory, setPromptHistory] = useState<string[]>([]);
  const [bankOpen, setBankOpen] = useState(false);
  const [isFocused, setIsFocused] = useState(false);
  const [showCelebration, setShowCelebration] = useState(false);
  const [engineStatus, setEngineStatus] = useState<EngineStatus | null>(null);
  const [savedHistory, setSavedHistory] = useState<PromptHistoryItem[]>([]);
  const [historyOpen, setHistoryOpen] = useState(false);

  // Mascot celebration when draft completes
  const prevDraftRef = useRef<Draft | null>(null);
  useEffect(() => {
    if (draft && !prevDraftRef.current) {
      setShowCelebration(true);
      const timer = setTimeout(() => setShowCelebration(false), 3500);
      return () => clearTimeout(timer);
    }
    prevDraftRef.current = draft;
  }, [draft]);

  // Tab title Easter egg when generating: "🐾 Generating quiz... | QShala AI"
  useEffect(() => {
    if (loading) {
      const originalTitle = document.title;
      document.title = '🐾 Generating quiz... | QShala AI';
      return () => {
        document.title = originalTitle;
      };
    }
  }, [loading]);

  // Brief chips state
  const [editCount, setEditCount] = useState<number>(10);
  const [editDifficulty, setEditDifficulty] = useState<string>('balanced');
  const [editAudience, setEditAudience] = useState<string>('general');
  const [editLocality, setEditLocality] = useState<string>('');
  const [editFormat, setEditFormat] = useState<string>('');
  const [editSourceIds, setEditSourceIds] = useState<string[]>([]);
  const [isEditingChips, setIsEditingChips] = useState<boolean>(false);

  const [selectedSourceIds, setSelectedSourceIds] = useState<string[]>([]);
  const [sourceCatalog, setSourceCatalog] = useState<SourceCatalog | null>(null);

  // Refine box state
  const [refineText, setRefineText] = useState('');

  // Voice input state tracking
  const mainPromptBaseRef = useRef<string>('');
  const refineBaseRef = useRef<string>('');

  const pageVocabulary = useMemo(
    () => buildVocabulary(sourceCatalog),
    [sourceCatalog]
  );

  // Interactive topic change state
  const [cardTopicEdit, setCardTopicEdit] = useState<string | null>(null);
  const [cardTopicInput, setCardTopicInput] = useState<string>('');

  const area = useRef<HTMLTextAreaElement>(null);

  function refreshEngineStatus() {
    apiFetch<EngineStatus>('/prompt-quiz/metrics')
      .then((m) => setEngineStatus(m))
      .catch(() => {});
  }

  function refreshSavedHistory() {
    apiFetch<{ items: PromptHistoryItem[] }>('/prompt-quiz/history?limit=30')
      .then((res) => {
        if (Array.isArray(res.items)) setSavedHistory(res.items);
      })
      .catch(() => {});
  }

  async function deleteHistoryItem(id: string) {
    setSavedHistory((prev) => prev.filter((item) => item.id !== id));
    try {
      await apiFetch(`/prompt-quiz/history/${encodeURIComponent(id)}`, { method: 'DELETE' });
    } catch {
      refreshSavedHistory();
    }
  }

  async function clearSavedHistory() {
    setSavedHistory([]);
    try {
      await apiFetch('/prompt-quiz/history', { method: 'DELETE' });
    } catch {
      refreshSavedHistory();
    }
  }

  useEffect(() => {
    apiFetch<{ starters: string[] }>('/prompt-quiz/starters')
      .then((d) => {
        if (Array.isArray(d.starters) && d.starters.length > 0) {
          setStarters(d.starters.slice(0, 4));
        }
      })
      .catch(() => {});
    apiFetch<SourceCatalog>('/documents/sources').then(setSourceCatalog).catch(() => setSourceCatalog(null));
    refreshEngineStatus();
    refreshSavedHistory();
  }, []);

  useEffect(() => {
    if (!loading) return;
    const t = setInterval(() => setStage((s) => Math.min(s + 1, STAGES.length - 1)), 700);
    return () => clearInterval(t);
  }, [loading]);

  useEffect(() => {
    const el = area.current;
    if (el) { el.style.height = 'auto'; el.style.height = Math.min(el.scrollHeight, 220) + 'px'; }
  }, [prompt]);

  function syncChipsFromBrief(b: BriefData) {
    setEditCount(b.count || 10);
    setEditDifficulty(b.hard_bias || 'balanced');
    setEditAudience((b.filters?.audience as string) || 'general');
    setEditLocality(b.locality || '');
    setEditFormat(b.format_filter || '');
    setEditSourceIds(
      Array.isArray(b.filters?.document_ids)
        ? (b.filters.document_ids as unknown[]).map(String)
        : []
    );
    setIsEditingChips(false);
  }

  function quizOptions(sourceIdsOverride?: string[]): Record<string, unknown> {
    const activeIds = sourceIdsOverride !== undefined ? sourceIdsOverride : selectedSourceIds;
    const labels = activeIds.length > 0 ? summarizeSelectedSources(activeIds, sourceCatalog) : [];
    return {
      include_reserve: false,
      include_example: false,
      ...(activeIds.length > 0 ? { document_ids: activeIds, ...(labels.length > 0 ? { source_labels: labels } : {}) } : {}),
    };
  }

  async function run(
    text = prompt,
    extraPayload?: { previous_brief?: unknown; keep_ids?: string[]; optionsOverride?: Record<string, unknown> }
  ) {
    const p = text.trim();
    if (p.length < 2 || loading) return;
    setError(''); setStage(0); setLoading(true);
    try {
      const { optionsOverride, ...restPayload } = extraPayload || {};
      const payload: Record<string, unknown> = {
        prompt: p,
        options: optionsOverride ?? quizOptions(),
        ...restPayload,
      };
      const d = await apiFetch<Draft>('/prompt-quiz/draft', payload);
      setDraft(d);
      setQs(d.questions);
      setChecked(new Set(d.questions.map((q) => q.id)));
      setLastPrompt(p);
      if (!restPayload.previous_brief) { setInitialPrompt(p); setPromptHistory([p]); }
      syncChipsFromBrief(d.brief);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Something went wrong');
    } finally {
      setLoading(false);
      refreshEngineStatus();
      refreshSavedHistory();
    }
  }

  async function swapSingleWithTopic(id: string, slotIndex: number, targetTopic: string) {
    const t = targetTopic.trim();
    if (!t || loading || !draft) return;
    setError(''); setLoading(true); setStage(0);
    try {
      const currentQuestions = qs.map((q, idx) => ({
        index: idx + 1,
        id: q.id,
        question_text: q.question_text,
        topic: q.subtopic_l2 || q.topic_l1,
      }));
      const d = await apiFetch<Draft>('/prompt-quiz/draft', {
        prompt: `replace question ${slotIndex} with ${t}`,
        previous_brief: draft.brief,
        options: quizOptions(),
        keep_ids: qs.filter((q) => q.id !== id && checked.has(q.id)).map((q) => q.id),
        current_questions: currentQuestions,
      });
      setDraft(d);
      setQs(d.questions);
      setChecked(new Set(d.questions.map((q) => q.id)));
      setCardTopicEdit(null);
      setCardTopicInput('');
      syncChipsFromBrief(d.brief);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Swap failed');
    } finally {
      setLoading(false);
    }
  }


  async function swap(id: string) {
    if (loading) return;
    try {
      const nq = await apiFetch<DraftQ>('/prompt-quiz/swap', {
        prompt: lastPrompt,
        question_id: id,
        keep_ids: qs.map((q) => q.id),
        options: quizOptions(),
      });
      setQs((cur) => cur.map((q) => (q.id === id ? nq : q)));
      setChecked((cur) => {
        const next = new Set(cur);
        next.delete(id);
        next.add(nq.id);
        return next;
      });
      setLockedIds((cur) => {
        if (!cur.has(id)) return cur;
        const next = new Set(cur);
        next.delete(id);
        return next;
      });
    } catch {
      setError('No other matching question found for that slot.');
    }
  }

  function addFromBank(h: HistoricalQuestion) {
    const nq: DraftQ = {
      id: h.id,
      question_text: h.question_text,
      answer: h.answer,
      topic_l1: h.topic,
      subtopic_l2: h.subtopic ?? null,
      difficulty: h.difficulty ?? null,
      question_images: h.question_images ?? undefined,
      answer_images: h.answer_images ?? undefined,
      image_refs: h.image_refs ?? undefined,
      question_format: h.question_format ?? null,
      format_payload: h.format_payload ?? undefined,
      slot: h.slot ?? null,
      play_mode: h.play_mode ?? null,
      topic_label: h.topic_label ?? null,
      document_id: h.document_id,
      document_title: h.document_title ?? null,
    };
    setQs((cur) => (cur.some((x) => x.id === nq.id) ? cur : [...cur, nq]));
    setChecked((cur) => new Set(cur).add(nq.id));
  }

  function removeQuestion(id: string) {
    setQs((c) => c.filter((x) => x.id !== id));
    setChecked((cur) => {
      const next = new Set(cur);
      next.delete(id);
      return next;
    });
  }

  async function save() {
    const selectedIds = qs.filter((q) => checked.has(q.id)).map((q) => q.id);
    if (selectedIds.length === 0 || saving) return;
    setSaving(true);
    try {
      const r = await apiFetch<{ quiz_id: string }>('/prompt-quiz/save', {
        prompt: promptHistory[0] || initialPrompt || lastPrompt,
        ...(promptHistory.length > 1 ? { prompts: promptHistory } : {}),
        question_ids: selectedIds,
        brief: draft?.brief,
      });
      router.push(`/quizzes/${r.quiz_id}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed');
      setSaving(false);
    }
  }

  const toggle = (set: Set<string>, id: string, fn: (s: Set<string>) => void) => {
    const n = new Set(set);
    if (n.has(id)) n.delete(id); else n.add(id);
    fn(n);
  };

  async function handleRefine(overrideText?: string) {
    const textToUse = (overrideText !== undefined ? overrideText : refineText).trim();
    if (!textToUse || loading || !draft) return;

    // Locked questions are explicitly kept; unchecked questions are excluded
    const keptIds = lockedIds.size > 0
      ? qs.filter((q) => lockedIds.has(q.id) && checked.has(q.id)).map((q) => q.id)
      : [];
    const excludedIds = qs.filter((q) => !checked.has(q.id)).map((q) => q.id);
    const currentQuestions = qs.map((q, idx) => ({
      index: idx + 1,
      id: q.id,
      question_text: q.question_text,
      topic: q.subtopic_l2 || q.topic_l1,
    }));

    setError(''); setLoading(true); setStage(0);
    try {
      const d = await apiFetch<Draft>('/prompt-quiz/draft', {
        prompt: textToUse,
        previous_brief: draft.brief,
        options: quizOptions(),
        keep_ids: keptIds,
        exclude_ids: excludedIds,
        current_questions: currentQuestions,
      });
      setDraft(d);
      setQs(d.questions);
      setChecked(new Set(d.questions.map((q) => q.id)));
      setLockedIds((prev) => new Set([...prev].filter((id) => d.questions.some((q) => q.id === id))));

      setRefineText('');
      setLastPrompt(textToUse);
      setPromptHistory((prev) => {
        if (prev[prev.length - 1] === textToUse) return prev;
        return [...prev, textToUse];
      });
      syncChipsFromBrief(d.brief);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Refinement failed');
    } finally {
      setLoading(false);
      refreshEngineStatus();
      refreshSavedHistory();
    }
  }

  async function handleRedoChips() {
    if (!draft || loading) return;
    const nextFilters: Record<string, unknown> = {
      ...(draft.brief.filters || {}),
      audience: editAudience === 'general' ? null : editAudience,
    };
    const nextOptions = quizOptions(editSourceIds);
    if (editSourceIds.length > 0) {
      nextFilters.document_ids = editSourceIds;
      nextFilters.source_labels = summarizeSelectedSources(editSourceIds, sourceCatalog);
      delete nextFilters.deck_filter;
    } else {
      delete nextFilters.document_ids;
      delete nextFilters.deck_filter;
      delete nextFilters.source_labels;
      nextOptions.document_ids = null;
      nextOptions.deck_filter = null;
      nextOptions.source_labels = null;
    }
    setSelectedSourceIds(editSourceIds);
    const updatedBrief: Record<string, unknown> = {
      ...draft.brief,
      count: editCount,
      hard_bias: editDifficulty === 'balanced' ? null : editDifficulty,
      filters: nextFilters,
      locality: editLocality.trim() || null,
      format_filter: editFormat || null,
      include_reserve: false,
      include_example: false,
    };
    await run(lastPrompt, { previous_brief: updatedBrief, optionsOverride: nextOptions });
  }

  async function handleSuggestion(s: FulfillmentSuggestion) {
    if (!draft || loading) return;
    if (s.action === 'add_adjacent') {
      const nextBrief = { ...draft.brief, cross_topic_padding: true };
      await run(lastPrompt, { previous_brief: nextBrief });
    } else if (s.action === 'relax') {
      if (s.flag === 'format') {
        const nextBrief = { ...draft.brief, format_filter: null };
        await run(lastPrompt, { previous_brief: nextBrief });
      } else if (s.flag === 'no_images') {
        const nextFilters = { ...(draft.brief.filters || {}), no_images: false, exclude_image: false };
        const nextBrief = { ...draft.brief, filters: nextFilters };
        await run(lastPrompt, { previous_brief: nextBrief });
      } else if (s.flag === 'evergreen') {
        const nextFilters = { ...(draft.brief.filters || {}), evergreen: false, evergreen_only: false };
        const nextBrief = { ...draft.brief, filters: nextFilters };
        await run(lastPrompt, { previous_brief: nextBrief });
      } else if (s.flag === 'source' || s.flag === 'document_ids' || s.flag === 'deck_filter') {
        setSelectedSourceIds([]);
        const nextFilters = { ...(draft.brief.filters || {}) };
        delete nextFilters.document_ids;
        delete nextFilters.deck_filter;
        delete nextFilters.source_labels;
        const nextBrief = { ...draft.brief, filters: nextFilters };
        const nextOpts = { ...quizOptions([]), document_ids: null, deck_filter: null, source_labels: null };
        await run(lastPrompt, { previous_brief: nextBrief, optionsOverride: nextOpts });
      }
    }
  }

  return (
    <div className="min-h-[calc(100vh-4rem)] px-5 pb-24">
      <div className={`mx-auto max-w-2xl transition-all ${draft ? 'pt-8' : 'pt-[16vh]'}`}>
        {draft && (
          <div className="flex items-center justify-center pb-2">
            <div className="shrink-0 transition-transform duration-300">
              {showCelebration ? (
                <QTAnim anim="celebrate" fallbackPose="professor" height={64} alt="QT celebrating your new quiz" />
              ) : (
                <QT
                  pose="round"
                  height={48}
                  motion="breathe"
                  interactive={true}
                  speechBubble="Quiz ready! Tweak it or take it for a spin."
                  alt="QT, pleased with your quiz"
                />
              )}
            </div>
          </div>
        )}

        <div className={`relative ${draft ? 'mt-6' : 'mt-20 sm:mt-24'} rounded-3xl border border-slate-200 bg-white shadow-sm focus-within:border-amber-400 focus-within:ring-4 focus-within:ring-amber-400/20 focus-within:shadow-md transition-all`}>
          {/* While idle or typing: Prominent animator-choreographed Cat playing with green yarn ball */}
          {!draft && !loading && (
            <div className="absolute -top-[68px] right-6 sm:right-8 z-10 select-none">
              <YarnPlayCat
                height={76}
                interactive={true}
                speechBubble={[
                  'Batting around quiz ideas!',
                  'Swat! High bounce!',
                  'Feed me a quiz prompt!',
                  'Purr-fect question incoming...',
                  'Try: "Grade 6 Space & Solar System quiz"',
                  'Ask me anything!',
                ]}
                bubblePosition="top"
                alt="QT playing and batting the green yarn ball"
              />
            </div>
          )}
          <textarea
            ref={area}
            value={prompt}
            rows={2}
            onFocus={() => setIsFocused(true)}
            onBlur={() => setIsFocused(false)}
            onChange={(e) => setPrompt(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); run(); } }}
            placeholder="Describe your quiz..."
            aria-label="Describe your quiz"
            className="w-full resize-none bg-transparent px-5 pt-4 text-[16px] leading-relaxed text-slate-900 placeholder:text-slate-400 focus:outline-none focus-none"
          />
          <div className="flex flex-wrap items-center gap-2 px-3 pb-3 pt-1">
            {sourceCatalog && sourceCatalog.decks.length > 0 && (
              <SourceMultiPicker
                catalog={sourceCatalog}
                selectedIds={selectedSourceIds}
                onChange={setSelectedSourceIds}
                variant="pill"
                placeholder={`All sources (${sourceCatalog.decks.length})`}
              />
            )}
            {engineStatus && (() => {
              const isLocal = Boolean(engineStatus.gemini_breaker_open) || engineStatus.gemini_configured === false;
              return (
                <span
                  title={isLocal ? 'Gemini AI is currently unavailable — using local search & deterministic ranking' : 'Gemini AI is online for prompt understanding and curation'}
                  className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11.5px] font-semibold ${
                    isLocal
                      ? 'border-amber-200 bg-amber-50 text-amber-900'
                      : 'border-emerald-200 bg-emerald-50 text-emerald-800'
                  }`}
                >
                  <span className={`h-1.5 w-1.5 rounded-full ${isLocal ? 'bg-amber-500' : 'bg-emerald-500'}`} />
                  {isLocal ? 'Local Search (Gemini down)' : 'Gemini AI'}
                </span>
              );
            })()}
            <button
              type="button"
              onClick={() => {
                setHistoryOpen((v) => !v);
                if (!historyOpen) refreshSavedHistory();
              }}
              aria-expanded={historyOpen}
              className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11.5px] font-semibold transition ${
                historyOpen
                  ? 'border-slate-900 bg-slate-900 text-white'
                  : 'border-slate-200 bg-slate-50 text-slate-700 hover:border-slate-300 hover:bg-slate-100'
              }`}
              title="View your personal prompt history"
            >
              <History size={12} />
              History
              {savedHistory.length > 0 && (
                <span className={`rounded-full px-1.5 py-0 text-[10px] font-bold ${historyOpen ? 'bg-white/20 text-white' : 'bg-slate-200/80 text-slate-700'}`}>
                  {savedHistory.length}
                </span>
              )}
            </button>
            <div className="ml-auto flex items-center gap-1.5">
              <VoiceInputButton
                mode="prompt"
                disabled={loading}
                vocabulary={pageVocabulary}
                buttonSize="md"
                onStart={() => {
                  mainPromptBaseRef.current = prompt.trim();
                }}
                onInterim={(interim) => {
                  const base = mainPromptBaseRef.current;
                  setPrompt(base ? `${base} ${interim}` : interim);
                }}
                onText={(text) => {
                  setPrompt((prev) => {
                    const base = mainPromptBaseRef.current || prev.trim();
                    mainPromptBaseRef.current = '';
                    return base ? `${base} ${text}` : text;
                  });
                }}
              />
              <button onClick={() => run()} disabled={loading || prompt.trim().length < 2} aria-label="Build quiz"
                className="flex h-10 w-9 items-center justify-center rounded-full bg-slate-900 text-white transition disabled:opacity-30 hover:bg-slate-700">
                <ArrowUp size={18} />
              </button>
            </div>
          </div>
        </div>

        {historyOpen && (
          <div className="mt-3 rounded-2xl border border-slate-200 bg-white shadow-sm overflow-hidden">
            <div className="flex items-center justify-between border-b border-slate-100 px-4 py-2.5 bg-slate-50/70">
              <div className="flex items-center gap-2">
                <History size={14} className="text-slate-600" />
                <span className="text-xs font-semibold text-slate-800">Your Prompt History</span>
                <span className="rounded-full bg-slate-200/70 px-2 py-0.5 text-[10px] font-medium text-slate-600">
                  Private to your account
                </span>
              </div>
              <div className="flex items-center gap-2">
                {savedHistory.length > 0 && (
                  <button
                    type="button"
                    onClick={clearSavedHistory}
                    className="text-[11px] font-semibold text-rose-600 hover:text-rose-700"
                  >
                    Clear all
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => setHistoryOpen(false)}
                  aria-label="Close prompt history"
                  className="rounded-md p-1 text-slate-400 hover:bg-slate-200/60 hover:text-slate-600"
                >
                  <X size={14} />
                </button>
              </div>
            </div>
            {savedHistory.length === 0 ? (
              <div className="px-4 py-6 text-center text-xs text-slate-500">
                No prompts yet. Prompts you run here are saved privately to your account.
              </div>
            ) : (
              <ul className="max-h-72 divide-y divide-slate-100 overflow-y-auto">
                {savedHistory.map((item) => (
                  <li
                    key={item.id}
                    className="group flex items-center gap-3 px-4 py-2.5 hover:bg-slate-50/80 transition"
                  >
                    <button
                      type="button"
                      onClick={() => {
                        setPrompt(item.prompt);
                        setHistoryOpen(false);
                        area.current?.focus();
                      }}
                      className="min-w-0 flex-1 text-left"
                    >
                      <p className="truncate text-sm font-medium text-slate-800 group-hover:text-slate-950">
                        {item.prompt}
                      </p>
                      <div className="mt-1 flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
                        <span className="inline-flex items-center gap-1">
                          <span
                            className={`h-1.5 w-1.5 rounded-full ${
                              item.engine_used === 'local' ? 'bg-amber-500' : 'bg-emerald-500'
                            }`}
                          />
                          {item.engine_used === 'local' ? 'Local' : 'Gemini'}
                        </span>
                        <span>•</span>
                        <span>{item.question_count} Qs</span>
                        {item.is_refinement && (
                          <>
                            <span>•</span>
                            <span className="rounded bg-indigo-50 px-1.5 py-0.5 text-[10px] font-medium text-indigo-700">
                              Refinement
                            </span>
                          </>
                        )}
                        {item.created_at && (
                          <>
                            <span>•</span>
                            <span>{formatRelativeTime(item.created_at)}</span>
                          </>
                        )}
                      </div>
                    </button>
                    <div className="flex items-center gap-1">
                      <button
                        type="button"
                        onClick={() => {
                          setPrompt(item.prompt);
                          setHistoryOpen(false);
                          run(item.prompt);
                        }}
                        title="Run this prompt now"
                        aria-label="Run prompt"
                        className="rounded-lg p-1.5 text-slate-400 opacity-0 group-hover:opacity-100 hover:bg-slate-200/70 hover:text-slate-800 transition"
                      >
                        <Play size={13} />
                      </button>
                      <button
                        type="button"
                        onClick={() => deleteHistoryItem(item.id)}
                        title="Remove from history"
                        aria-label="Delete prompt history item"
                        className="rounded-lg p-1.5 text-slate-400 hover:bg-rose-50 hover:text-rose-600 transition"
                      >
                        <X size={13} />
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}

        {!draft && !loading && (
          <ul className="mt-6 space-y-1.5 text-center">
            {starters.map((s) => (
              <li key={s}>
                <button
                  type="button"
                  onClick={() => { setPrompt(s); run(s); }}
                  className="text-[14px] text-slate-500 underline-offset-4 hover:text-slate-900 hover:underline cursor-pointer"
                >
                  {s}
                </button>
              </li>
            ))}
          </ul>
        )}

        {loading && (
          <div className="mt-8 flex flex-col items-center justify-center text-center" role="status" aria-live="polite">
            <div className="relative mb-2">
              <QTAnim anim="magnify" fallbackPose="chase-blue" height={72} alt="QT hunting through your sources for questions" />
            </div>
            {/* Stage paw-prints 1..6 */}
            <div className="flex items-center gap-2.5 mb-2.5">
              {STAGES.map((sName, i) => (
                <span
                  key={sName}
                  title={`${i + 1}. ${sName}`}
                  className={`inline-flex items-center justify-center transition-all duration-300 ${
                    stage >= i ? 'text-amber-500 scale-110 opacity-100' : 'text-slate-300 opacity-40 scale-95'
                  }`}
                >
                  <PawIcon className="w-4 h-4" />
                </span>
              ))}
            </div>
            <span className="text-[14px] font-medium text-slate-700 animate-pulse">{STAGES[stage]}…</span>
          </div>
        )}
        {error && (
          <div className="mt-6 flex flex-col items-center justify-center text-center">
            <QT
              pose="dizzy"
              height={52}
              className="mb-2 opacity-85"
              interactive={true}
              speechBubble="Oops! Something got tangled up..."
              alt="Dizzy cat"
            />
            <p className="text-[14px] text-red-600 font-medium" role="alert">{error}</p>
          </div>
        )}

        {/* Brief chips + Framing sentence / Short note */}
        {draft && (
          <div className="mt-6 rounded-2xl border border-slate-200 bg-slate-50 p-4">
            {(draft.fulfillment?.short ? draft.fulfillment.note : draft.brief.framing) && (
              <p className="text-center text-[14px] font-medium text-slate-700">
                {draft.fulfillment?.short
                  ? draft.fulfillment.note
                  : `“${draft.brief.framing}”`}
              </p>
            )}
            
            <div className="mt-3 flex flex-wrap items-center justify-center gap-2 text-[12px]">
              {!isEditingChips ? (
                <>
                  <span className="rounded-full bg-white px-3 py-1 font-medium text-slate-700 border border-slate-200">
                    {draft.brief.count} questions
                  </span>
                  <span className="rounded-full bg-white px-3 py-1 font-medium text-slate-700 border border-slate-200">
                    Difficulty: {draft.brief.hard_bias || 'Balanced'}
                  </span>
                  <span className="rounded-full bg-white px-3 py-1 font-medium text-slate-700 border border-slate-200">
                    Audience: {((draft.brief.filters?.audience as string) || 'General')}
                  </span>
                  {draft.brief.locality && (
                    <span className="rounded-full bg-white px-3 py-1 font-medium text-slate-700 border border-slate-200">
                      Location: {draft.brief.locality}
                    </span>
                  )}
                  {draft.brief.format_filter && (
                    <span className="rounded-full bg-white px-3 py-1 font-medium text-slate-700 border border-slate-200">
                      Format: {draft.brief.format_filter}
                    </span>
                  )}
                  {((Array.isArray(draft.brief.filters?.source_labels) && (draft.brief.filters.source_labels as unknown[]).length > 0) ||
                    (Array.isArray(draft.brief.filters?.deck_filter) && (draft.brief.filters.deck_filter as unknown[]).length > 0)) && (
                    <span className="rounded-full bg-indigo-50 px-3 py-1 font-medium text-indigo-800 border border-indigo-200">
                      Source:{' '}
                      {Array.isArray(draft.brief.filters?.source_labels) && (draft.brief.filters.source_labels as unknown[]).length > 0
                        ? (draft.brief.filters.source_labels as unknown[]).map(String).join(', ')
                        : (draft.brief.filters.deck_filter as unknown[]).map(String).join(', ')}
                    </span>
                  )}
                  <button
                    onClick={() => setIsEditingChips(true)}
                    className="ml-1 text-[12px] text-slate-500 hover:text-slate-900 underline underline-offset-2"
                  >
                    Edit
                  </button>
                </>
              ) : (
                <div className="flex flex-wrap items-center justify-center gap-2">
                  <label className="flex items-center gap-1 text-slate-600">
                    Count:
                    <input
                      type="number"
                      min={1}
                      max={50}
                      value={editCount}
                      onChange={(e) => setEditCount(Math.max(1, Math.min(50, Number(e.target.value) || 10)))}
                      className="w-14 rounded border border-slate-300 bg-white px-2 py-0.5 text-[12px] text-slate-900"
                    />
                  </label>
                  <label className="flex items-center gap-1 text-slate-600">
                    Difficulty:
                    <select
                      value={editDifficulty}
                      onChange={(e) => setEditDifficulty(e.target.value)}
                      className="rounded border border-slate-300 bg-white px-2 py-0.5 text-[12px] text-slate-900"
                    >
                      <option value="balanced">Balanced</option>
                      <option value="easy">Easy</option>
                      <option value="medium">Medium</option>
                      <option value="hard">Hard</option>
                    </select>
                  </label>
                  <label className="flex items-center gap-1 text-slate-600">
                    Audience:
                    <select
                      value={editAudience}
                      onChange={(e) => setEditAudience(e.target.value)}
                      className="rounded border border-slate-300 bg-white px-2 py-0.5 text-[12px] text-slate-900"
                    >
                      <option value="general">General</option>
                      <option value="school">School</option>
                      <option value="college">College</option>
                      <option value="corporate">Corporate</option>
                    </select>
                  </label>
                  <label className="flex items-center gap-1 text-slate-600">
                    Location:
                    <input
                      type="text"
                      placeholder="e.g. Bengaluru"
                      value={editLocality}
                      onChange={(e) => setEditLocality(e.target.value)}
                      className="w-24 rounded border border-slate-300 bg-white px-2 py-0.5 text-[12px] text-slate-900"
                    />
                  </label>
                  <label className="flex items-center gap-1 text-slate-600">
                    Format:
                    <select
                      value={editFormat}
                      onChange={(e) => setEditFormat(e.target.value)}
                      className="rounded border border-slate-300 bg-white px-2 py-0.5 text-[12px] text-slate-900"
                    >
                      <option value="">Any</option>
                      {FORMAT_FILTER_OPTIONS.map((o) => (
                        <option key={o.value} value={o.value}>{o.label}</option>
                      ))}
                    </select>
                  </label>
                  {sourceCatalog && sourceCatalog.decks.length > 0 && (
                    <div className="flex items-center gap-1 text-slate-600">
                      <span>Source:</span>
                      <SourceMultiPicker
                        catalog={sourceCatalog}
                        selectedIds={editSourceIds}
                        onChange={setEditSourceIds}
                        variant="filter"
                        placeholder="All Sources"
                      />
                    </div>
                  )}
                  <button
                    onClick={handleRedoChips}
                    disabled={loading}
                    className="rounded-full bg-slate-900 px-3 py-1 text-[12px] font-medium text-white transition hover:bg-slate-700 disabled:opacity-40"
                  >
                    Redo
                  </button>
                  <button
                    onClick={() => setIsEditingChips(false)}
                    className="text-[12px] text-slate-500 hover:text-slate-900"
                  >
                    Cancel
                  </button>
                </div>
              )}
            </div>
          </div>
        )}
      </div>

      {draft && (
        <section className="mx-auto mt-10 max-w-2xl">
          {/* Fulfillment Banner */}
          {draft.fulfillment?.short && (
            <div className="mb-6 rounded-2xl border border-slate-200 bg-slate-50 p-4">
              <p className="text-[14px] text-slate-700">{draft.fulfillment.note}</p>
              {draft.fulfillment.suggestions && draft.fulfillment.suggestions.length > 0 && (
                <div className="mt-3 flex flex-wrap gap-2">
                  {draft.fulfillment.suggestions
                    .filter((s) => s.flag !== 'school_safe')
                    .map((s, idx) => {
                      let label = '';
                      if (s.action === 'add_adjacent') {
                        label = `Add adjacent questions (+${s.count})`;
                      } else if (s.flag === 'format') {
                        label = `Allow any format (+${s.count})`;
                      } else if (s.flag === 'no_images') {
                        label = `Allow images (+${s.count})`;
                      } else if (s.flag === 'evergreen') {
                        label = `Allow time-sensitive (+${s.count})`;
                      } else if (s.flag === 'source' || s.flag === 'document_ids' || s.flag === 'deck_filter') {
                        label = `Allow all sources (+${s.count})`;
                      } else {
                        label = `Relax ${s.flag} (+${s.count})`;
                      }
                      return (
                        <button
                          key={idx}
                          type="button"
                          onClick={() => handleSuggestion(s)}
                          disabled={loading}
                          className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-[13px] font-medium text-slate-700 transition hover:bg-slate-100 hover:text-slate-900 disabled:opacity-40"
                        >
                          {label}
                        </button>
                      );
                    })}
                </div>
              )}
            </div>
          )}

          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-[15px] text-slate-600">{draft.message}</p>
            {(() => {
              const isFallback = draft.curator_status === 'fallback' || draft.brief?.source === 'regex';
              const isCurated = draft.curator_status === 'curated' || (draft.brief?.source === 'gemini' && !isFallback);
              return (
                <span
                  className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-semibold shrink-0 ${
                    isFallback
                      ? 'border-amber-200 bg-amber-50 text-amber-900'
                      : isCurated
                      ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
                      : 'border-slate-200 bg-slate-100 text-slate-700'
                  }`}
                >
                  <span
                    className={`h-1.5 w-1.5 rounded-full ${
                      isFallback ? 'bg-amber-500' : isCurated ? 'bg-emerald-500' : 'bg-slate-500'
                    }`}
                  />
                  {isFallback
                    ? 'Local Search (Gemini unavailable)'
                    : isCurated
                    ? 'Curated by Gemini AI'
                    : 'Local Search'}
                </span>
              );
            })()}
          </div>

          {draft.curator_status === 'fallback' && qs.length > 0 && (
            <div className="mt-2.5 flex items-center gap-2 rounded-lg border border-amber-200 bg-amber-50/80 px-3 py-2 text-[12.5px] text-amber-900">
              <span>AI curation timed out — showing keyword matches. Try regenerating for full AI curation.</span>
            </div>
          )}

          {draft.narrative_arc && (
            <div className="mt-3 flex items-start gap-2.5 rounded-xl border border-purple-200 bg-purple-50/70 p-3 text-[13px] text-purple-950 shadow-xs">
              <Sparkles size={16} className="mt-0.5 shrink-0 text-purple-600" />
              <div>
                <span className="font-semibold text-purple-900">Curated Round Arc:</span>{' '}
                <span className="text-purple-800">{draft.narrative_arc}</span>
              </div>
            </div>
          )}

          {/* Selection header */}
          <div className="mt-4 flex items-center justify-between border-b border-slate-200 pb-2 text-[13px] text-slate-600">
            <span>{checked.size} of {qs.length} selected</span>
            <div className="flex gap-3">
              <button
                type="button"
                onClick={() => setChecked(new Set(qs.map((q) => q.id)))}
                className="text-slate-600 hover:text-slate-900 underline-offset-2 hover:underline cursor-pointer"
              >
                Select all
              </button>
              <button
                type="button"
                onClick={() => setChecked(new Set())}
                className="text-slate-600 hover:text-slate-900 underline-offset-2 hover:underline cursor-pointer"
              >
                Clear
              </button>
            </div>
          </div>



          <ol className="mt-2 divide-y divide-slate-100 rounded-2xl border border-slate-200 bg-white overflow-hidden shadow-xs">
            {qs.map((q, i) => (
              <li
                key={q.id}
                className={`group px-5 py-4 transition-all duration-150 ${
                  checked.has(q.id) ? 'bg-white' : 'bg-slate-50/70 opacity-45'
                }`}
              >
                <div className="flex gap-3.5 items-start">
                  <label className="flex shrink-0 cursor-pointer items-center gap-2 pt-0.5 select-none" title={checked.has(q.id) ? "Click to exclude" : "Click to include"}>
                    <input
                      type="checkbox"
                      checked={checked.has(q.id)}
                      onChange={() => toggle(checked, q.id, setChecked)}
                      aria-label={`Include question ${i + 1}`}
                      className="h-4 w-4 rounded border-slate-300 text-slate-900 focus:ring-slate-500 accent-slate-900 cursor-pointer"
                    />
                    <span className="w-5 text-right text-[13px] font-medium tabular-nums text-slate-400 group-hover:text-slate-600 transition">
                      {i + 1}
                    </span>
                  </label>
                  <div className="min-w-0 flex-1">
                    {/* Provenance & metadata pills top row */}
                    {(Boolean(q.occurrence_count && q.occurrence_count > 1) || Boolean(q.is_varsity) || Boolean(q.round_stage) || Boolean(q.star_marked) || Boolean(q.play_mode && q.play_mode !== 'DIRECTED') || Boolean(q.source_year)) && (
                      <div className="mb-2.5 flex flex-wrap items-center gap-1.5">
                        {q.occurrence_count && q.occurrence_count > 1 ? (
                          <span className="inline-flex items-center gap-1 rounded-full bg-purple-100 border border-purple-200 px-2.5 py-0.5 text-[11px] font-bold text-purple-800 shadow-2xs">
                            <RefreshCw size={11} className="text-purple-600" /> Asked {q.occurrence_count} times
                          </span>
                        ) : null}
                        {q.is_varsity ? (
                          <span className="inline-flex items-center rounded-full bg-indigo-50 border border-indigo-200 px-2.5 py-0.5 text-[11px] font-bold text-indigo-700">
                            ZVQ
                          </span>
                        ) : null}
                        {q.round_stage ? (
                          <span className="inline-flex items-center rounded-full bg-slate-100 border border-slate-200 px-2.5 py-0.5 text-[11px] font-semibold text-slate-700 capitalize">
                            {q.round_stage}
                          </span>
                        ) : null}
                        {q.star_marked ? (
                          <span className="inline-flex items-center gap-1 rounded-full bg-amber-50 border border-amber-200 px-2.5 py-0.5 text-[11px] font-bold text-amber-800">
                            <Star size={10} className="fill-amber-400 text-amber-500" /> Starred
                          </span>
                        ) : null}
                        {q.play_mode && q.play_mode !== 'DIRECTED' ? (
                          <span className="inline-flex items-center rounded-full bg-rose-50 border border-rose-200 px-2.5 py-0.5 text-[11px] font-semibold text-rose-700">
                            {q.play_mode}
                          </span>
                        ) : null}
                        {q.source_year ? (
                          <span className="inline-flex items-center rounded-full bg-slate-100 border border-slate-200 px-2.5 py-0.5 text-[11px] font-medium text-slate-600">
                            {q.source_year}
                          </span>
                        ) : null}
                      </div>
                    )}

                    {/* Format-aware questions (List It, Image Reveal, Connect, 3 Clue, Arrange, MCQ) show their own view */}
                    {hasStructuredView(q.format_payload) ? (
                      <div className="space-y-1.5">
                        <div className="flex flex-wrap items-center gap-1.5 text-[11px] font-semibold">
                          <span className={`rounded-full border px-2 py-0.5 ${formatStyle(q.question_format).chip}`}>{formatStyle(q.question_format).label}</span>
                          {q.slot && q.slot !== 'LIVE' && <span className="rounded-full border border-amber-300 bg-amber-50 px-2 py-0.5 text-amber-800">{q.slot === 'RESERVE' ? 'Reserve' : 'Example'}</span>}
                        </div>
                        <StructuredFormatBody
                          q={{ id: q.id, format_payload: q.format_payload, question_videos: [] }}
                          getImageSrc={(u) => resolveMediaUrl(u)}
                          handleImgError={() => {}}
                          setPreviewImage={(u) => window.open(resolveMediaUrl(u), '_blank', 'noopener')}
                          readOnly
                        />
                      </div>
                    ) : q.question_format === 'CONNECT_4' && q.format_payload ? (
                      <div className="space-y-3">
                        <div className="flex items-center gap-2">
                          <span className="inline-flex items-center gap-1 rounded-md bg-blue-100 text-blue-800 text-[11px] font-bold px-2 py-0.5 uppercase tracking-wide">
                            Connect 4 • Common Link
                          </span>
                          {q.format_payload.sub_hint && (
                            <span className="text-[12px] text-slate-500 font-medium italic">
                              Hint: {q.format_payload.sub_hint}
                            </span>
                          )}
                        </div>
                        <p className="text-[15px] font-semibold text-slate-900 leading-snug">
                          {q.format_payload.prompt || "What common thread or concept connects all four clues and images?"}
                        </p>
                        {/* 4 Clue Tiles */}
                        {q.format_payload.elements && Array.isArray(q.format_payload.elements) && q.format_payload.elements.length > 0 && (
                          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 pt-1">
                            {q.format_payload.elements.map((elem: any, elIdx: number) => {
                              const imgUrl = elem.image || elem.image_url;
                              return (
                                <div
                                  key={elIdx}
                                  className="relative rounded-xl overflow-hidden border border-blue-200 bg-blue-50/40 p-2 flex flex-col items-center text-center group hover:border-blue-400 transition"
                                >
                                  <span className="self-start rounded bg-blue-600 text-white text-[10px] font-bold px-1.5 py-0.5 uppercase mb-1.5">
                                    {elem.label || `Clue ${elIdx + 1}`}
                                  </span>
                                  {imgUrl ? (
                                    <img
                                      src={resolveMediaUrl(imgUrl)}
                                      alt={elem.label || `Clue ${elIdx + 1}`}
                                      className="w-full h-24 object-contain rounded-lg bg-white border border-blue-100 mb-1.5"
                                      loading="lazy"
                                    />
                                  ) : (
                                    <div className="w-full h-24 flex items-center justify-center rounded-lg bg-white border border-blue-100 text-slate-400 text-[12px] mb-1.5">
                                      Text Clue
                                    </div>
                                  )}
                                  {elem.text && elem.text !== elem.label && (
                                    <p className="text-[11.5px] text-slate-700 font-medium line-clamp-2">{elem.text}</p>
                                  )}
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    ) : q.question_format === 'STEPPED_CLUE' && q.format_payload ? (
                      /* Specialized 3 Clue Rendering */
                      <div className="space-y-2.5">
                        <div className="flex items-center gap-2">
                          <span className="inline-flex items-center gap-1 rounded-md bg-amber-100 text-amber-900 text-[11px] font-bold px-2 py-0.5 uppercase tracking-wide">
                            Portfolio Builder • 3 Clues
                          </span>
                          <span className="text-[11px] text-slate-400">All on buzzer · 1 attempt per clue</span>
                        </div>
                        {/* 3 Progressive Tiers */}
                        <div className="space-y-2 pt-0.5">
                          {((q.format_payload.clues && Array.isArray(q.format_payload.clues)) ? q.format_payload.clues : []).map((clue: any, cIdx: number) => {
                            const borderStyle = cIdx === 0
                              ? 'border-amber-300 bg-amber-50/60'
                              : cIdx === 1
                              ? 'border-orange-200 bg-orange-50/40'
                              : 'border-emerald-200 bg-emerald-50/40';
                            const badgeStyle = cIdx === 0
                              ? 'bg-amber-600 text-white'
                              : cIdx === 1
                              ? 'bg-orange-600 text-white'
                              : 'bg-emerald-600 text-white';
                            const imgUrl = clue.image || clue.image_url;
                            return (
                              <div key={cIdx} className={`flex items-start gap-3 rounded-xl border p-2.5 ${borderStyle}`}>
                                <span className={`shrink-0 rounded-lg px-2 py-1 text-[11px] font-bold font-mono tracking-tight ${badgeStyle}`}>
                                  {clue.points || (cIdx === 0 ? '+20 / -15' : cIdx === 1 ? '+15 / -10' : '+10 / -5')}
                                </span>
                                <div className="min-w-0 flex-1">
                                  <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-400 block mb-0.5">
                                    {clue.difficulty_label || (cIdx === 0 ? 'Hard Clue' : cIdx === 1 ? 'Medium Clue' : 'Giveaway Clue')}
                                  </span>
                                  <p className="text-[13.5px] text-slate-800 leading-snug">{clue.text}</p>
                                </div>
                                {imgUrl && (
                                  <img
                                    src={resolveMediaUrl(imgUrl)}
                                    alt={`Step ${cIdx + 1} Visual`}
                                    className="h-14 w-20 shrink-0 rounded-lg object-contain bg-white border border-slate-200"
                                    loading="lazy"
                                  />
                                )}
                              </div>
                            );
                          })}
                        </div>
                      </div>
                    ) : (
                      /* Standard Question Rendering */
                      <>
                        <p className="whitespace-pre-line text-[15px] leading-relaxed text-slate-900">{q.question_text}</p>
                        
                        {/* Visual Clue Preview */}
                        {((q.question_images && q.question_images.length > 0) || (q.image_refs && q.image_refs.length > 0)) && (
                          <div className="mt-2.5 flex items-center gap-2.5">
                            <img
                              src={resolveMediaUrl((q.question_images && q.question_images[0]) || (q.image_refs && q.image_refs[0]))}
                              alt="Question Clue"
                              className="h-16 w-24 rounded-lg object-contain bg-slate-50 border border-slate-200 shadow-xs"
                              loading="lazy"
                            />
                            <span className="text-[11px] font-medium text-slate-500 bg-slate-100 px-2 py-0.5 rounded-md">
                              Text + Image
                            </span>
                          </div>
                        )}
                      </>
                    )}

                    {/* Answer shown with Format-Specific Reveal Badge */}
                    {q.answer && (
                      <div className="mt-3 flex items-center gap-2">
                        <span className={`text-[11px] font-bold uppercase tracking-wide px-2 py-0.5 rounded-md ${
                          q.question_format === 'CONNECT_4'
                            ? 'bg-blue-100 text-blue-800'
                            : q.question_format === 'STEPPED_CLUE'
                            ? 'bg-amber-100 text-amber-900'
                            : 'bg-emerald-100 text-emerald-800'
                        }`}>
                          {q.question_format === 'CONNECT_4' ? 'Common Link' : 'Answer'}
                        </span>
                        <p className="text-[14.5px] font-semibold text-slate-900">{q.answer}</p>
                        {q.answer_images && q.answer_images.length > 0 && (
                          <div className="ml-2 flex items-center gap-2">
                            <img
                              src={resolveMediaUrl(q.answer_images[0])}
                              alt="Answer Diagram"
                              className="h-14 w-20 rounded-lg object-contain bg-emerald-50/50 border border-emerald-200 shadow-xs"
                              loading="lazy"
                            />
                          </div>
                        )}
                      </div>
                    )}
                    <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                      {q.occurrence_count && q.occurrence_count > 1 ? (
                        <span className="inline-flex items-center gap-1 rounded-full bg-purple-50 border border-purple-200 px-2 py-0.5 text-[11px] font-semibold text-purple-700">
                          <RefreshCw size={10} className="text-purple-500" /> Asked {q.occurrence_count} times
                        </span>
                      ) : null}
                      {q.is_varsity ? (
                        <span className="inline-flex items-center rounded-full bg-indigo-50 border border-indigo-200 px-2 py-0.5 text-[11px] font-semibold text-indigo-700">
                          ZVQ
                        </span>
                      ) : null}
                      {q.round_stage ? (
                        <span className="inline-flex items-center rounded-full bg-slate-100 border border-slate-200 px-2 py-0.5 text-[11px] font-semibold text-slate-700 capitalize">
                          {q.round_stage}
                        </span>
                      ) : null}
                      {q.star_marked ? (
                        <span className="inline-flex items-center gap-0.5 rounded-full bg-amber-50 border border-amber-200 px-2 py-0.5 text-[11px] font-semibold text-amber-800">
                          <Star size={10} className="fill-amber-400 text-amber-500" /> Starred
                        </span>
                      ) : null}
                      {q.play_mode && q.play_mode !== 'DIRECTED' ? (
                        <span className="inline-flex items-center rounded-full bg-rose-50 border border-rose-200 px-2 py-0.5 text-[11px] font-semibold text-rose-700">
                          {q.play_mode}
                        </span>
                      ) : null}
                      {q.source_year ? (
                        <span className="inline-flex items-center rounded-full bg-slate-100 border border-slate-200 px-2 py-0.5 text-[11px] font-medium text-slate-600">
                          {q.source_year}
                        </span>
                      ) : null}
                      <p className="text-[12px] text-slate-400 ml-1">
                        {[q.subtopic_l2 || q.topic_l1, q.document_title, q.difficulty !== 'Unrated' ? q.difficulty : null, q.image_dependent ? 'has image' : null].filter(Boolean).join(' · ')}
                      </p>
                    </div>

                    {/* Inline Topic Change Panel for this Card */}
                    {cardTopicEdit === q.id && (
                      <div className="mt-3.5 rounded-xl border border-indigo-100 bg-indigo-50/60 p-3">
                        <div className="flex items-center justify-between mb-2">
                          <span className="text-[12px] font-semibold text-indigo-900 flex items-center gap-1.5">
                            <Sparkles size={13} className="text-indigo-600" />
                            Change Question {i + 1} to a different topic:
                          </span>
                          <button
                            type="button"
                            onClick={() => setCardTopicEdit(null)}
                            className="text-[11px] text-slate-400 hover:text-slate-600 cursor-pointer"
                          >
                            Cancel
                          </button>
                        </div>
                        <div className="flex flex-wrap gap-1.5 mb-2.5">
                          {['Technology', 'Cricket', 'Indian Startups', 'Food & Culture', 'Finance & Banking', 'World Geography'].map((t) => (
                            <button
                              key={t}
                              type="button"
                              disabled={loading}
                              onClick={() => swapSingleWithTopic(q.id, i + 1, t)}
                              className="rounded-md border border-indigo-200 bg-white px-2 py-0.5 text-[11px] font-medium text-indigo-800 hover:bg-indigo-100 transition cursor-pointer disabled:opacity-40"
                            >
                              {t}
                            </button>
                          ))}
                        </div>
                        <div className="flex gap-2">
                          <input
                            type="text"
                            placeholder="Or type any topic (e.g. Space, Automobile, Movies)..."
                            value={cardTopicInput}
                            onChange={(e) => setCardTopicInput(e.target.value)}
                            onKeyDown={(e) => { if (e.key === 'Enter') swapSingleWithTopic(q.id, i + 1, cardTopicInput); }}
                            className="flex-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-[13px] text-slate-900 placeholder:text-slate-400 focus:outline-none"
                          />
                          <button
                            type="button"
                            disabled={!cardTopicInput.trim() || loading}
                            onClick={() => swapSingleWithTopic(q.id, i + 1, cardTopicInput)}
                            className="rounded-lg bg-slate-900 px-3 py-1.5 text-[12px] font-medium text-white hover:bg-slate-800 transition disabled:opacity-40 cursor-pointer"
                          >
                            Change
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                  <div className="flex shrink-0 items-start gap-1 text-slate-400 opacity-60 transition group-hover:opacity-100 focus-within:opacity-100">
                    <button
                      type="button"
                      aria-label={lockedIds.has(q.id) ? "Unlock question" : "Lock question"}
                      onClick={() => toggle(lockedIds, q.id, setLockedIds)}
                      className={`p-1.5 transition rounded ${lockedIds.has(q.id) ? 'bg-amber-100 text-amber-800' : 'hover:text-amber-700 disabled:opacity-30'}`}
                      title={lockedIds.has(q.id) ? "Question pinned (will stay on Refine)" : "Pin question (keep during Refine)"}
                    >
                      <Pin size={16} className={lockedIds.has(q.id) ? "fill-amber-600 text-amber-700" : ""} />
                    </button>
                    <button
                      aria-label="Change topic for this question"
                      onClick={() => {
                        setCardTopicEdit(cardTopicEdit === q.id ? null : q.id);
                        setCardTopicInput('');
                      }}
                      className={`p-1.5 transition rounded ${cardTopicEdit === q.id ? 'bg-indigo-100 text-indigo-700' : 'hover:text-indigo-600 disabled:opacity-30'}`}
                      title="Change topic for this question"
                    >
                      <Sparkles size={16} />
                    </button>
                    <button aria-label="Swap for another" onClick={() => swap(q.id)} className="p-1.5 hover:text-slate-900 disabled:opacity-30" title="Swap with another random question"><RefreshCw size={16} /></button>
                    <button aria-label="Remove" onClick={() => removeQuestion(q.id)} className="p-1.5 hover:text-red-600 disabled:opacity-30" title="Remove question"><Trash2 size={16} /></button>
                  </div>
                </div>
              </li>
            ))}
          </ol>
          <button
            type="button"
            onClick={() => setBankOpen(true)}
            className="mt-3 flex w-full items-center justify-center gap-2 rounded-2xl border-2 border-dashed border-slate-300 bg-white py-3 text-[14px] font-medium text-slate-600 transition hover:border-amber-400 hover:bg-amber-50/50 hover:text-slate-900 cursor-pointer"
          >
            <Plus size={16} /> Add question from bank
          </button>
          <BankPickerDrawer
            open={bankOpen}
            onClose={() => setBankOpen(false)}
            existingIds={new Set(qs.map((q) => q.id))}
            onAdd={addFromBank}
          />
          {qs.length === 0 && <p className="mt-4 text-[14px] text-slate-500">Nothing left. Try a broader prompt.</p>}

          {/* Refine Box & Quick Suggestions */}
          <div className="mt-6">
            <div className="mb-2 flex items-center justify-between">
              <span className="text-[12px] font-medium text-slate-500">Quick Adjustments:</span>

            </div>
            <div className="flex flex-wrap gap-1.5 mb-2.5">
              {[
                { label: '🔥 Make it harder', prompt: 'Make it harder' },
                { label: '🌱 School friendly', prompt: 'Make it for middle school kids' },
                { label: '🖼️ Only with images', prompt: 'Only questions with images' },
                { label: '📝 Text only', prompt: 'Text only, no images' },
                { label: '➕ Add 5 questions', prompt: 'Give me 5 more questions' },
                { label: '🇮🇳 India focus', prompt: 'Focus on India' },
              ].map((pill, idx) => (
                <button
                  key={idx}
                  type="button"
                  disabled={loading}
                  onClick={() => {
                    setRefineText(pill.prompt);
                    handleRefine(pill.prompt);
                  }}
                  className="rounded-lg border border-slate-200 bg-slate-50 hover:bg-slate-100 hover:border-slate-300 px-2.5 py-1 text-[12px] text-slate-700 transition disabled:opacity-40 cursor-pointer"
                >
                  {pill.label}
                </button>
              ))}
            </div>
            <div className="flex gap-2">
              <div className="relative flex-1">
                <input
                  type="text"
                  value={refineText}
                  onChange={(e) => setRefineText(e.target.value)}
                  onKeyDown={(e) => { if (e.key === 'Enter') handleRefine(); }}
                  placeholder="Adjust this quiz…"
                  className="w-full rounded-xl border border-slate-200 bg-white pl-4 pr-10 py-2.5 text-[14px] text-slate-900 placeholder:text-slate-400 focus:outline-none"
                />
                <div className="absolute right-2.5 top-1/2 -translate-y-1/2 flex items-center">
                  <VoiceInputButton
                    mode="prompt"
                    disabled={loading}
                    vocabulary={pageVocabulary}
                    buttonSize="sm"
                    onStart={() => {
                      refineBaseRef.current = refineText.trim();
                    }}
                    onInterim={(interim) => {
                      const base = refineBaseRef.current;
                      setRefineText(base ? `${base} ${interim}` : interim);
                    }}
                    onText={(text) => {
                      setRefineText((prev) => {
                        const base = refineBaseRef.current || prev.trim();
                        refineBaseRef.current = '';
                        return base ? `${base} ${text}` : text;
                      });
                    }}
                  />
                </div>
              </div>
              <button
                onClick={() => handleRefine()}
                disabled={loading || !refineText.trim()}
                className="rounded-xl bg-slate-900 px-5 py-2.5 text-[14px] font-medium text-white transition hover:bg-slate-700 disabled:opacity-40 cursor-pointer"
              >
                Refine
              </button>
            </div>
          </div>

          <div className="mt-6 flex items-center gap-4">
            <button onClick={save} disabled={saving || checked.size === 0}
              className="inline-flex items-center gap-2 rounded-full bg-slate-900 px-5 py-2.5 text-[14px] font-medium text-white transition hover:bg-slate-700 disabled:opacity-40">
              <Check size={16} /> {saving ? 'Saving…' : `Save ${checked.size} questions`}
            </button>
            <button onClick={() => run(initialPrompt || lastPrompt)} className="text-[14px] text-slate-500 hover:text-slate-900">Start over</button>
          </div>
        </section>
      )}

    </div>
  );
}
