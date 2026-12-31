// Shapes of `format_payload` as written by format-aware ingestion (backend/app/services/ingestion/format_extractors.py),
// plus small helpers the question views share. Rows ingested before that existed carry older payloads
// (Connect "elements", 3 Clue "points", Arrange "key"); the guards below say whether a payload is the new shape,
// so the old rendering stays as the fallback.

export type FormatName =
  | 'STANDARD_QA' | 'LIST_IT' | 'IMAGE_REVEAL' | 'CONNECT' | 'THREE_CLUE' | 'ARRANGE_ORDER' | 'MCQ' | 'LVC';

export interface ExtractionInfo {
  confidence: number;
  needs_review: boolean;
  route: 'accept' | 'vision' | 'review' | string;
  reasons: string[];
  reviewed?: boolean;
}

interface PayloadBase {
  type: string;
  round_name?: string | null;
  round_number?: number | null;
  team?: number | null;
  extraction?: ExtractionInfo;
}

export interface ListItPayload extends PayloadBase {
  type: 'LIST_IT';
  prompt: string;
  timer_seconds: number | null;
  max_picks: number;
  scoring: { per_correct: number | null };
  options: { text: string; correct: boolean | null }[];
}

export type RevealPosition = 'top-left' | 'top-right' | 'bottom-left' | 'bottom-right';

export interface ImageRevealPayload extends PayloadBase {
  type: 'IMAGE_REVEAL';
  prompt: string;
  full_image: string | null;
  timer_seconds: number | null;
  reveal_steps: { step: number; cover: string | null; position: RevealPosition | string; correct?: number | null; wrong?: number | null }[];
  answer: string;
}

export interface ConnectPayload extends PayloadBase {
  type: 'CONNECT';
  items: { order: number; image: string }[];
  text_hint: string | null;
  item_labels: string[];
  scoring: { correct: number | null; wrong: number | null };
  answer: string;
}

export interface ThreeCluePayload extends PayloadBase {
  type: 'THREE_CLUE';
  clues: { step: number; text: string; correct: number | null; wrong: number | null; images: string[] }[];
  scoring_ladder_ok: boolean;
  points_missing?: boolean;
  answer: string;
}


export interface ArrangeItem {
  label: number;
  text: string;
  value: string | null;
  value_num: number | null;
  image: string | null;
}

export interface ArrangePayload extends PayloadBase {
  type: 'ARRANGE_ORDER';
  prompt: string;
  direction: 'asc' | 'desc' | null;
  timer_seconds: number | null;
  scoring: { all_correct: number; two_correct: number; one_correct: number };
  items: ArrangeItem[];
  correct_order: number[];
  order_source: 'computed' | 'human' | 'none';
}

export interface McqPayload extends PayloadBase {
  type: 'MCQ';
  prompt: string;
  options: { letter: string; text: string }[];
  correct_letter: string | null;
  letters_inferred: boolean;
  star: boolean;
}

// Long Visual Connect: one row per round. Sets of numbered clues (pictures and/or text), each clue with its own reveal
// answer when the deck reveals them, and one theme answer. Clue and set counts vary (backend lvc.py derives them).
export interface LvcClue {
  n: number;
  images: string[];
  text: string;
  answer: string;
  answer_images?: string[];
}

export interface LvcSet {
  set_no: number;
  points: number | null;
  wrong?: number | null;
  clues: LvcClue[];
}

export interface LvcPayload extends PayloadBase {
  type: 'LVC';
  theme_answer: string;
  sets: LvcSet[];
  rules_text?: string | null;
  clue_count?: number;
  set_count?: number;
  stated_clue_count?: number | null;
  per_clue_answers?: LvcClueAnswers | null;
}

// Per-clue answer coverage of an LVC round. Same thresholds as backend lvc.per_clue_answers (keep in sync); the stored
// payload carries it from ingestion, older rows derive it here. NONE = theme only, still a usable round.
export type LvcClueAnswers = 'TEXT' | 'MOSTLY_TEXT' | 'PICTURE_ONLY' | 'NONE';
export function lvcClueAnswers(p: LvcPayload): LvcClueAnswers | null {
  if (p.per_clue_answers) return p.per_clue_answers;
  const clues = p.sets.flatMap((st) => st.clues);
  if (clues.length === 0) return null;
  const text = clues.filter((c) => (c.answer || '').trim()).length;
  const pic = clues.filter((c) => !(c.answer || '').trim() && (c.answer_images || []).length > 0).length;
  if (text === clues.length) return 'TEXT';
  if (text >= clues.length / 2) return 'MOSTLY_TEXT';
  if (pic >= clues.length / 2) return 'PICTURE_ONLY';
  return 'NONE';
}

const LVC_SET_PREFIX_RE =
  /^\W*(?:answer\s*\?\s*)?set\s*[-\u2013\u2014:]?\s*\d{1,2}(?:\s*\+\s*\d+(?:\s*\/\s*[-\u2013\u2212]?\s*\d+)?)?(?=\s|$|[:.\-\u2013\u2014])[:.\-\u2013\u2014\s]*/i;

