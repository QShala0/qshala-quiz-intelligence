import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { DeckView } from '../../../lib/heldDecks';
import type { HeldDeckCandidate, HeldDeckItem } from '../../../lib/types';
import HeldDeckCard from '../HeldDeckCard';

const deck = (over: Partial<HeldDeckItem> = {}): HeldDeckItem => ({
  id: 'd1', filename: 'pitch.pptx', source_sha256: 's', quarantine_r2_key: 'quarantine/s/pitch.pptx', parser_version: 'p',
  gate_version: 'g', reason_code: 'NEAR_ZERO_YIELD', reason_text: '1 question extracted from 14 slides', slide_count: 14,
  candidate_count: 1, status: 'held', held_at: '2027-01-02T10:00:00Z',
  reasons: [{ code: 'NEAR_ZERO_YIELD', text: '', facts: { found: 1, slides: 14, minimum: 3, from_slides: 12 } }], ...over,
});
const cand = (i: number, over: Partial<HeldDeckCandidate> = {}): HeldDeckCandidate => ({
  id: `c${i}`, held_deck_id: 'd1', position: i, slide_range: `Slide ${i + 1}`, question_text: `Question text ${i + 1}?`,
  answer_text: `Answer ${i + 1}`, fault_codes: [], salvageable: true, ...over,
});

function render(d: HeldDeckItem, cands: HeldDeckCandidate[] | null | undefined, view: DeckView = 'held', isAdmin = true) {
  const html = renderToStaticMarkup(
    <HeldDeckCard
      deck={d} view={view} detail={cands ? { ...d, candidates: cands } : (cands as null | undefined)} isAdmin={isAdmin}
      busy={false} picked={false} onPick={() => {}} onAction={() => {}} onRetry={() => {}}
    />,
  );
  return { html, text: html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ') };
}
const button = (html: string, label: string) => html.match(new RegExp(`<(?:button|a)[^>]*>${label}`))?.[0];

describe('held deck card', () => {
  it('explains the hold in words, with the numbers, the code and the next step', () => {
    const { text } = render(deck(), [cand(0)]);
    expect(text).toContain('Almost no questions were found: 1 question from 14 slides.');
    expect(text).toContain('At least 3 in a deck of 12 slides or more');
    expect(text).toContain('2 short');
    expect(text).toContain('NEAR_ZERO_YIELD');
    expect(text).toContain('What it usually means');
    expect(text).toContain('What to do');
  });

  it('shows the questions without a click and can be collapsed', () => {
    const { html, text } = render(deck({ candidate_count: 2 }), [cand(0), cand(1)]);
    expect(text).toContain('Question text 1?');
    expect(text).toContain('Question text 2?');
    expect(html).toContain('aria-expanded="true"');
    expect(text).toContain('Collapse');
  });

  it('says the slide count once in the header', () => {
    const header = render(deck(), [cand(0)]).html.split('</header>')[0];
    expect(header.match(/14 slides/g)).toHaveLength(1);
  });

  it('ticks everything that can be salvaged and never an unanswered question', () => {
    const { html, text } = render(deck({ candidate_count: 3 }), [cand(0), cand(1), cand(2, { answer_text: '', salvageable: false })]);
    expect(text).toContain('Keep 2 questions');
    expect(text).toContain('Select all');
    const third = html.match(/<input[^>]*aria-label="Question 3"[^>]*>/)![0];
    expect(third).toContain('disabled');
    expect(third).not.toContain('checked');
  });

  it('has one action group, each with a line of help, and Remove apart from it', () => {
    const { html, text } = render(deck(), [cand(0)]);
    for (const label of ['Admit deck', 'Keep 1 question', 'Try again', 'Defer', 'Download', 'Remove deck']) expect(button(html, label)).toBeTruthy();
    expect(text).toContain('Import only the ticked ones, to check later in Needs Review.');
    expect(text).toContain('Nothing enters the bank. The file is kept.');
    expect(html.match(/aria-label="Actions"/g)).toHaveLength(1);
  });

  it('cannot admit or salvage a deck with nothing stored', () => {
    const { html, text } = render(deck({ candidate_count: 0, reason_code: 'SECRET_IN_DECK',
      reasons: [{ code: 'SECRET_IN_DECK', text: '', facts: { slides_with_login: ['9'] } }] }), undefined);
    expect(text).toContain('written on slide 9');
    expect(button(html, 'Admit deck')).toContain('disabled');
    expect(button(html, 'Keep 0 questions')).toContain('disabled');
    expect(text).not.toContain('Loading questions');
  });

  it('locks every decision for someone who is not an admin', () => {
    const { html } = render(deck(), [cand(0)], 'held', false);
    for (const label of ['Admit deck', 'Keep 1 question', 'Try again', 'Defer', 'Remove deck']) expect(button(html, label)).toContain('disabled');
    expect(button(html, 'Download')).not.toContain('disabled');
  });

  it('shows why a deck is deferred and what the last re-run found', () => {
    const { text } = render(deck({ status: 'deferred', resolution: 'LVC not readable yet', resolved_by: 'asha', resolved_at: '2027-01-02T10:00:00Z',
      last_rerun: { at: '2027-01-02T11:00:00Z', parser_version: 'p', passes_gate: true, now_clean: 1, still_failing: 0, newly_held: 0, newly_found: 5, changed_unmatched: 0 } }),
      [cand(0)], 'deferred');
    expect(text).toContain('by asha: LVC not readable yet');
    expect(text).toContain('Would pass now: 6 questions read cleanly, 0 with a problem, 5 new.');
  });

  it('says whether a discarded deck can come back, and offers no decisions', () => {
    const kept = render(deck({ status: 'resolved_deleted' }), [cand(0)], 'discarded');
    expect(kept.text).toContain('You can bring it back');
    expect(button(kept.html, 'Admit deck')).toBeUndefined();
    expect(render(deck({ status: 'resolved_deleted', quarantine_r2_key: null }), [cand(0)], 'discarded').text).toContain('We have no copy of the file');
  });

  it('offers a retry when the questions could not be loaded', () => {
    expect(render(deck(), null).text).toContain('Try again');
  });
});
