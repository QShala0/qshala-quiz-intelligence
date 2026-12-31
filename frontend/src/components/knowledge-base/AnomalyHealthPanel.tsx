'use client';

import { useState } from 'react';
import { Activity, Loader2 } from 'lucide-react';
import { api } from '../../lib/api';
import type { AnomalySummary } from '../../lib/types';

const SEVERITY_STYLE: Record<string, string> = {
  HIGH: 'bg-rose-100 text-rose-800',
  MEDIUM: 'bg-amber-100 text-amber-800',
  LOW: 'bg-slate-100 text-slate-600',
};

// Plain-words names for the rule codes in backend/app/services/ingestion/anomaly_rules.py.
const LABELS: Record<string, string> = {
  PAYLOAD_NO_EXTRACTION: 'Format data missing (shows as plain text)',
  LEGACY_CONNECT_4: 'Old Connect type (CONNECT_4)',
  TOPIC_IS_FORMAT_LABEL: 'Topic is a round or format name',
  THREE_CLUE_PLACEHOLDER: '3 Clue question has a placeholder clue',
  ANSWER_PLACEHOLDER: 'Answer is a slide number',
  IMAGE_FORMAT_NO_IMAGES: 'Picture format with no pictures',
  INSTRUCTION_SLIDE: 'Deck instruction slide stored as a question',
  ANSWER_LABEL_IN_QUESTION: '"Answer:" written inside the question',
  ANSWER_EMPTY: 'Answer is empty',
  ANSWER_TOO_SHORT: 'Answer is a single character',
  ANSWER_EQUALS_QUESTION: 'Answer repeats the question',
  TEXT_EMPTY: 'Question text is empty',
  TOPIC_GENERIC: 'Topic is only "General Knowledge"',
  NO_EMBEDDING: 'No search vector yet',
  NONCANONICAL_FORMAT: 'Old format name (QA)',
  TEXT_TOO_SHORT: 'Question text is very short',
  ANSWER_IN_QUESTION: 'Answer appears inside the question',
  PICTURE_OVERLAP: 'Same picture on question and answer',
  TOPIC_MISSING: 'No topic',
  MCQ_NO_OPTIONS: 'Multiple choice without options',
  OPTIONS_EMPTY_NON_MCQ: 'Empty options list',
  ANSWER_MCQ_PREFIX: 'Answer starts with an option letter',
  TEXT_SCORING_LINE: 'Points or round line inside the question',
};

// Button-triggered on purpose: the scan reads the whole bank, so it runs only when asked.
export default function AnomalyHealthPanel() {
  const [summary, setSummary] = useState<AnomalySummary | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = async () => {
    setLoading(true);
    setError(null);
    try {
      setSummary(await api.getAnomalySummary());
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load the bank health report.');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="mb-4 rounded-xl border border-slate-200/80 bg-white p-4 shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <p className="text-sm font-semibold text-slate-800">Bank health</p>
          <p className="text-xs text-slate-500">
            {summary
              ? `${summary.rows_with_high} of ${summary.total} questions have a serious problem; ${summary.rows_with_anomalies} have any.`
              : 'Scan the whole bank for broken answers, formats, media and topics.'}
          </p>
        </div>
        <button
          type="button"
          onClick={run}
          disabled={loading}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-60 cursor-pointer"
        >
          {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Activity className="h-3.5 w-3.5" />}
          {summary ? 'Re-scan' : 'Scan bank'}
        </button>
      </div>
      {error && <p className="mt-2 text-xs text-rose-700">{error}</p>}
      {summary && (
        <div className="mt-3 grid gap-x-6 gap-y-1 sm:grid-cols-2">
          {summary.codes.map((c) => (
            <div key={c.code} className="flex items-center justify-between gap-2 text-xs">
              <span className="flex items-center gap-2 text-slate-700">
                <span className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${SEVERITY_STYLE[c.severity]}`}>
                  {c.severity}
                </span>
                {LABELS[c.code] ?? c.code}
              </span>
              <span className="tabular-nums font-medium text-slate-900">{c.count}</span>
            </div>
          ))}
        </div>
      )}
      {summary && summary.top_documents.length > 0 && (
        <p className="mt-3 text-xs text-slate-500">
          Worst decks: {summary.top_documents.slice(0, 5).map((d) => `${d.title} (${d.anomalies})`).join(', ')}
        </p>
      )}
    </div>
  );
}