/** Remove glitching "SET 1" / "Set - 2 +30/-15" header text from an LVC clue and tidy tab spacing. Display only. */
export function cleanLvcClueText(raw: string | null | undefined): string {
  if (!raw) return '';
  const cleanedLines: string[] = [];
  for (const rawLine of raw.replace(/\r\n?/g, '\n').split('\n')) {
    const line = rawLine.replace(/\t+/g, ' \u00b7 ').replace(/ {2,}/g, ' ').trim();
    if (!line) continue;
    const stripped = line.replace(LVC_SET_PREFIX_RE, '').trim();
    if (stripped) cleanedLines.push(stripped);
  }
  return cleanedLines.join('\n');
}

export interface LvcClueParts {
  kind: 'lines' | 'bullets';
  items: string[];
}

/** Organize cleaned LVC clue text into scannable lines or bullets (splitting multi-part "/" or long ";" lists). */
export function formatLvcClueParts(raw: string | null | undefined): LvcClueParts {
  const cleaned = cleanLvcClueText(raw);
  if (!cleaned) return { kind: 'lines', items: [] };
  const lines = cleaned.split('\n').map((l) => l.trim()).filter(Boolean);
  if (lines.length === 1) {
    const single = lines[0];
    const slashParts = single.split(/\s+\/\s+/).map((p) => p.trim()).filter(Boolean);
    if (slashParts.length >= 3) return { kind: 'bullets', items: slashParts };
    if (single.length > 140) {
      const semiParts = single.split(/;\s+/).map((p) => p.trim()).filter(Boolean);
      if (semiParts.length >= 3) return { kind: 'bullets', items: semiParts };
    }
  }
  return { kind: 'lines', items: lines };
}

function obj(p: unknown): Record<string, unknown> | null {
  return p && typeof p === 'object' && !Array.isArray(p) ? (p as Record<string, unknown>) : null;
}

const hasArr = (p: unknown, k: string): boolean => {
  const v = obj(p)?.[k];
  return Array.isArray(v) && v.length > 0;
};

export const isListIt = (p: unknown): p is ListItPayload =>
  Boolean(extractionOf(p)) && obj(p)?.type === 'LIST_IT' && hasArr(p, 'options');
export const isImageReveal = (p: unknown): p is ImageRevealPayload =>
  Boolean(extractionOf(p)) && obj(p)?.type === 'IMAGE_REVEAL' && hasArr(p, 'reveal_steps');
export const isConnect = (p: unknown): p is ConnectPayload =>
  Boolean(extractionOf(p)) && obj(p)?.type === 'CONNECT' && hasArr(p, 'items');
export const isThreeClue = (p: unknown): p is ThreeCluePayload => {
  const o = obj(p);
  return Boolean(extractionOf(p)) && canonicalFormat(String(o?.type)) === 'THREE_CLUE' && hasArr(p, 'clues') && 'scoring_ladder_ok' in (o ?? {});
};
export const isArrange = (p: unknown): p is ArrangePayload => {
  const o = obj(p);
  return Boolean(extractionOf(p)) && o?.type === 'ARRANGE_ORDER' && hasArr(p, 'items') && 'correct_order' in (o ?? {});
};
export const isMcq = (p: unknown): p is McqPayload =>
  Boolean(extractionOf(p)) && obj(p)?.type === 'MCQ' && hasArr(p, 'options');
// Same rule as backend canonical_gate: an LVC payload needs at least one set holding clues.
export const isLvc = (p: unknown): p is LvcPayload => {
  const sets = obj(p)?.sets;
  return Boolean(extractionOf(p)) && obj(p)?.type === 'LVC' && Array.isArray(sets)
    && sets.some((st) => Array.isArray(obj(st)?.clues) && (obj(st)?.clues as unknown[]).length > 0);
};

const ownLetterRe = (letter: string) => new RegExp(`^\\s*\\(?${letter}[.):]\\s+`);

/** An option's text without a leading copy of its own letter ("A. Assam" under pill A shows "Assam"). Display only. */
export function mcqOptionText(o: { letter: string; text: string }): string {
  if (!o.letter || !/^[A-Za-z]$/.test(o.letter)) return o.text;
  const stripped = o.text.replace(ownLetterRe(o.letter), '');
  return stripped.trim() ? stripped : o.text;
}

/** The footer note for letters added by position, or null when it would be wrong: the option texts carry their own
 *  letters, or there are no options. The range follows the real option count ("A–B" for two options). */
export function mcqInferredNote(p: Pick<McqPayload, 'options' | 'letters_inferred'>): string | null {
  if (!p.letters_inferred || p.options.length === 0) return null;
  if (p.options.some((o) => /^[A-Za-z]$/.test(o.letter) && ownLetterRe(o.letter).test(o.text))) return null;
  const first = p.options[0].letter;
  const last = p.options[p.options.length - 1].letter;
  const range = p.options.length === 1 ? first : `${first}\u2013${last}`;
  return `The deck prints no letters; ${range} follow the order on the slide.`;
}

