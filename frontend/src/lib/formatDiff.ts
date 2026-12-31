// What the duplicate review dialog compares for the format-specific part of a question (3 clue, arrange the order,
// list it, connect, image reveal), read from the stored `format_payload`. MCQ is not here: its options are the question's
// flat options list, which the dialog already compares. Kept apart from React so it can be tested.
import { diffText, optionKey, type DiffSegment } from './textDiff';
import {
  isArrange, isConnect, isImageReveal, isListIt, isThreeClue, ladderText,
} from './formatPayloads';

export interface FormatRow {
  /** Rows with the same key on both sides are the same part of the question (clue 2, item 3, the hint ...). */
  key: string;
  label: string;
  text: string;
  /** List It only: this option is one of the correct ones, or one of the wrong ones. */
  tag?: 'correct' | 'wrong' | null;
  /** Small facts shown beside the row, e.g. the points of a clue. */
  note?: string;
  images: string[];
}

export interface FormatSummary {
  kind: string;
  title: string;
  rows: FormatRow[];
  /** Options of a List It question have no fixed place, so they are matched by their text, not by position. */
  matchByText: boolean;
}

const pics = (...urls: (string | null | undefined)[]): string[] => urls.filter((u): u is string => Boolean(u));

export function summarizeFormat(payload: unknown): FormatSummary | null {
  if (isThreeClue(payload)) {
    return {
      kind: 'THREE_CLUE', title: '3 Clue', matchByText: false,
      rows: payload.clues.map((c) => ({
        key: `clue-${c.step}`, label: `Clue ${c.step}`, text: c.text || '', note: ladderText(c.correct, c.wrong) || undefined,
        images: pics(...(c.images || [])),
      })),
    };
  }
  if (isArrange(payload)) {
    const items = [...payload.items].sort((a, b) => a.label - b.label);
    const rows: FormatRow[] = items.map((it) => ({
      key: `item-${it.label}`, label: `Item ${it.label}`, text: [it.text, it.value && it.value !== it.text ? `(${it.value})` : ''].filter(Boolean).join(' '),
      images: pics(it.image),
    }));
    if ((payload.correct_order || []).length > 0) {
      rows.push({ key: 'order', label: 'Correct order', text: payload.correct_order.join(' – '), images: [] });
    }
    if (payload.direction) {
      rows.push({ key: 'direction', label: 'Direction', text: payload.direction === 'desc' ? 'biggest first' : 'smallest / earliest first', images: [] });
    }
    return { kind: 'ARRANGE_ORDER', title: 'Arrange the Order', rows, matchByText: false };
  }
  if (isListIt(payload)) {
    return {
      kind: 'LIST_IT', title: 'List It', matchByText: true,
      rows: payload.options.map((o, i) => ({
        key: `opt-${optionKey(o.text) || i}`, label: '', text: o.text, tag: o.correct === true ? 'correct' : o.correct === false ? 'wrong' : null, images: [],
      })),
    };
  }
  if (isConnect(payload)) {
    const rows: FormatRow[] = [];
    if (payload.text_hint) rows.push({ key: 'hint', label: 'Hint', text: payload.text_hint, images: [] });
    for (const it of payload.items) rows.push({ key: `pic-${it.order}`, label: `Picture ${it.order}`, text: '', images: pics(it.image) });
    if ((payload.item_labels || []).length > 0) {
      rows.push({ key: 'labels', label: 'Speaker notes', text: payload.item_labels.join(' · '), images: [] });
    }
    return { kind: 'CONNECT', title: 'Connect', rows, matchByText: false };
  }
  if (isImageReveal(payload)) {
    const rows: FormatRow[] = [];
    if (payload.full_image) rows.push({ key: 'full', label: 'Full picture', text: '', images: pics(payload.full_image) });
    for (const s of payload.reveal_steps) {
      rows.push({ key: `step-${s.step}`, label: `Reveal ${s.step}`, text: String(s.position || ''), images: pics(s.cover) });
    }
    return { kind: 'IMAGE_REVEAL', title: 'Image Reveal', rows, matchByText: false };
  }
  return null;
}

/** Every picture the format section shows itself, so the general media strip does not show them a second time. */
export function formatImages(summary: FormatSummary | null): string[] {
  return summary ? summary.rows.flatMap((r) => r.images) : [];
}

export type RowStatus = 'same' | 'changed' | 'only-here';

export interface FormatRowDiff extends FormatRow {
  segments: DiffSegment[];
  status: RowStatus;
}

export interface FormatDiff {
  a: FormatRowDiff[];
  b: FormatRowDiff[];
  identical: boolean;
  /** Rows that are changed or missing from the other side, counted on both sides. */
  differing: number;
}

const plain = (text: string, changed: boolean): DiffSegment[] => (text ? [{ text, changed }] : []);

export function diffFormat(a: FormatSummary | null, b: FormatSummary | null): FormatDiff {
  const sameKind = Boolean(a && b && a.kind === b.kind);
  const bByKey = new Map((b?.rows ?? []).map((r) => [r.key, r]));
  const aByKey = new Map((a?.rows ?? []).map((r) => [r.key, r]));

  const side = (rows: FormatRow[], other: Map<string, FormatRow>, first: boolean): FormatRowDiff[] =>
    rows.map((r) => {
      const o = sameKind ? other.get(r.key) : undefined;
      if (!o) return { ...r, segments: plain(r.text, true), status: 'only-here' as const };
      const d = diffText(first ? r.text : o.text, first ? o.text : r.text);
      const segments = first ? d.a : d.b;
      const changed = !d.identical || (r.tag ?? null) !== (o.tag ?? null) || (r.note ?? '') !== (o.note ?? '');
      return { ...r, segments: segments.length ? segments : plain(r.text, false), status: changed ? ('changed' as const) : ('same' as const) };
    });

  const ra = side(a?.rows ?? [], bByKey, true);
  const rb = side(b?.rows ?? [], aByKey, false);
  const differing = ra.filter((r) => r.status !== 'same').length + rb.filter((r) => r.status === 'only-here').length;
  return { a: ra, b: rb, identical: (!a && !b) || (sameKind && differing === 0), differing };
}
