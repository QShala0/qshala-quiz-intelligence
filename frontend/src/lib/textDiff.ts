// Word-level comparison for the duplicate review dialog: which words of two near-identical questions differ, so a quiz
// master does not have to read both in full to spot the change.

export interface DiffSegment {
  text: string;
  changed: boolean;
}

export interface TextDiff {
  a: DiffSegment[];
  b: DiffSegment[];
  identical: boolean;
  /** Words that differ, counting each side separately (a replaced word counts twice). */
  changedWords: number;
}

// Past this many words per side the table below gets large; such text is shown without highlighting.
const MAX_WORDS = 1500;

const EDGE_PUNCTUATION = /^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu;

/** The comparison key of a word: case and surrounding punctuation do not make two words different. */
export function wordKey(word: string): string {
  const key = word.toLowerCase().replace(EDGE_PUNCTUATION, '');
  return key || word.toLowerCase();
}

function tokens(text: string): string[] {
  return text.match(/\s+|\S+/g) ?? [];
}

const isSpace = (t: string) => /^\s+$/.test(t);

/** For each word of `a` and `b`: true when it is not part of the longest common run of words. */
function changedFlags(a: string[], b: string[]): [boolean[], boolean[]] {
  const n = a.length;
  const m = b.length;
  const ka = a.map(wordKey);
  const kb = b.map(wordKey);
  const width = m + 1;
  const table = new Uint16Array((n + 1) * width);
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      table[i * width + j] = ka[i] === kb[j]
        ? table[(i + 1) * width + j + 1] + 1
        : Math.max(table[(i + 1) * width + j], table[i * width + j + 1]);
    }
  }
  const ca = new Array<boolean>(n).fill(true);
  const cb = new Array<boolean>(m).fill(true);
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (ka[i] === kb[j]) {
      ca[i] = false;
      cb[j] = false;
      i++;
      j++;
    } else if (table[(i + 1) * width + j] >= table[i * width + j + 1]) {
      i++;
    } else {
      j++;
    }
  }
  return [ca, cb];
}

/** Rebuilds the original text as segments; a space between two changed words is changed too, so a phrase highlights as one. */
function segments(toks: string[], wordChanged: boolean[]): DiffSegment[] {
  const flags: boolean[] = [];
  let w = 0;
  toks.forEach((t) => flags.push(isSpace(t) ? false : wordChanged[w++]));
  const out: DiffSegment[] = [];
  toks.forEach((t, k) => {
    let changed = flags[k];
    if (isSpace(t)) {
      const before = k > 0 ? flags[k - 1] : false;                       // neighbours of a space are always words
      const after = k + 1 < toks.length ? flags[k + 1] : false;
      changed = before && after;
    }
    const last = out[out.length - 1];
    if (last && last.changed === changed) last.text += t;
    else out.push({ text: t, changed });
  });
  return out;
}

export function diffText(a: string | null | undefined, b: string | null | undefined): TextDiff {
  const ta = tokens(a ?? '');
  const tb = tokens(b ?? '');
  const wa = ta.filter((t) => !isSpace(t));
  const wb = tb.filter((t) => !isSpace(t));
  if (wa.length > MAX_WORDS || wb.length > MAX_WORDS) {
    const same = wa.map(wordKey).join(' ') === wb.map(wordKey).join(' ');
    return { a: [{ text: a ?? '', changed: false }], b: [{ text: b ?? '', changed: false }], identical: same, changedWords: 0 };
  }
  const [ca, cb] = changedFlags(wa, wb);
  const changedWords = ca.filter(Boolean).length + cb.filter(Boolean).length;
  return {
    a: segments(ta, ca),
    b: segments(tb, cb),
    identical: changedWords === 0,
    changedWords,
  };
}

// --- answer options ---------------------------------------------------------------------------------------------------

export type OptionStatus = 'same' | 'changed' | 'only-here';

export interface OptionDiff {
  text: string;
  segments: DiffSegment[];
  status: OptionStatus;
}

export interface OptionsDiff {
  a: OptionDiff[];
  b: OptionDiff[];
  identical: boolean;
}

/** "A. Saving", "(b) Saving" and "Saving" are the same option. */
export function optionKey(option: string): string {
  return wordKey(option.replace(/^\s*\(?[A-Ha-h][.):]\s+/, ''));
}

/** Compares two answer-option lists regardless of their order: equal options match, the rest are paired in order. */
export function diffOptions(a: string[] | null | undefined, b: string[] | null | undefined): OptionsDiff {
  const la = (a ?? []).filter((o) => o && o.trim());
  const lb = (b ?? []).filter((o) => o && o.trim());
  const usedB = new Set<number>();
  const matchOfA = new Map<number, number>();
  la.forEach((oa, i) => {
    const k = optionKey(oa);
    const j = lb.findIndex((ob, jj) => !usedB.has(jj) && optionKey(ob) === k);
    if (j >= 0) {
      usedB.add(j);
      matchOfA.set(i, j);
    }
  });
  const leftoverA = la.map((_, i) => i).filter((i) => !matchOfA.has(i));
  const leftoverB = lb.map((_, j) => j).filter((j) => !usedB.has(j));
  const pairs = new Map<number, number>();
  leftoverA.forEach((i, n) => {
    if (n < leftoverB.length) pairs.set(i, leftoverB[n]);
  });
  const pairedB = new Map<number, number>();
  pairs.forEach((j, i) => pairedB.set(j, i));

  const outA: OptionDiff[] = la.map((text, i) => {
    if (matchOfA.has(i)) return { text, segments: [{ text, changed: false }], status: 'same' as const };
    if (pairs.has(i)) return { text, segments: diffText(text, lb[pairs.get(i)!]).a, status: 'changed' as const };
    return { text, segments: [{ text, changed: true }], status: 'only-here' as const };
  });
  const matchOfB = new Map<number, number>();
  matchOfA.forEach((j, i) => matchOfB.set(j, i));
  const outB: OptionDiff[] = lb.map((text, j) => {
    if (matchOfB.has(j)) return { text, segments: [{ text, changed: false }], status: 'same' as const };
    if (pairedB.has(j)) return { text, segments: diffText(la[pairedB.get(j)!], text).b, status: 'changed' as const };
    return { text, segments: [{ text, changed: true }], status: 'only-here' as const };
  });
  return {
    a: outA,
    b: outB,
    identical: outA.every((o) => o.status === 'same') && outB.every((o) => o.status === 'same'),
  };
}

/** True when `option` is the correct answer: the same words, or the answer is just the option's letter. */
export function optionIsAnswer(option: string, answer: string | null | undefined): boolean {
  if (!answer || !answer.trim()) return false;
  if (optionKey(option) === optionKey(answer)) return true;
  const letter = option.match(/^\s*\(?([A-Ha-h])[.):]\s+/)?.[1]?.toLowerCase();
  return Boolean(letter) && /^\(?[A-Ha-h][.):]?$/.test(answer.trim()) && answer.trim().replace(/[^A-Za-z]/g, '').toLowerCase() === letter;
}