/** Does this payload have a structured (format-aware) view? */
export function hasStructuredView(payload: unknown): boolean {
  return isListIt(payload) || isImageReveal(payload) || isConnect(payload) || isThreeClue(payload)
    || isArrange(payload) || isMcq(payload) || isLvc(payload);
}

export function extractionOf(payload: unknown): ExtractionInfo | null {
  const ex = obj(payload)?.extraction;
  return ex && typeof ex === 'object' ? (ex as ExtractionInfo) : null;
}

export interface FormatStyle { label: string; chip: string }

const STYLES: Record<string, FormatStyle> = {
  LIST_IT: { label: 'List It', chip: 'bg-emerald-100 border-emerald-200 text-emerald-700' },
  IMAGE_REVEAL: { label: 'Image Reveal', chip: 'bg-sky-100 border-sky-200 text-sky-700' },
  CONNECT: { label: 'Connect', chip: 'bg-blue-100 border-blue-200 text-blue-700' },
  CONNECT_4: { label: 'Connect', chip: 'bg-blue-100 border-blue-200 text-blue-700' },
  THREE_CLUE: { label: '3 Clue', chip: 'bg-amber-100 border-amber-200 text-amber-700' },
  ARRANGE_ORDER: { label: 'Arrange', chip: 'bg-purple-100 border-purple-200 text-purple-700' },
  MCQ: { label: 'MCQ', chip: 'bg-teal-100 border-teal-200 text-teal-700' },
  LVC: { label: 'Long Visual Connect', chip: 'bg-indigo-100 border-indigo-200 text-indigo-700' },
  VIDEO_CLUE: { label: 'Text + Video', chip: 'bg-purple-50 border-purple-200 text-purple-700' },
  AUDIO: { label: 'Text + Audio', chip: 'bg-emerald-50 border-emerald-200 text-emerald-700' },
  AUDIO_CLUE: { label: 'Text + Audio', chip: 'bg-emerald-50 border-emerald-200 text-emerald-700' },
  VISUAL_CLUE: { label: 'Text + Image', chip: 'bg-slate-100 border-slate-200 text-slate-700' },
};

/** Rows saved before the rename still carry the old name of the 3 Clue format. */
export const canonicalFormat = (fmt: string): string => (fmt === 'STEPPED_CLUE' ? 'THREE_CLUE' : fmt);

export function formatStyle(fmt: string | null | undefined): FormatStyle {
  return (fmt && STYLES[canonicalFormat(fmt)]) || { label: 'Direct QA', chip: 'bg-slate-100 border-slate-200 text-slate-700' };
}

export const FORMAT_FILTER_OPTIONS: { value: string; label: string }[] = [
  { value: 'LIST_IT', label: 'List It' },
  { value: 'IMAGE_REVEAL', label: 'Image Reveal' },
  { value: 'CONNECT', label: 'Connect' },
  { value: 'THREE_CLUE', label: '3 Clue' },
  { value: 'ARRANGE_ORDER', label: 'Arrange the Order' },
  { value: 'MCQ', label: 'Multiple Choice' },
  { value: 'LVC', label: 'Long Visual Connect' },
  { value: 'VISUAL_CLUE', label: 'Text + Image' },
  { value: 'VIDEO_CLUE', label: 'Text + Video' },
  { value: 'AUDIO', label: 'Text + Audio' },
  { value: 'STANDARD_QA', label: 'Direct Question & Answer' },
];

// Rounds are not formats: a buzzer or potpourri question can be a picture, a 3 Clue, multiple choice and so on.
export const ROUND_OPTIONS: { value: string; label: string; chip: string }[] = [
  { value: 'BUZZER', label: 'Buzzer', chip: 'bg-rose-50 border-rose-200 text-rose-700' },
  { value: 'POTPOURRI', label: 'Potpourri', chip: 'bg-orange-50 border-orange-200 text-orange-700' },
];

const PLAY_MODES: Record<string, string> = {
  BUZZER: 'Buzzer', DIRECTED: 'Directed', PASS: 'Pass', AUDIENCE: 'Audience', TIEBREAK: 'Tie-break',
  ALL_ON_SCREEN: 'All on screen', BUFFER: 'Buffer',
};

export function playModeLabel(mode: string | null | undefined, team?: number | null): string | null {
  if (!mode) return null;
  const base = PLAY_MODES[mode] || mode;
  return mode === 'DIRECTED' && team ? `${base} · Team ${team}` : base;
}

export function confidenceTone(c: number): string {
  if (c >= 0.9) return 'bg-emerald-50 border-emerald-200 text-emerald-700';
  if (c >= 0.7) return 'bg-amber-50 border-amber-200 text-amber-700';
  return 'bg-rose-50 border-rose-200 text-rose-700';
}

/** "+20 / -15" from a correct / wrong pair (wrong is stored negative; 0 stays "0"). */
export function ladderText(correct: number | null | undefined, wrong: number | null | undefined): string {
  if (correct == null) return '';
  const w = wrong == null ? 0 : wrong;
  return `+${correct} / ${w === 0 ? '0' : w < 0 ? `−${Math.abs(w)}` : `+${w}`}`;
}
