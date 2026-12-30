'use client';

import { useState } from 'react';
import { api } from '../../lib/api';
import { ArrangePayload } from '../../lib/formatPayloads';
import { HistoricalQuestion } from '../../lib/types';

interface Props {
  questionId: string;
  payload: ArrangePayload;
  /** Question/answer media URLs available on the question so broken Arrange items can be linked to images. */
  availableImages?: string[];
  getImageSrc: (url: string) => string;
  handleImgError: (url: string) => void;
  setPreviewImage: (url: string) => void;
  /** Called with the saved question after the order or items are updated (or cleared). */
  onOrderSaved?: (q: HistoricalQuestion) => void;
  readOnly?: boolean;
}

interface DraftItem {
  label: number;
  text: string;
  value: string;
  image: string;
}

const SOURCE: Record<string, { text: string; cls: string }> = {
  computed: { text: 'computed from the values', cls: 'bg-emerald-50 border-emerald-200 text-emerald-700' },
  human: { text: 'entered by hand', cls: 'bg-indigo-50 border-indigo-200 text-indigo-700' },
  none: { text: 'not recorded', cls: 'bg-rose-50 border-rose-200 text-rose-700' },
};

function makeInitialDraftItems(payload: ArrangePayload): DraftItem[] {
  const sorted = [...payload.items].sort((a, b) => a.label - b.label);
  if (sorted.length > 0) {
    return sorted.map((it) => ({
      label: it.label,
      text: it.text || '',
      value: it.value || '',
      image: it.image || '',
    }));
  }
  return [1, 2, 3, 4].map((label) => ({ label, text: '', value: '', image: '' }));
}

