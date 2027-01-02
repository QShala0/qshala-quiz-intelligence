'use client';

import { useState, useEffect, useRef } from 'react';
import {
  UploadCloud,
  FileText,
  Trash2,
  CheckCircle2,
  AlertCircle,
  Loader2,
  RotateCcw,
  Clock,
  X,
  ShieldAlert,
} from 'lucide-react';
import Link from 'next/link';
import { api } from '../../lib/api';
import LoadErrorBanner from '../../components/LoadErrorBanner';
import { DocumentItem, Slide, UploadDuplicateReport, IngestionStatus, cleanSteps, getActiveStageIndex } from '../../lib/types';
import SlideViewerModal from '../../components/SlideViewerModal';
import TableSkeleton from '../../components/TableSkeleton';
import UploadReportDialog from '../../components/UploadReportDialog';
import SharePointSyncManager from '../../components/SharePointSyncManager';
import ImportTabsBar from '../../components/ImportTabsBar';
import { useUpload } from '../../context/UploadContext';
import { useConfirm, useToast, QT, QTAnim } from '../../components/ui';

// Toggle to temporarily pause all uploads & SharePoint imports on /uploads without removing existing code.
const IMPORTS_PAUSED: boolean = false;

// Decks whose duplicate report was already shown (or that finished before this feature): never shown again.
const SEEN_KEY = 'qshala_upload_reports_seen';

function readSeen(): Set<string> | null {
  try {
    const raw = localStorage.getItem(SEEN_KEY);
    return raw ? new Set<string>(JSON.parse(raw)) : null;
  } catch {
    return null;
  }
}

function writeSeen(seen: Set<string>) {
  try {
    localStorage.setItem(SEEN_KEY, JSON.stringify(Array.from(seen).slice(-2000)));
  } catch {
    /* private mode: the report may be offered again next visit, which is harmless */
  }
}

interface FoundReport {
  docId: string;
  deckTitle: string;
  report: UploadDuplicateReport;
}

// Reports of decks that finished without this tab driving the upload (SharePoint imports, an upload from another
// computer, a deck that finished while the page was closed). Each deck is offered once. The very first visit only
// records what is already there, so old decks do not all pop up at once.
async function findNewReports(docs: DocumentItem[], handledDocIds: Set<string>): Promise<FoundReport[]> {
  const completed = docs.filter((d) => d.processing_status === 'COMPLETED');
  const seen = readSeen();
  if (!seen) {
    writeSeen(new Set(completed.map((d) => d.id)));
    return [];
  }
  const fresh = completed.filter((d) => !seen.has(d.id));
  if (fresh.length === 0) return [];
  const next = new Set(seen);
  const found: FoundReport[] = [];
  for (const d of fresh) {
    next.add(d.id);
    if (handledDocIds.has(d.id)) continue;       // the upload dialog of this tab already covers it
    try {
      const report = await api.getUploadReport(d.id);
      if (report) found.push({ docId: d.id, deckTitle: d.filename, report });
    } catch {
      next.delete(d.id);                          // could not load it: try again on the next refresh
    }
  }
  writeSeen(next);
  return found;
}

const isActive = (d: DocumentItem) => d.processing_status === 'PENDING' || d.processing_status === 'PROCESSING';

