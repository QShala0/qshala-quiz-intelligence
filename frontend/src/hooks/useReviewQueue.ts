import { useEffect, useRef, useState } from 'react';
import { useToast } from '../components/ui';
import { api } from '../lib/api';
import { canAccept, groupForReview, rowAfter } from '../lib/reviewGroups';
import { HistoricalQuestion } from '../lib/types';

export const UNDO_MS = 8000;
const TODAY_KEY = 'qshala_review_cleared';

type Kind = 'accept' | 'remove';
interface Pending { kind: Kind; ids: string[]; label: string }

const today = () => new Date().toLocaleDateString('en-CA');

function readCleared(): number {
  try {
    const saved = JSON.parse(localStorage.getItem(TODAY_KEY) ?? 'null');
    return saved?.day === today() ? Number(saved.count) || 0 : 0;
  } catch {
    return 0;
  }
}

/**
 * Working through Needs Review: groups, the current row, keys, skip and undo.
 *
 * Undo works by waiting: an action hides the row at once and is sent after UNDO_MS, or as soon as the next action starts
 * or the page is left. If the tab is closed first, nothing was sent and the question is simply still in the queue.
 */
export function useReviewQueue({ enabled, keysOff, questions, onCleared, onOpenSlide }: {
  enabled: boolean;
  keysOff: boolean;
  questions: HistoricalQuestion[];
  onCleared: (ids: string[]) => void;
  onOpenSlide: (q: HistoricalQuestion) => void;
}) {
  const toast = useToast();
  const [hidden, setHidden] = useState<ReadonlySet<string>>(new Set());
  const [skipped, setSkipped] = useState<string[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [pending, setPending] = useState<Pending | null>(null);
  const [cleared, setCleared] = useState(0);
  const waiting = useRef<Pending | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  const groups = enabled ? groupForReview(questions.filter((q) => !hidden.has(q.id)), skipped) : [];
  const rows = groups.flatMap((g) => g.questions);
  const order = rows.map((q) => q.id);
  const currentId = selectedId && order.includes(selectedId) ? selectedId : order[0] ?? null;

  const show = (ids: string[]) =>
    setHidden((prev) => {
      const next = new Set(prev);
      ids.forEach((id) => next.delete(id));
      return next;
    });

  const send = async ({ kind, ids }: Pending) => {
    const done: string[] = [];
    const failed: string[] = [];
    let message = '';
    for (const id of ids) {
      try {
        await (kind === 'accept' ? api.acceptReview(id) : api.deleteQuestionFromBank(id));
        done.push(id);
      } catch (err) {
        failed.push(id);
        message = err instanceof Error ? err.message : 'Unknown error';
      }
    }
    if (done.length) {
      const count = readCleared() + done.length;
      try {
        localStorage.setItem(TODAY_KEY, JSON.stringify({ day: today(), count }));
      } catch {
        // private window: the count just starts again
      }
      setCleared(count);
      onCleared(done);
    }
    if (failed.length) {
      show(failed);
      toast.error(`${failed.length} ${failed.length === 1 ? 'question was' : 'questions were'} not saved and ${failed.length === 1 ? 'is' : 'are'} back in the list: ${message}`);
    }
  };

  const flush = () => {
    clearTimeout(timer.current);
    const action = waiting.current;
    waiting.current = null;
    setPending(null);
    if (action) void send(action);
  };

  const start = (kind: Kind, ids: string[], label: string) => {
    if (ids.length === 0) return;
    flush();
    setSelectedId(rowAfter(order, ids));
    setHidden((prev) => new Set([...prev, ...ids]));
    const action = { kind, ids, label };
    waiting.current = action;
    setPending(action);
    timer.current = setTimeout(flush, UNDO_MS);
  };

  const undo = () => {
    const action = waiting.current;
    if (!action) return;
    clearTimeout(timer.current);
    waiting.current = null;
    setPending(null);
    show(action.ids);
    setSelectedId(action.ids[0]);
  };

  const accept = (ids: string[]) => {
    const ok = rows.filter((q) => ids.includes(q.id) && canAccept(q)).map((q) => q.id);
    if (ok.length === 0) toast.info('Add the missing answer first, then accept it.');
    else start('accept', ok, ok.length === 1 ? 'Question accepted' : `${ok.length} questions accepted`);
  };
  const remove = (id: string) => start('remove', [id], 'Question removed');
  const skip = (id: string) => {
    setSelectedId(rowAfter(order, [id]));
    setSkipped((prev) => [...prev.filter((x) => x !== id), id]);
  };

  const leave = useRef(flush);
  useEffect(() => {
    leave.current = flush;
  });
  useEffect(() => () => leave.current(), []);

  useEffect(() => {
    const id = setTimeout(() => setCleared(readCleared()), 0);
    return () => clearTimeout(id);
  }, []);

  useEffect(() => {
    if (!enabled || keysOff) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey || e.defaultPrevented) return;
      const target = e.target as HTMLElement | null;
      if (target?.closest('input, textarea, select, [contenteditable="true"], [role="dialog"]')) return;
      const key = e.key.toLowerCase();
      if (key === 'u') undo();
      if (!currentId) return;
      const at = order.indexOf(currentId);
      if (key === 'j' || key === 'k') {
        const next = order[at + (key === 'j' ? 1 : -1)];
        if (!next) return;
        setSelectedId(next);
        document.getElementById(`review-${next}`)?.scrollIntoView({ block: 'center' });
      } else if (e.repeat) {
        return;                                    // holding a key must not clear the list
      } else if (key === 'a') accept([currentId]);
      else if (key === 'x') remove(currentId);
      else if (key === 's') skip(currentId);
      else if (key === 'o') {
        const q = rows[at];
        if (q) onOpenSlide(q);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });

  return { groups, currentId, select: setSelectedId, accept, remove, skip, undo, pending, cleared };
}