// Arrange the Order: four items carrying the labels the audience writes down (3-1-4-2). When grouped extraction missed
// items or the deck omitted numeric values, a quizmaster can edit the items, pick images, and enter the order here.
export default function ArrangeView({
  questionId,
  payload,
  availableImages = [],
  getImageSrc,
  handleImgError,
  setPreviewImage,
  onOrderSaved,
  readOnly,
}: Props) {
  const items = [...payload.items].sort((a, b) => a.label - b.label);
  const labels = items.map((i) => i.label);
  const byLabel = new Map(items.map((i) => [i.label, i]));
  const order = payload.correct_order || [];
  const source = SOURCE[payload.order_source] || SOURCE.none;
  const hasItems = items.length >= 2;

  const [editing, setEditing] = useState(false);
  const [editingItems, setEditingItems] = useState(false);
  const [draft, setDraft] = useState<number[]>(() => (order.length === labels.length ? order : labels.map(() => 0)));
  const [draftPrompt, setDraftPrompt] = useState(payload.prompt || '');
  const [draftDirection, setDraftDirection] = useState<'asc' | 'desc' | ''>(payload.direction || 'asc');
  const [draftItems, setDraftItems] = useState<DraftItem[]>(() => makeInitialDraftItems(payload));
  const [draftItemOrder, setDraftItemOrder] = useState<number[]>(() =>
    order.length === items.length && items.length > 0 ? order : [1, 2, 3, 4].map(() => 0),
  );
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const draftValid =
    labels.length >= 2
    && draft.length === labels.length
    && new Set(draft).size === labels.length
    && draft.every((d) => labels.includes(d));

  const draftLabels = draftItems.map((i) => i.label);
  const draftItemsValid = draftItems.length >= 2 && draftItems.every((i) => i.text.trim().length > 0);
  const draftItemOrderValid =
    draftLabels.length >= 2
    && draftItemOrder.length === draftLabels.length
    && new Set(draftItemOrder).size === draftLabels.length
    && draftItemOrder.every((d) => draftLabels.includes(d));

  const openItemsEditor = () => {
    const nextItems = makeInitialDraftItems(payload);
    const nextLabels = nextItems.map((i) => i.label);
    setDraftItems(nextItems);
    setDraftPrompt(payload.prompt || '');
    setDraftDirection(payload.direction || 'asc');
    setDraftItemOrder(
      order.length === nextLabels.length ? order : nextLabels.map(() => 0),
    );
    setEditing(false);
    setError(null);
    setEditingItems(true);
  };

  const addDraftItem = () => {
    if (draftItems.length >= 6) return;
    const nextLabel = draftItems.reduce((m, x) => Math.max(m, x.label), 0) + 1;
    setDraftItems((prev) => [...prev, { label: nextLabel, text: '', value: '', image: '' }]);
    setDraftItemOrder((prev) => [...prev, 0]);
  };

  const removeDraftItem = (label: number) => {
    if (draftItems.length <= 2) return;
    const filtered = draftItems.filter((i) => i.label !== label).map((it, idx) => ({ ...it, label: idx + 1 }));
    setDraftItems(filtered);
    setDraftItemOrder(filtered.map(() => 0));
  };

  const save = async (next: number[]) => {
    setSaving(true);
    setError(null);
    try {
      const updated = await api.setArrangeOrder(questionId, next);
      onOrderSaved?.(updated);
      setEditing(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save the order');
    } finally {
      setSaving(false);
    }
  };

  const saveItemsAndOrder = async (withOrder: boolean) => {
    setSaving(true);
    setError(null);
    try {
      const cleanedItems = draftItems.map((it) => ({
        label: it.label,
        text: it.text.trim(),
        value: it.value.trim() || null,
        image: it.image.trim() || null,
      }));
      const nextOrder = withOrder ? draftItemOrder : [];
      const updated = await api.setArrangeOrder(questionId, nextOrder, {
        items: cleanedItems,
        prompt: draftPrompt.trim(),
        direction: draftDirection || null,
      });
      onOrderSaved?.(updated);
      setEditingItems(false);
      setEditing(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save Arrange items');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-2 mt-1" data-testid="arrange-view">
      {payload.prompt && <div className="font-semibold text-[13.5px] text-slate-900 leading-snug">{payload.prompt}</div>}
      <div className="flex flex-wrap items-center gap-1.5 text-[11px] font-semibold">
        {payload.direction && (
          <span className="rounded-full bg-purple-50 border border-purple-200 px-2 py-0.5 text-purple-700">
            {payload.direction === 'desc' ? 'Descending: biggest first' : 'Ascending: smallest / earliest first'}
          </span>
        )}
        <span className="rounded-full bg-slate-100 border border-slate-200 px-2 py-0.5 text-slate-700">
          4 correct +{payload.scoring.all_correct} · 2 correct +{payload.scoring.two_correct} · 1 correct +{payload.scoring.one_correct}
        </span>
        <span className={`rounded-full border px-2 py-0.5 ${source.cls}`} data-testid="order-source">Order: {source.text}</span>
      </div>

      {hasItems ? (
        <ul className="grid grid-cols-2 sm:grid-cols-4 gap-2">
          {items.map((it) => (
            <li key={it.label} className="min-w-0 rounded-lg border border-purple-200 bg-purple-50/50 p-2 text-[12px]">
              <div className="flex items-center gap-2">
                <span className="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-purple-700 text-[13px] font-extrabold text-white">{it.label}</span>
                <span className="min-w-0 break-words [overflow-wrap:anywhere] font-semibold text-slate-900 leading-tight">{it.text}</span>
              </div>
              {it.image && (
                <button type="button" onClick={() => setPreviewImage(it.image as string)} className="mt-1.5 block w-full overflow-hidden rounded border border-purple-200 bg-white cursor-pointer">
                  <img loading="lazy" decoding="async" src={getImageSrc(it.image)} onError={() => handleImgError(it.image as string)} alt={it.text} className="h-14 w-full object-contain" />
                </button>
              )}
              {it.value && <div className="mt-1 break-words [overflow-wrap:anywhere] font-mono text-[11px] text-slate-600">{it.value}</div>}
            </li>
          ))}
        </ul>
      ) : (
        <div className="rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-2 text-[12px] text-amber-900 space-y-2" data-testid="arrange-empty-items">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span>No Arrange items were extracted from this slide layout.</span>
            {!readOnly && !editingItems && (
              <button
                type="button"
                onClick={openItemsEditor}
                className="rounded bg-purple-600 px-2.5 py-1 text-[11.5px] font-semibold text-white hover:bg-purple-700 cursor-pointer"
              >
                Add items & order
              </button>
            )}
          </div>
          {availableImages.length > 0 && !editingItems && (
            <div className="flex flex-wrap gap-1.5">
              {availableImages.slice(0, 6).map((imgUrl, idx) => (
                <button
                  key={imgUrl}
                  type="button"
                  onClick={() => setPreviewImage(imgUrl)}
                  className="overflow-hidden rounded border border-amber-200 bg-white p-0.5 hover:border-purple-400 cursor-pointer"
                  title={`Slide image ${idx + 1} (click to enlarge)`}
                >
                  <img loading="lazy" decoding="async" src={getImageSrc(imgUrl)} onError={() => handleImgError(imgUrl)} alt={`Slide asset ${idx + 1}`} className="h-11 w-16 object-contain" />
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2 text-[12.5px]">
        <span className="font-bold text-purple-700">Correct order:</span>
        {order.length > 0 ? (
          <span className="font-semibold text-slate-900" data-testid="correct-order">
            {order.map((l) => `${l}`).join(' – ')}
            <span className="ml-2 font-normal text-slate-500">
              ({order.map((l) => byLabel.get(l)?.text ?? l).join(' → ')})
            </span>
          </span>
        ) : (
          <span className="font-semibold text-rose-600">not recorded</span>
        )}
        {!editing && !editingItems && !readOnly && hasItems && (
          <button
            type="button"
            onClick={() => {
              setDraft(order.length === labels.length ? order : labels.map(() => 0));
              setError(null);
              setEditing(true);
            }}
            className="rounded border border-purple-300 bg-white px-2 py-0.5 text-[11.5px] font-semibold text-purple-700 hover:bg-purple-50 cursor-pointer"
          >
            {order.length > 0 ? 'Edit order' : 'Enter order'}
          </button>
        )}
        {!editing && !editingItems && !readOnly && hasItems && (
          <button
            type="button"
            onClick={openItemsEditor}
            className="rounded border border-slate-300 bg-white px-2 py-0.5 text-[11.5px] font-semibold text-slate-700 hover:bg-slate-50 cursor-pointer"
          >
            Edit items
          </button>
        )}
      </div>

      {editing && hasItems && (
        <div className="rounded-lg border border-purple-300 bg-white p-2.5 space-y-2" data-testid="order-editor">
          <div className="text-[11.5px] text-slate-600">Pick the item label for each place, first to last.</div>
          <div className="flex flex-wrap gap-2">
            {draft.map((val, idx) => (
              <label key={idx} className="flex items-center gap-1 text-[12px] font-semibold text-slate-700">
                {idx + 1}.
                <select
                  value={val}
                  onChange={(e) => setDraft((d) => d.map((x, i) => (i === idx ? Number(e.target.value) : x)))}
                  className="rounded border border-slate-300 bg-white px-1.5 py-1 text-[12px] cursor-pointer"
                  aria-label={`Place ${idx + 1}`}
                >
                  <option value={0}>–</option>
                  {labels.map((l) => (
                    <option key={l} value={l}>{l} · {byLabel.get(l)?.text}</option>
                  ))}
                </select>
              </label>
            ))}
          </div>
          {error && <div className="text-[11.5px] font-semibold text-rose-600">{error}</div>}
          <div className="flex items-center gap-2 text-[12px]">
            <button type="button" disabled={!draftValid || saving} onClick={() => save(draft)}
              className="rounded bg-purple-600 px-2.5 py-1 font-semibold text-white hover:bg-purple-700 disabled:opacity-40 cursor-pointer">
              {saving ? 'Saving…' : 'Save order'}
            </button>
            {order.length > 0 && (
              <button type="button" disabled={saving} onClick={() => save([])}
                className="rounded border border-rose-200 bg-white px-2 py-1 font-semibold text-rose-600 hover:bg-rose-50 cursor-pointer">
                Clear order
              </button>
            )}
            <button type="button" onClick={() => setEditing(false)} className="rounded px-2 py-1 font-semibold text-slate-500 hover:text-slate-800 cursor-pointer">
              Cancel
            </button>
          </div>
        </div>
      )}

      {editingItems && !readOnly && (
        <div className="rounded-lg border border-purple-300 bg-white p-3 space-y-3" data-testid="items-editor">
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
            <label className="sm:col-span-2 block text-[11.5px] font-semibold text-slate-700">
              Prompt
              <input
                type="text"
                value={draftPrompt}
                onChange={(e) => setDraftPrompt(e.target.value)}
                placeholder="e.g. Countries by GDP per capita in USD (lowest to highest)"
                className="mt-0.5 w-full rounded border border-slate-300 px-2 py-1 text-[12px] font-normal text-slate-900"
              />
            </label>
            <label className="block text-[11.5px] font-semibold text-slate-700">
              Sort direction
              <select
                value={draftDirection}
                onChange={(e) => setDraftDirection(e.target.value as 'asc' | 'desc' | '')}
                className="mt-0.5 w-full rounded border border-slate-300 bg-white px-2 py-1 text-[12px] font-normal text-slate-900 cursor-pointer"
              >
                <option value="asc">Ascending (smallest / earliest first)</option>
                <option value="desc">Descending (biggest / latest first)</option>
              </select>
            </label>
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between text-[11.5px] font-semibold text-slate-700">
              <span>Items (shown on question slide)</span>
              {draftItems.length < 6 && (
                <button type="button" onClick={addDraftItem} className="text-purple-700 hover:underline cursor-pointer">
                  + Add item
                </button>
              )}
            </div>
            {draftItems.map((it) => (
              <div key={it.label} className="flex flex-wrap sm:flex-nowrap items-center gap-2 rounded border border-slate-200 bg-slate-50/70 p-2">
                <span className="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-purple-700 text-[12px] font-extrabold text-white">
                  {it.label}
                </span>
                <input
                  type="text"
                  value={it.text}
                  onChange={(e) => setDraftItems((prev) => prev.map((x) => (x.label === it.label ? { ...x, text: e.target.value } : x)))}
                  placeholder={`Item ${it.label} name (required)`}
                  aria-label={`Item ${it.label} name`}
                  className="min-w-[140px] flex-1 rounded border border-slate-300 bg-white px-2 py-1 text-[12px]"
                />
                <input
                  type="text"
                  value={it.value}
                  onChange={(e) => setDraftItems((prev) => prev.map((x) => (x.label === it.label ? { ...x, value: e.target.value } : x)))}
                  placeholder="Reveal value (optional)"
                  aria-label={`Item ${it.label} value`}
                  className="w-36 rounded border border-slate-300 bg-white px-2 py-1 text-[12px]"
                />
                {availableImages.length > 0 && (
                  <select
                    value={it.image}
                    onChange={(e) => setDraftItems((prev) => prev.map((x) => (x.label === it.label ? { ...x, image: e.target.value } : x)))}
                    aria-label={`Item ${it.label} image`}
                    className="w-32 rounded border border-slate-300 bg-white px-1.5 py-1 text-[11.5px] cursor-pointer"
                  >
                    <option value="">No image</option>
                    {availableImages.map((u, idx) => (
                      <option key={u} value={u}>Image {idx + 1}</option>
                    ))}
                  </select>
                )}
                {it.image && (
                  <button
                    type="button"
                    onClick={() => setPreviewImage(it.image)}
                    className="shrink-0 overflow-hidden rounded border border-slate-300 bg-white cursor-pointer"
                    title="Preview image"
                  >
                    <img src={getImageSrc(it.image)} onError={() => handleImgError(it.image)} alt={it.text || `Item ${it.label}`} className="h-7 w-10 object-contain" />
                  </button>
                )}
                {draftItems.length > 2 && (
                  <button
                    type="button"
                    onClick={() => removeDraftItem(it.label)}
                    className="text-[11px] font-semibold text-rose-600 hover:underline cursor-pointer"
                    title={`Remove item ${it.label}`}
                  >
                    Remove
                  </button>
                )}
              </div>
            ))}
          </div>

          {availableImages.length > 0 && (
            <div className="space-y-1">
              <div className="text-[11px] font-semibold text-slate-500">Available slide images (click to preview):</div>
              <div className="flex flex-wrap gap-1.5">
                {availableImages.map((u, idx) => (
                  <button
                    key={u}
                    type="button"
                    onClick={() => setPreviewImage(u)}
                    className="flex items-center gap-1 rounded border border-slate-200 bg-slate-50 px-1.5 py-0.5 text-[10.5px] text-slate-600 hover:border-purple-300 cursor-pointer"
                  >
                    <img src={getImageSrc(u)} onError={() => handleImgError(u)} alt={`Asset ${idx + 1}`} className="h-7 w-10 object-contain bg-white rounded-xs" />
                    <span>#{idx + 1}</span>
                  </button>
                ))}
              </div>
            </div>
          )}

          <div className="space-y-1.5 pt-1 border-t border-slate-200">
            <div className="text-[11.5px] font-semibold text-slate-700">Correct order (first to last):</div>
            <div className="flex flex-wrap gap-2">
              {draftItemOrder.map((val, idx) => (
                <label key={idx} className="flex items-center gap-1 text-[12px] font-semibold text-slate-700">
                  {idx + 1}.
                  <select
                    value={val}
                    onChange={(e) => setDraftItemOrder((d) => d.map((x, i) => (i === idx ? Number(e.target.value) : x)))}
                    className="rounded border border-slate-300 bg-white px-1.5 py-1 text-[12px] cursor-pointer"
                    aria-label={`Order position ${idx + 1}`}
                  >
                    <option value={0}>–</option>
                    {draftItems.map((it) => (
                      <option key={it.label} value={it.label}>
                        {it.label} · {it.text.trim() || `Item ${it.label}`}
                      </option>
                    ))}
                  </select>
                </label>
              ))}
            </div>
          </div>

          {error && <div className="text-[11.5px] font-semibold text-rose-600">{error}</div>}
          <div className="flex flex-wrap items-center gap-2 text-[12px]">
            <button
              type="button"
              disabled={!draftItemsValid || !draftItemOrderValid || saving}
              onClick={() => saveItemsAndOrder(true)}
              className="rounded bg-purple-600 px-2.5 py-1 font-semibold text-white hover:bg-purple-700 disabled:opacity-40 cursor-pointer"
            >
              {saving ? 'Saving…' : 'Save items & order'}
            </button>
            <button
              type="button"
              disabled={!draftItemsValid || saving}
              onClick={() => saveItemsAndOrder(false)}
              className="rounded border border-purple-300 bg-white px-2.5 py-1 font-semibold text-purple-700 hover:bg-purple-50 disabled:opacity-40 cursor-pointer"
            >
              Save items only
            </button>
            <button
              type="button"
              onClick={() => setEditingItems(false)}
              className="rounded px-2 py-1 font-semibold text-slate-500 hover:text-slate-800 cursor-pointer"
            >
              Cancel
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