function fmtIngested(iso?: string | null): string {
  if (!iso) return '';
  const t = new Date(iso);
  if (Number.isNaN(t.getTime())) return '';
  return t.toLocaleString('en-IN', { day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit' });
}

export default function UploadPage() {
  const confirm = useConfirm();
  const toast = useToast();
  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [selectedSlide, setSelectedSlide] = useState<Slide | null>(null);
  const [reopenedReport, setReopenedReport] = useState<{ deckTitle: string; report: UploadDuplicateReport } | null>(null);
  const [autoReports, setAutoReports] = useState<FoundReport[]>([]);
  const [progressById, setProgressById] = useState<Record<string, { pct: number; step: string }>>({});
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [uploadSource, setUploadSource] = useState<'local' | 'sharepoint'>('sharepoint');

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const params = new URLSearchParams(window.location.search);
    const nextTab: 'local' | 'sharepoint' | null =
      params.get('tab') === 'local' || window.location.hash === '#local'
        ? 'local'
        : params.get('tab') === 'sharepoint' || window.location.hash === '#sharepoint'
        ? 'sharepoint'
        : null;
    if (!nextTab) return;
    const id = window.requestAnimationFrame(() => setUploadSource(nextTab));
    return () => window.cancelAnimationFrame(id);
  }, []);

  const {
    activeBatchId,
    items,
    summary,
    uploading,
    activeDocId,
    activeFileName,
    pipelineProgress,
    uploadDetail,
    cancelling,
    timing,
    showLog,
    setShowLog,
    version,
    uploadReports,
    showUploadReportDialog,
    dismissUploadReportDialog,
    handleMultiFileUpload,
    handleRetry,
    handleCancelBatch,
    handleCancelItem,
    handleCancelPending,
    handleCancel,
    dismissProgress,
    fmtMB,
    fmtDuration,
  } = useUpload();

  const [activeStatuses, setActiveStatuses] = useState<Record<string, IngestionStatus>>({});
  const [justCompletedDoc, setJustCompletedDoc] = useState<{ id: string; filename: string; completedAt: number } | null>(null);
  const [cancellingServerDoc, setCancellingServerDoc] = useState(false);
  const activeStatusesRef = useRef(activeStatuses);
  useEffect(() => {
    activeStatusesRef.current = activeStatuses;
  }, [activeStatuses]);

  // Load documents on initial mount, and on version bump only when an upload newly finishes
  const prevItemsRef = useRef(items);
  const hasLoadedOnceRef = useRef(false);

  useEffect(() => {
    let ignore = false;
    async function loadDocs() {
      try {
        const data = await api.listDocuments();
        if (!ignore) {
          hasLoadedOnceRef.current = true;
          setDocuments(data);
          setLoadError(null);
          const found = await findNewReports(data, new Set(items.map((i) => i.docId).filter(Boolean) as string[]));
          if (!ignore && found.length) setAutoReports((prev) => [...prev, ...found.filter((f) => !prev.some((p) => p.docId === f.docId))]);
        }
      } catch (err) {
        console.error(err);
        if (!ignore) setLoadError(err instanceof Error && err.message ? err.message : 'The server could not be reached.');
      } finally {
        if (!ignore) setLoading(false);
      }
    }

    if (!hasLoadedOnceRef.current) {
      loadDocs();
      return () => {
        ignore = true;
      };
    }

    // Only refetch when an item in the upload queue newly transitions to 'COMPLETED' or 'HELD'
    const hasNewlyCompleted = items.some(
      (item) =>
        (item.phase === 'COMPLETED' || item.phase === 'HELD') &&
        !prevItemsRef.current.some(
          (p) => p.clientItemId === item.clientItemId && (p.phase === 'COMPLETED' || p.phase === 'HELD')
        )
    );
    prevItemsRef.current = items;

    if (hasNewlyCompleted) {
      loadDocs();
    }

    return () => {
      ignore = true;
    };
  }, [version, items]);

  // Keep the list live: decks that arrive from SharePoint are ingested by the worker, not by this tab, so poll
  // (every 1.5 s while something is processing, every 15 s otherwise), show each processing deck's progress, and
  // open the duplicate report when a deck finishes.
  const hasActive = documents.some(isActive);
  const itemsForPoll = useRef(items);
  useEffect(() => {
    itemsForPoll.current = items;
  }, [items]);

  useEffect(() => {
    let stop = false;
    const tick = async () => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
        return;
      }
      try {
        const docs = await api.listDocuments();
        if (stop) return;
        hasLoadedOnceRef.current = true;
        setDocuments(docs);
        setLoading(false);
        const active = docs.filter(isActive).slice(0, 10);
        const entries = await Promise.all(
          active.map(async (d) => {
            try {
              const st = await api.getIngestionStatus(d.id);
              return [d.id, st] as const;
            } catch {
              return null;
            }
          })
        );
        if (stop) return;
        const validEntries = entries.filter((e): e is [string, IngestionStatus] => e !== null);
        const nextStatusMap = Object.fromEntries(validEntries);
        setActiveStatuses(nextStatusMap);

        // Check if any deck that was previously active in state has just completed
        const prevActiveMap = activeStatusesRef.current;
        for (const [pId, pStatus] of Object.entries(prevActiveMap)) {
          const docNow = docs.find((d) => d.id === pId);
          if (docNow && docNow.processing_status === 'COMPLETED' && pStatus.status !== 'COMPLETED') {
            setJustCompletedDoc({ id: docNow.id, filename: docNow.filename, completedAt: Date.now() });
            setTimeout(() => {
              setJustCompletedDoc((cur) => (cur?.id === docNow.id ? null : cur));
            }, 5000);
          }
        }

        setProgressById(
          Object.fromEntries(
            validEntries.map(([id, st]) => [
              id,
              {
                pct: Math.max(0, Math.min(100, Math.round(st.progress_percentage || 0))),
                step: st.current_step || '',
              },
            ])
          )
        );
        const found = await findNewReports(docs, new Set(itemsForPoll.current.map((i) => i.docId).filter(Boolean) as string[]));
        if (!stop && found.length) setAutoReports((prev) => [...prev, ...found.filter((f) => !prev.some((p) => p.docId === f.docId))]);
      } catch {
        /* a failed refresh keeps what is on screen; the next one tries again */
      }
    };
    const timer = setInterval(tick, hasActive ? 1500 : 15000);
    return () => {
      stop = true;
      clearInterval(timer);
    };
  }, [hasActive]);

  // A report this tab's own upload dialog has shown counts as seen, so it is not offered a second time.
  useEffect(() => {
    const ids = Object.keys(uploadReports);
    if (ids.length === 0) return;
    const seen = readSeen();
    if (!seen) return;
    ids.forEach((id) => seen.add(id));
    writeSeen(seen);
  }, [uploadReports]);

  const retryLoadDocs = async () => {
    setLoading(true);
    try {
      setDocuments(await api.listDocuments());
      setLoadError(null);
    } catch (err) {
      setLoadError(err instanceof Error && err.message ? err.message : 'The server could not be reached.');
    } finally {
      setLoading(false);
    }
  };

  const handleViewUploadReport = async (doc: DocumentItem) => {
    try {
      const report = await api.getUploadReport(doc.id);
      if (!report) {
        toast.info('This deck has no report yet. QT looked everywhere.');
        return;
      }
      setReopenedReport({ deckTitle: doc.filename, report });
    } catch (err) {
      console.error(err);
      toast.error('That report is hiding. Try opening it again.');
    }
  };

  const handleDelete = async (id: string) => {
    if (!(await confirm({ title: 'Delete this deck?', message: 'The deck AND all of its questions and slides will be removed from the vault. This cannot be undone from the app.', danger: true }))) return;
    setDeleteError(null);
    try {
      await api.deleteDocument(id);
      // P1-2: Update local state immediately instead of refetching the entire list
      setDocuments((prev) => prev.filter((d) => d.id !== id));
    } catch (err) {
      console.error(err);
      setDeleteError(`The deck was not deleted: ${err instanceof Error && err.message ? err.message : 'the server could not be reached.'}`);
    }
  };

  // Active deck calculation: supports both in-browser uploads and server-side processing decks (SharePoint imports)
  const serverActiveDoc =
    documents.find((d) => d.processing_status === 'PROCESSING') ||
    documents.find((d) => d.processing_status === 'PENDING');
  const serverActiveStatus = serverActiveDoc ? activeStatuses[serverActiveDoc.id] : null;

  const isLocalActive = Boolean(activeDocId && pipelineProgress);
  const isServerActive = Boolean(serverActiveDoc);
  const effectiveDocId = activeDocId || serverActiveDoc?.id || justCompletedDoc?.id || null;
  const effectiveFileName =
    activeFileName || serverActiveDoc?.filename || justCompletedDoc?.filename || null;

  const effectiveProgress = isLocalActive
    ? pipelineProgress
    : isServerActive && serverActiveDoc
    ? {
        step:
          serverActiveStatus?.current_step ||
          (serverActiveDoc.processing_status === 'PENDING'
            ? 'Queued for processing — one deck at a time'
            : 'Processing presentation...'),
        percentage: Math.max(
          0,
          Math.min(
            100,
            Math.round(
              serverActiveStatus?.progress_percentage ??
                (serverActiveDoc.processing_status === 'PENDING' ? 5 : 20)
            )
          )
        ),
        slides: serverActiveStatus?.slides_processed ?? serverActiveDoc.slide_count ?? 0,
        questions: serverActiveStatus?.questions_extracted ?? serverActiveDoc.question_count ?? 0,
        status: serverActiveStatus?.status || serverActiveDoc.processing_status,
        detail: serverActiveStatus?.detail || null,
        events: serverActiveStatus?.events || [],
        memory: serverActiveStatus
          ? {
              cur: serverActiveStatus.memory_mb,
              peak: serverActiveStatus.peak_memory_mb,
              limit: serverActiveStatus.memory_limit_mb,
            }
          : undefined,
        error: serverActiveStatus?.error || null,
      }
    : justCompletedDoc
    ? {
        step: 'Ingestion completed successfully',
        percentage: 100,
        slides: 0,
        questions: 0,
        status: 'COMPLETED',
        detail: null,
        events: [],
        memory: undefined,
        error: null,
      }
    : null;

  const handleCancelActiveDeck = async () => {
    if (activeDocId) {
      await handleCancel();
      return;
    }
    if (serverActiveDoc) {
      setCancellingServerDoc(true);
      try {
        await api.cancelIngestion(serverActiveDoc.id);
        toast.info('Cancellation requested for active presentation.');
        const updated = await api.listDocuments();
        setDocuments(updated);
      } catch (err: unknown) {
        toast.error(err instanceof Error ? err.message : 'Failed to cancel deck');
      } finally {
        setCancellingServerDoc(false);
      }
    }
  };

  const handleSharePointTransferComplete = async () => {
    try {
      const docs = await api.listDocuments();
      setDocuments(docs);
    } catch {
      /* Polling will pick up the newly queued decks shortly */
    }
  };

  const handleSelectedFiles = (files: File[]) => {
    const validFiles = files.filter((f) => {
      const ext = f.name.slice(f.name.lastIndexOf('.')).toLowerCase();
      return ['.pptx', '.ppt', '.pdf'].includes(ext);
    });
    if (validFiles.length === 0) {
      toast.error('QT only reads PowerPoint (.pptx, .ppt) and PDF decks. Pick one of those?');
      return;
    }
    if (validFiles.length > 25) {
      toast.info('That is a big stack! QT took the first 25 files. Send the rest next.');
    }
    handleMultiFileUpload(validFiles.slice(0, 25));
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      handleSelectedFiles(Array.from(e.dataTransfer.files));
    }
  };

  const hasQueuedItems = items.some((it) => it.phase === 'QUEUED');
  const hasActiveItems = items.some(
    (it) =>
      it.phase === 'WAITING' ||
      it.phase === 'UPLOADING' ||
      it.phase === 'QUEUED' ||
      it.phase === 'PROCESSING'
  );
  const isAllBatchDone =
    items.length > 0 &&
    items.every(
      (it) =>
        it.phase === 'COMPLETED' ||
        it.phase === 'HELD' ||
        it.phase === 'FAILED' ||
        it.phase === 'CANCELLED'
    );

  if (IMPORTS_PAUSED) {
    return (
      <div className="min-h-[calc(100vh-4rem)] flex items-center justify-center p-6 bg-[#FBF7EE]">
        <div className="w-full max-w-md rounded-2xl border border-[#E9DFC9] bg-[#FFFCF5] p-8 text-center shadow-sm space-y-4">
          <div className="mx-auto flex h-11 w-11 items-center justify-center rounded-xl bg-[#FBF7EE] border border-[#E9DFC9] text-[#686D7B]">
            <Clock className="h-5 w-5" />
          </div>
          <div className="space-y-1.5">
            <h1 className="text-[20px] font-bold tracking-tight text-[#1E222D]">
              Imports are paused right now
            </h1>
            <p className="text-[13.5px] text-[#4B5263] leading-relaxed">
              PPT uploads and SharePoint imports are temporarily paused while we check the question bank. Question curation and the Question Bank remain available.
            </p>
          </div>
          <div className="flex flex-wrap items-center justify-center gap-2.5 pt-2">
            <Link
              href="/generate"
              className="inline-flex items-center justify-center rounded-lg bg-[#1E222D] px-4 py-2 text-[13px] font-semibold text-[#FFFCF5] hover:bg-[#2B3040] transition-colors"
            >
              Create Quiz
            </Link>
            <Link
              href="/knowledge-base"
              className="inline-flex items-center justify-center rounded-lg border border-[#D8CBB0] bg-[#FFFCF5] px-4 py-2 text-[13px] font-semibold text-[#1E222D] hover:bg-[#FFF6E0] transition-colors"
            >
              Question Bank
            </Link>
            <Link
              href="/review"
              className="inline-flex items-center justify-center rounded-lg border border-[#D8CBB0] bg-[#FFF0C7]/60 px-4 py-2 text-[13px] font-semibold text-[#1E222D] hover:bg-[#FFF0C7] transition-colors"
            >
              Needs Review
            </Link>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="p-6 sm:p-8 lg:p-10 max-w-6xl mx-auto space-y-8">
      {/* Header */}
      <div>
        <h1 className="text-[28px] sm:text-[32px] font-bold tracking-tight text-slate-900 leading-tight">
          Upload Center
        </h1>
        <p className="mt-1 text-[14px] text-slate-500 font-normal leading-relaxed">
          Upload presentation decks from your computer or import directly from your organization&apos;s SharePoint library.
        </p>
      </div>

      {/* Sub-tabs: SharePoint Library vs Upload Files vs Needs Review */}
      <ImportTabsBar
        activeTab={uploadSource}
        onSelectUploadTab={setUploadSource}
        hasActiveUpload={hasActiveItems || hasActive}
      />

      {uploadSource === 'local' ? (
        <>
          {/* Drag & Drop Upload Zone (supports multi-file select up to 25) */}
      <div
        onDragOver={(e) => e.preventDefault()}
        onDrop={handleDrop}
        onClick={() => fileInputRef.current?.click()}
        className="relative flex flex-col items-center justify-center rounded-xl border-2 border-dashed border-slate-300 bg-white p-10 text-center hover:border-amber-400 transition-colors cursor-pointer group shadow-sm shadow-slate-100/50"
      >
        {/* Fishbowl Cat perched at the corner of the dropzone */}
        <div className="absolute top-3 right-4 select-none opacity-85 group-hover:opacity-100 transition-opacity">
          <QT
            pose="fishbowl"
            height={44}
            interactive={true}
            motion="breathe"
            speechBubble="Drop decks into the pool! I'm watching the slides."
            bubblePosition="top-left"
            alt="QT looking curiously into the fishbowl"
          />
        </div>

        <input
          ref={fileInputRef}
          type="file"
          multiple
          accept=".pptx,.ppt,.pdf"
          className="hidden"
          onChange={(e) => {
            if (e.target.files && e.target.files.length > 0) {
              handleSelectedFiles(Array.from(e.target.files));
              e.target.value = '';
            }
          }}
        />

        <div className="flex h-12 w-12 items-center justify-center rounded-xl bg-blue-50 text-blue-600 mb-3 group-hover:scale-105 transition-transform">
          <UploadCloud className="h-6 w-6" />
        </div>

        <h3 className="text-[16px] font-bold text-slate-900">Add quiz material (up to 25 files)</h3>
        <p className="mt-1 text-[13px] text-slate-500 max-w-sm font-normal leading-relaxed">
          Drag and drop multiple PowerPoint (<code className="font-mono text-slate-700">.pptx, .ppt</code>) or PDF files here
        </p>

        <div className="mt-4">
          <button
            type="button"
            className="rounded-lg border border-slate-200 bg-white px-4 py-2 text-[13px] sm:text-[14px] font-semibold text-slate-700 hover:bg-slate-50 transition-colors shadow-sm cursor-pointer"
          >
            {uploading ? 'Sending files...' : 'Browse files'}
          </button>
        </div>
      </div>

      {/* Active Batch Summary & Queue Table */}
      {activeBatchId && items.length > 0 && (
        <div className="rounded-xl border border-slate-200/90 bg-white p-6 shadow-sm space-y-4 animate-in fade-in transition-all">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-4">
            <div>
              <div className="flex items-center gap-2">
                <span
                  className={`flex h-2.5 w-2.5 rounded-full ${
                    isAllBatchDone
                      ? items.some((it) => it.phase === 'FAILED')
                        ? 'bg-rose-500'
                        : 'bg-emerald-500'
                      : 'bg-blue-600 animate-pulse'
                  }`}
                />
                <h3 className="text-[16px] font-bold text-slate-900">Batch Ingestion Queue</h3>
              </div>
              <p className="text-[13.5px] font-semibold text-slate-700 mt-1">{summary}</p>
            </div>

            <div className="flex items-center gap-2">
              {/* Cancel Entire Batch Button */}
              {hasActiveItems && (
                <button
                  type="button"
                  onClick={async () => {
                    if (await confirm({ title: 'Cancel this batch?', message: 'Upload and processing will stop for all unfinished decks in this batch.', confirmLabel: 'Cancel batch', cancelLabel: 'Keep going', danger: true })) {
                      handleCancelBatch();
                    }
                  }}
                  disabled={cancelling}
                  className="rounded-lg border border-rose-300 bg-rose-50 px-3.5 py-1.5 text-[12.5px] font-semibold text-rose-700 hover:bg-rose-100 transition-colors cursor-pointer flex items-center gap-1.5"
                  title="Cancel all remaining uploads and background ingestion for this batch"
                >
                  {cancelling ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <X className="h-3.5 w-3.5" />
                  )}
                  <span>Cancel Batch</span>
                </button>
              )}

              {/* Cancel remaining queued decks only */}
              {hasQueuedItems && (
                <button
                  type="button"
                  onClick={handleCancelPending}
                  className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-[12px] font-medium text-slate-600 hover:bg-slate-50 transition-colors cursor-pointer"
                  title="Cancel all queued decks in this batch that have not started processing yet"
                >
                  Cancel queued only
                </button>
              )}

              {/* Dismiss batch button when finished */}
              {isAllBatchDone && (
                <button
                  type="button"
                  onClick={dismissProgress}
                  className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-[12px] font-semibold text-slate-600 hover:bg-slate-50 transition-colors cursor-pointer"
                >
                  Dismiss batch
                </button>
              )}
            </div>
          </div>

          {/* Scrollable file list */}
          <div className="max-h-96 overflow-y-auto divide-y divide-slate-100 rounded-lg border border-slate-100 bg-slate-50/50">
            {items.map((item, idx) => {
              const isItemCompleted = item.phase === 'COMPLETED';
              const isItemHeld = item.phase === 'HELD';
              const isItemProcessing = item.phase === 'PROCESSING';
              const isItemUploading = item.phase === 'UPLOADING';
              const isItemQueued = item.phase === 'QUEUED';
              const isItemWaiting = item.phase === 'WAITING';
              const isItemFailed = item.phase === 'FAILED';
              const isItemCancelled = item.phase === 'CANCELLED';

              return (
                <div
                  key={item.clientItemId || idx}
                  className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 p-3.5 bg-white hover:bg-slate-50/70 transition-colors"
                >
                  {/* File info */}
                  <div className="flex items-start gap-3 min-w-0 flex-1">
                    <div className="mt-0.5 shrink-0">
                      {isItemCompleted ? (
                        <CheckCircle2 className="h-5 w-5 text-emerald-600" />
                      ) : isItemHeld ? (
                        <ShieldAlert className="h-5 w-5 text-amber-600" />
                      ) : isItemFailed ? (
                        <AlertCircle className="h-5 w-5 text-rose-600" />
                      ) : isItemCancelled ? (
                        <X className="h-5 w-5 text-slate-400" />
                      ) : isItemProcessing ? (
                        <Loader2 className="h-5 w-5 animate-spin text-blue-600" />
                      ) : isItemUploading ? (
                        <UploadCloud className="h-5 w-5 text-indigo-600 animate-pulse" />
                      ) : isItemQueued ? (
                        <Clock className="h-5 w-5 text-amber-600" />
                      ) : (
                        <FileText className="h-5 w-5 text-slate-400" />
                      )}
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-[13.5px] font-semibold text-slate-900 truncate">
                          {item.filename}
                        </span>
                        {item.size > 0 && (
                          <span className="text-[11.5px] text-slate-400 font-normal">
                            ({fmtMB(item.size)} MB)
                          </span>
                        )}
                        {/* Status Badge */}
                        <span
                          className={`inline-flex items-center px-2 py-0.5 rounded text-[11px] font-semibold ${
                            item.isDuplicate || item.step === 'Already in QShala' || item.error === 'Already in QShala'
                              ? 'bg-amber-50 text-amber-800 border border-amber-200'
                              : isItemCompleted
                              ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                              : isItemHeld
                              ? 'bg-amber-50 text-amber-900 border border-amber-300'
                              : isItemProcessing
                              ? 'bg-blue-50 text-blue-700 border border-blue-200 animate-pulse'
                              : isItemUploading
                              ? 'bg-indigo-50 text-indigo-700 border border-indigo-200'
                              : isItemQueued
                              ? 'bg-amber-50 text-amber-800 border border-amber-200'
                              : isItemFailed
                              ? 'bg-rose-50 text-rose-700 border border-rose-200'
                              : isItemCancelled
                              ? 'bg-slate-100 text-slate-600 border border-slate-200'
                              : 'bg-slate-100 text-slate-600 border border-slate-200'
                          }`}
                        >
                          {item.isDuplicate || item.step === 'Already in QShala' || item.error === 'Already in QShala'
                            ? 'Already in QShala'
                            : isItemQueued
                            ? item.queuePosition !== null && item.queuePosition !== undefined
                              ? item.queuePosition === 0
                                ? 'Next in server queue'
                                : `#${item.queuePosition + 1} in server queue`
                              : 'In server queue'
                            : isItemUploading
                            ? 'Uploading bytes'
                            : isItemProcessing
                            ? 'Processing on server'
                            : isItemCompleted
                            ? 'Complete'
                            : isItemHeld
                            ? 'Held for Review'
                            : isItemFailed
                            ? 'Failed'
                            : isItemCancelled
                            ? 'Cancelled'
                            : 'Waiting to upload'}
                        </span>
                      </div>

                      {/* Detailed sub-status or step */}
                      <p className="text-[12px] text-slate-600 truncate mt-1">
                        {item.isDuplicate || item.step === 'Already in QShala' || item.error === 'Already in QShala'
                          ? 'Already in QShala — duplicate deck skipped'
                          : isItemCompleted
                          ? `✓ Ingestion complete — ${item.slides || 0} slides processed · ${item.questions || 0} questions extracted & indexed`
                          : isItemHeld
                          ? item.error || item.step || 'Deck stopped before bank — review in Needs Review -> Decks'
                          : isItemFailed
                          ? `Error: ${item.error || 'Ingestion encountered an error'}`
                          : isItemProcessing
                          ? `${item.step || 'Processing presentation...'}${
                              item.slides ? ` (${item.slides} slides` : ''
                            }${
                              item.questions ? `, ${item.questions} questions found)` : item.slides ? ')' : ''
                            }`
                          : isItemUploading
                          ? item.step || 'Uploading file bytes to server...'
                          : isItemQueued
                          ? `Uploaded to server · Waiting for worker (${
                              item.queuePosition !== null && item.queuePosition !== undefined
                                ? item.queuePosition === 0
                                  ? 'next deck up to process'
                                  : `${item.queuePosition} deck(s) ahead in queue`
                                : 'in queue'
                            })`
                          : isItemCancelled
                          ? 'Cancelled by user'
                          : `Waiting in browser queue — next to upload (${fmtMB(item.size)} MB)`}
                      </p>

                      {isItemHeld && (
                        <Link
                          href="/review/decks"
                          className="mt-1 inline-flex items-center gap-1 text-[12px] font-semibold text-amber-800 hover:text-amber-950 hover:underline"
                        >
                          Review in Needs Review → Decks →
                        </Link>
                      )}

                      {/* The questions are already stored while AI tagging runs: let the uploader open them now */}
                      {isItemProcessing && item.docId && (item.savedQuestions ?? 0) > 0 && (
                        <Link
                          href={`/knowledge-base?deck=${encodeURIComponent(item.docId)}`}
                          className="mt-1 inline-flex items-center gap-1 text-[12px] font-semibold text-blue-600 hover:text-blue-700 hover:underline"
                          data-testid="saved-questions-link"
                        >
                          {item.savedQuestions} questions saved — open them now (AI tags are still being added) →
                        </Link>
                      )}

                      {/* Detailed Progress bar for in-flight uploading or processing */}
                      {(isItemProcessing || isItemUploading) && (
                        <div className="mt-2 space-y-1">
                          <div className="flex justify-between text-[11px] text-slate-500 font-medium">
                            <span>
                              {isItemUploading ? 'Transferring file bytes' : 'AI Ingestion Pipeline'}
                            </span>
                            <span>{Math.round(item.percentage)}%</span>
                          </div>
                          <div className="h-1.5 w-full max-w-md overflow-hidden rounded-full bg-slate-100">
                            <div
                              className={`h-full transition-all duration-300 ${
                                isItemUploading ? 'bg-indigo-500' : 'bg-blue-600'
                              }`}
                              style={{ width: `${Math.max(item.percentage, 5)}%` }}
                            />
                          </div>
                        </div>
                      )}
                    </div>
                  </div>

                  {/* Actions column */}
                  <div className="shrink-0 flex items-center gap-2">
                    {isItemFailed && (item.jobId || item.file) && (
                      <button
                        type="button"
                        onClick={() => handleRetry(item.jobId || item.clientItemId)}
                        className="inline-flex items-center gap-1 px-3 py-1 text-[12px] font-semibold text-blue-600 bg-blue-50 hover:bg-blue-100 rounded-lg transition-colors cursor-pointer"
                      >
                        <RotateCcw className="h-3 w-3" />
                        <span>Retry</span>
                      </button>
                    )}
                    {(isItemWaiting || isItemQueued || isItemUploading) && (
                      <button
                        type="button"
                        onClick={() => handleCancelItem(item.clientItemId)}
                        className="inline-flex items-center gap-1 px-2.5 py-1 text-[11.5px] font-medium text-slate-500 hover:text-rose-600 hover:bg-rose-50 border border-slate-200 hover:border-rose-200 rounded-lg transition-colors cursor-pointer"
                        title={isItemWaiting ? 'Remove from upload queue' : 'Cancel this deck'}
                      >
                        <X className="h-3 w-3" />
                        <span>Cancel</span>
                      </button>
                    )}
                    {isItemCompleted && (
                      <span className="text-[12px] font-semibold text-emerald-600">Done</span>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Real-time Ingestion Progress for currently processing deck (step detail + activity log) */}
      {effectiveProgress && (effectiveDocId || effectiveProgress.status === 'COMPLETED') && (
        <div
          className={`rounded-xl border p-6 shadow-sm space-y-4 animate-in fade-in transition-all ${
            effectiveProgress.status === 'COMPLETED' || effectiveProgress.percentage >= 100
              ? 'border-emerald-200 bg-emerald-50/25'
              : effectiveProgress.status === 'FAILED'
              ? 'border-rose-200 bg-rose-50/25'
              : effectiveProgress.status === 'CANCELLED'
              ? 'border-amber-200 bg-amber-50/30'
              : 'border-slate-200 bg-white'
          }`}
        >
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-3">
              {effectiveProgress.status === 'COMPLETED' || effectiveProgress.percentage >= 100 ? (
                <CheckCircle2 className="h-5 w-5 text-emerald-600 shrink-0" />
              ) : effectiveProgress.status === 'FAILED' ? (
                <AlertCircle className="h-5 w-5 text-rose-600 shrink-0" />
              ) : effectiveProgress.status === 'CANCELLED' ? (
                <X className="h-5 w-5 text-amber-600 shrink-0" />
              ) : (
                <Loader2 className="h-5 w-5 animate-spin text-blue-600 shrink-0" />
              )}
              <div>
                <h4 className="text-[13px] font-semibold text-slate-900 flex items-center gap-2">
                  <span>Active Deck Processing</span>
                  {effectiveFileName && (
                    <span className="font-normal text-slate-500 truncate max-w-sm block">
                      · {effectiveFileName}
                    </span>
                  )}
                </h4>
                <p className="text-[12px] text-slate-500 font-normal">{effectiveProgress.step}</p>
              </div>
            </div>

            <div className="flex items-center gap-3">
              <span
                className={`text-[14px] font-bold ${
                  effectiveProgress.status === 'COMPLETED' || effectiveProgress.percentage >= 100
                    ? 'text-emerald-600'
                    : effectiveProgress.status === 'FAILED'
                    ? 'text-rose-600'
                    : 'text-blue-600'
                }`}
              >
                {effectiveProgress.status === 'CANCELLED' ? '' : `${effectiveProgress.percentage}%`}
              </span>

              {effectiveProgress.status === 'PROCESSING' && (
                <button
                  type="button"
                  onClick={handleCancelActiveDeck}
                  disabled={cancelling || cancellingServerDoc}
                  className="inline-flex items-center gap-1 rounded-lg border border-rose-200 bg-white px-3 py-1.5 text-[12px] font-semibold text-rose-600 hover:bg-rose-50 transition-colors disabled:opacity-60 cursor-pointer"
                  title="Stop this upload and remove everything it created on the server"
                >
                  <X className="h-3.5 w-3.5" />
                  {cancelling || cancellingServerDoc ? 'Cancelling...' : 'Cancel deck'}
                </button>
              )}
              {effectiveProgress.status === 'COMPLETED' && (
                <button
                  type="button"
                  onClick={() => {
                    setJustCompletedDoc(null);
                    dismissProgress();
                  }}
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[11.5px] font-medium text-slate-600 hover:bg-slate-50 transition-colors cursor-pointer"
                >
                  Dismiss
                </button>
              )}
            </div>
          </div>

          <div className="relative pt-7 pb-1">
            {/* Mascot chasing the progress ball along the bar, curling up asleep when done */}
            <div
              className="absolute top-0 -translate-x-1/2 select-none transition-all duration-300 z-10"
              style={{
                left: `${Math.max(6, Math.min(94, effectiveProgress.percentage))}%`,
              }}
            >
              <QT
                pose={effectiveProgress.status === 'COMPLETED' || effectiveProgress.percentage >= 100 ? 'sleepy' : 'chase-blue'}
                height={34}
                interactive={true}
                motion={effectiveProgress.status === 'COMPLETED' ? 'breathe' : 'pounce'}
                speechBubble={
                  effectiveProgress.status === 'COMPLETED'
                    ? 'All decks indexed! Time for a catnap.'
                    : 'Pouncing through slides!'
                }
                bubblePosition="top"
                alt={effectiveProgress.status === 'COMPLETED' ? 'QT sleeping after upload' : 'QT chasing the progress ball'}
              />
            </div>
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-100">
              <div
                className={`h-full transition-all duration-300 ${
                  effectiveProgress.status === 'COMPLETED'
                    ? 'bg-emerald-600'
                    : effectiveProgress.status === 'HELD' || effectiveProgress.status === 'CANCELLED'
                    ? 'bg-amber-500'
                    : effectiveProgress.status === 'FAILED'
                    ? 'bg-rose-600'
                    : effectiveProgress.percentage >= 100
                    ? 'bg-emerald-600'
                    : 'bg-blue-600'
                }`}
                style={{ width: `${effectiveProgress.percentage}%` }}
              />
            </div>
          </div>

          {/* Live upload detail: which slice is going up and how many MB have been sent */}
          {uploadDetail && effectiveProgress.status === 'PROCESSING' && (
            <div className="space-y-1.5">
              <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 text-[12px]">
                <span className="font-semibold text-slate-800">
                  {uploadDetail.totalChunks > 1
                    ? `Slice ${uploadDetail.chunkIndex} of ${uploadDetail.totalChunks}`
                    : 'Uploading in one piece'}
                </span>
                <span className="text-slate-500 font-normal tabular-nums">
                  {fmtMB(uploadDetail.bytesSent)} / {fmtMB(uploadDetail.totalBytes)} MB
                  {uploadDetail.totalChunks > 1 && ` · ${fmtMB(uploadDetail.chunkSize)} MB per slice`}
                </span>
              </div>
              <div className="h-1 w-full overflow-hidden rounded-full bg-slate-100">
                <div
                  className="h-full bg-blue-400 transition-all duration-200"
                  style={{
                    width: `${uploadDetail.totalBytes > 0 ? Math.round((uploadDetail.bytesSent / uploadDetail.totalBytes) * 100) : 0}%`,
                  }}
                />
              </div>
            </div>
          )}

          {/* Stopwatch */}
          {timing && timing.finishedAt && (
            <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 text-[12px]">
              <span className="font-semibold text-slate-800 tabular-nums">
                {effectiveProgress.status === 'COMPLETED'
                  ? `Finished in ${fmtDuration(timing.finishedAt - timing.startedAt)}`
                  : `Stopped after ${fmtDuration(timing.finishedAt - timing.startedAt)}`}
              </span>
              <span className="text-slate-500 font-normal tabular-nums">
                {`Upload ${fmtDuration((timing.uploadEndedAt ?? timing.finishedAt) - timing.startedAt)}`}
                {timing.uploadEndedAt &&
                  ` · Extract, tag & index ${fmtDuration(timing.finishedAt - timing.uploadEndedAt)}`}
              </span>
            </div>
          )}

          {/* Activity log and memory info */}
          {effectiveProgress.status === 'PROCESSING' &&
            (effectiveProgress.detail || (effectiveProgress.events || []).length > 0) && (
              <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3 space-y-2">
                <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-1">
                  <p className="text-[12.5px] font-semibold text-slate-800 leading-snug">
                    {effectiveProgress.detail || effectiveProgress.step}
                  </p>
                  {effectiveProgress.memory?.cur != null && (() => {
                    const cur = effectiveProgress.memory!.cur as number;
                    const limit = effectiveProgress.memory!.limit || 2048;
                    const ratio = limit ? cur / limit : 0;
                    const cls =
                      ratio > 0.92
                        ? 'bg-red-100 text-red-700'
                        : ratio > 0.8
                        ? 'bg-amber-100 text-amber-800'
                        : 'bg-slate-200 text-slate-700';
                    return (
                      <span
                        className={`rounded px-2 py-0.5 text-[11px] font-semibold tabular-nums ${cls}`}
                      >
                        Server memory {Math.round(cur)} MB
                        {limit ? ` of ${Math.round(limit)} MB` : ''}
                      </span>
                    );
                  })()}
                </div>
                {(effectiveProgress.events || []).length > 0 && (
                  <div>
                    <button
                      type="button"
                      onClick={() => setShowLog((v) => !v)}
                      className="text-[11.5px] font-semibold text-blue-600 hover:text-blue-700 cursor-pointer"
                    >
                      {showLog
                        ? 'Hide activity log'
                        : `Show activity log (${(effectiveProgress.events || []).length})`}
                    </button>
                    {showLog && (
                      <ul className="mt-1.5 max-h-44 space-y-0.5 overflow-y-auto font-mono text-[11px] text-slate-600">
                        {[...(effectiveProgress.events || [])].reverse().map((e, i) => (
                          <li key={i} className="flex gap-2">
                            <span className="shrink-0 text-slate-400 tabular-nums">
                              {new Date(e.ts * 1000).toLocaleTimeString()}
                            </span>
                            <span className="break-words">{e.msg}</span>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                )}
              </div>
            )}

          {/* 6 Clean Steps including Pre-parser */}
          <div
            className={`grid grid-cols-6 gap-2 pt-2 text-center text-xs ${
              effectiveProgress.status === 'CANCELLED' ? 'hidden' : ''
            }`}
          >
            {cleanSteps.map((step, idx) => {
              const isFinished =
                effectiveProgress.status === 'COMPLETED' || effectiveProgress.percentage >= 100;
              const activeStage = getActiveStageIndex(effectiveProgress.percentage, effectiveProgress.step);
              const isPast = !isFinished && idx < activeStage;
              const isCurrent = !isFinished && idx === activeStage;

              return (
                <div key={step} className="space-y-1">
                  <div
                    className={`h-1.5 rounded-full transition-all duration-300 ${
                      isFinished || isPast
                        ? 'bg-emerald-500'
                        : isCurrent
                        ? 'bg-blue-600 animate-pulse'
                        : 'bg-slate-200'
                    }`}
                  />
                  <span
                    className={`text-[12px] block truncate ${
                      isFinished
                        ? 'text-emerald-700 font-medium'
                        : isCurrent
                        ? 'font-bold text-blue-600'
                        : isPast
                        ? 'text-slate-700 font-medium'
                        : 'text-slate-400'
                    }`}
                  >
                    {step}
                  </span>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Ingested Decks Table (Local Manual Uploads) */}
      <div className="rounded-xl border border-slate-200/80 bg-white shadow-sm shadow-slate-100/50 overflow-hidden">
        <div className="border-b border-slate-100 px-6 py-4 flex items-center justify-between">
          <h2 className="text-[16px] font-semibold tracking-tight text-slate-900">Recent uploads</h2>
          <span className="text-[12px] text-slate-500 font-normal">
            {documents.length} presentations
          </span>
        </div>

        {loading ? (
          <TableSkeleton columns={4} />
        ) : (
          <table className="w-full text-left text-[13px] border-collapse">
            <thead>
              <tr className="border-b border-slate-100 bg-slate-50/60 font-semibold text-[12px] uppercase tracking-wider text-slate-600">
                <th className="py-3 px-6">Deck</th>
                <th className="py-3 px-4">Uploaded by</th>
                <th className="py-3 px-4">Status</th>
                <th className="py-3 px-6 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {documents.map((doc) => (
                <tr key={doc.id} className="hover:bg-slate-50/60 transition-colors">
                  <td className="py-4 px-6">
                    <div className="flex items-center gap-3.5 min-w-0">
                      <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-slate-100 text-slate-600">
                        <FileText className="h-4 w-4" />
                      </div>
                      <div className="min-w-0">
                        <h4
                          className="truncate text-[14px] font-medium text-slate-900 max-w-md"
                          title={doc.filename}
                        >
                          {doc.filename}
                        </h4>
                        <p className="text-[12px] text-slate-400 font-normal">
                          {doc.slide_count} slides · {doc.question_count} questions extracted
                          {fmtIngested(doc.uploaded_at) ? ` · Ingested ${fmtIngested(doc.uploaded_at)}` : ''}
                        </p>
                        {isActive(doc) && (
                          <div className="mt-2.5 space-y-1.5 max-w-lg" aria-live="polite">
                            <div className="flex items-center justify-between text-[11.5px]">
                              <span className="font-semibold text-blue-600 flex items-center gap-1.5 truncate">
                                <Loader2 className="h-3 w-3 animate-spin text-blue-600 shrink-0" />
                                <span className="truncate">
                                  {progressById[doc.id]?.step ||
                                    (doc.processing_status === 'PENDING'
                                      ? 'Queued in platform'
                                      : 'Processing presentation...')}
                                </span>
                              </span>
                              <span className="font-bold text-blue-600 tabular-nums ml-2 shrink-0">
                                {progressById[doc.id]?.pct ?? 0}%
                              </span>
                            </div>

                            {/* 6 Clean Steps Bar including Pre-parser */}
                            <div className="grid grid-cols-6 gap-1.5 pt-0.5">
                              {cleanSteps.map((stepName, sIdx) => {
                                const pct = progressById[doc.id]?.pct ?? 0;
                                const stText = progressById[doc.id]?.step ?? '';
                                const activeStage = getActiveStageIndex(pct, stText);
                                const isDone = pct >= 100 || sIdx < activeStage;
                                const isCur = pct < 100 && sIdx === activeStage;
                                return (
                                  <div
                                    key={stepName}
                                    className="space-y-0.5"
                                    title={`${stepName}: ${
                                      isDone ? 'Done' : isCur ? 'In progress' : 'Pending'
                                    }`}
                                  >
                                    <div
                                      className={`h-1.5 rounded-full transition-all duration-300 ${
                                        isDone
                                          ? 'bg-emerald-500'
                                          : isCur
                                          ? 'bg-blue-600 animate-pulse'
                                          : 'bg-slate-200'
                                      }`}
                                    />
                                    <span
                                      className={`block text-[10px] truncate leading-none pt-0.5 ${
                                        isDone
                                          ? 'text-emerald-700 font-medium'
                                          : isCur
                                          ? 'text-blue-600 font-bold'
                                          : 'text-slate-400'
                                      }`}
                                    >
                                      {stepName}
                                    </span>
                                  </div>
                                );
                              })}
                            </div>
                          </div>
                        )}
                      </div>
                    </div>
                  </td>

                  <td className="py-4 px-4 text-[13px] text-slate-600 whitespace-nowrap">
                    {doc.uploaded_by_name || '-'}
                  </td>

                  <td className="py-4 px-4 whitespace-nowrap">
                    <div className="flex items-center gap-1.5 text-[12px]">
                      <span
                        className={`h-2 w-2 rounded-full ${
                          doc.processing_status === 'COMPLETED'
                            ? 'bg-emerald-500'
                            : doc.processing_status === 'HELD'
                            ? 'bg-amber-500'
                            : doc.processing_status === 'FAILED'
                            ? 'bg-red-500'
                            : 'bg-blue-500 animate-pulse'
                        }`}
                      />
                      <span className="text-[12px] font-medium text-slate-600">
                        {doc.processing_status === 'COMPLETED'
                          ? 'Completed'
                          : doc.processing_status === 'HELD'
                          ? 'Held'
                          : doc.processing_status}
                      </span>
                    </div>
                  </td>

                  <td className="py-4 px-6 text-right whitespace-nowrap">
                    <div className="inline-flex items-center gap-3">
                      {doc.processing_status === 'HELD' && (
                        <Link
                          href="/review/decks"
                          className="text-[12px] font-semibold text-amber-800 hover:text-amber-950 hover:underline"
                          title={doc.processing_error || 'Review held deck'}
                        >
                          Review in Decks →
                        </Link>
                      )}
                      {doc.processing_status === 'COMPLETED' && (
                        <button
                          onClick={() => handleViewUploadReport(doc)}
                          className="text-[12px] font-semibold text-blue-600 hover:text-blue-700 hover:underline cursor-pointer"
                          title="See duplicates found and reconciliation numbers for this upload"
                        >
                          View upload report
                        </button>
                      )}

                      <button
                        onClick={() => handleDelete(doc.id)}
                        className="rounded-lg p-1.5 text-slate-400 hover:text-red-600 transition-colors cursor-pointer"
                        title="Delete Document"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </td>
                </tr>
              ))}

              {documents.length === 0 && !loadError && (
                <tr>
                  <td colSpan={4} className="py-10 text-center text-[13px] text-slate-500 font-normal">
                    <div className="flex flex-col items-center">
                      <QTAnim anim="lets-get-started" fallbackPose="fishbowl" height={84} alt="QT ready for your first deck" />
                      <p className="mt-2">No decks yet. Drop your first one above and the quest begins.</p>
                    </div>
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        )}

        {loadError && !loading && (
          <div className="p-4 border-t border-slate-100">
            <LoadErrorBanner title="Could not load your decks." message={loadError} onRetry={retryLoadDocs} />
          </div>
        )}
        {deleteError && (
          <div className="p-4 border-t border-slate-100">
            <LoadErrorBanner title="Something went wrong." message={deleteError} />
          </div>
        )}
      </div>
        </>
      ) : (
        <div className="space-y-6 animate-in fade-in transition-all">
          <SharePointSyncManager showImporter={true} onTransferComplete={handleSharePointTransferComplete} />
        </div>
      )}

      <SlideViewerModal
        isOpen={Boolean(selectedSlide)}
        onClose={() => setSelectedSlide(null)}
        slide={selectedSlide}
      />

      {/* Post-upload duplicate report: one combined dialog, one section per deck in the batch */}
      <UploadReportDialog
        isOpen={showUploadReportDialog}
        onClose={dismissUploadReportDialog}
        sections={Object.values(uploadReports).map((r) => ({ deckTitle: r.deckTitle, report: r.report }))}
      />

      {/* Decks that finished without this tab (SharePoint imports): one combined dialog, one section per deck */}
      <UploadReportDialog
        isOpen={autoReports.length > 0}
        onClose={() => setAutoReports([])}
        sections={autoReports.map((r) => ({ deckTitle: r.deckTitle, report: r.report }))}
      />

      {/* Reopening a past deck's report from "View upload report" in Recent uploads */}
      <UploadReportDialog
        isOpen={Boolean(reopenedReport)}
        onClose={() => setReopenedReport(null)}
        sections={reopenedReport ? [reopenedReport] : []}
      />
    </div>
  );
}
