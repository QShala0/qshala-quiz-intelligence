"""Long Visual Connect detection and extraction (lvc.py, slide_roles, format_extractors).

Fixtures mirror the slide structure of the real LVC decks seen in the bank (no deck text: this repo is public):
  * "sets_prompts"   3 sets "SET n +p", an "ANSWER? SET n" prompt after each set, WHAT'S THE THEME?, the theme on the
                     next slide, a reveal alternating "N." with text-less answer pictures; one text-only clue, one
                     clue with five pictures
  * "sets_closing"   5 sets whose header repeats to close the set, a plain ANSWER! asking for the theme, reveal
                     answers as text
  * "four_sets"      4 sets +40/-20 .. +10/0, reveal answers with text, the answer slide repeating "N.", a closing
                     explanation slide, no answer for the last clue
  * "no_sets"        no sets or points, "Theme?", an unnumbered reveal
  * "mini_connects"  hidden reserve round, each clue "N. Connect:" with pictures, "Answers!" + "Theme Answer!" label
"""
from typing import Any, Dict, List, Optional

from backend.app.services.ingestion import lvc
from backend.app.services.ingestion.slide_roles import analyze_deck, noise_media

_md5 = iter(range(10 ** 6))


def _pic(md5: Optional[str] = None) -> Dict[str, Any]:
    m = md5 or f"m{next(_md5)}"
    return {"type": "PICTURE", "media_md5": m, "media_url": f"/media/{m}.png", "media_kind": "image", "name": "Picture",
            "left": 0, "top": 0, "width": 100, "height": 100}


def _slide(n: int, *texts: str, pics: int = 0, pic_md5s: Optional[List[str]] = None, hidden: bool = False) -> Dict[str, Any]:
    shapes = [{"id": i, "type": "TEXT_BOX", "name": f"TextBox {i}", "text": t, "left": 0, "top": i * 10, "width": 10, "height": 5}
              for i, t in enumerate(texts) if t is not None]
    shapes += [_pic(m) for m in (pic_md5s or [None] * pics)]
    return {"slide_number": n, "id": f"s{n}", "title": texts[0] if texts else "", "extracted_text": "\n".join(t for t in texts if t),
            "shapes": shapes, "hidden": hidden}


def deck_sets_prompts() -> List[Dict[str, Any]]:
    s = [_slide(1, "Score card"), _slide(2, "Audience question", "What is a short question here?", pics=1),
         _slide(3, "ANSWER"), _slide(4, "Some answer"),
         _slide(5, "LONG VISUAL CONNECT ROUND 2", pics=1),
         _slide(6, "Round 2 - Long Visual Connect (LVC)", "9 elements spread across 3 sets | Write the theme")]
    n = 7
    clue = 1
    for set_no, pts in ((1, 30), (2, 20), (3, 10)):
        s.append(_slide(n, f"SET {set_no} +{pts}")); n += 1
        for _ in range(3):
            if clue == 6:
                s.append(_slide(n, "6.", "A short text clue with no picture"))
            elif clue == 9:
                s.append(_slide(n, "9.", pic_md5s=[f"c9_{i}" for i in range(5)]))
            else:
                s.append(_slide(n, f"{clue}.", pic_md5s=[f"c{clue}"]))
            n += 1
            clue += 1
        s.append(_slide(n, f"ANSWER?  SET {set_no} +{pts}")); n += 1
    s.append(_slide(n, "WHAT\u2019S THE THEME?")); n += 1
    s.append(_slide(n, "The Theme", pics=1)); n += 1
    for c in range(1, 10):
        s.append(_slide(n, f"{c}.", pic_md5s=[f"c{c}"] if c not in (6, 9) else None, pics=0)); n += 1
        s.append(_slide(n, pic_md5s=[f"a{c}"])); n += 1
    s.append(_slide(n, "AUDIENCE QUESTIONS")); n += 1
    s.append(_slide(n, "Which phrase is shown here?", pics=1)); n += 1
    s.append(_slide(n, "ANSWER")); n += 1
    s.append(_slide(n, "Another answer")); n += 1
    return s


def deck_sets_closing(n_sets: int = 5, per_set: int = 3) -> List[Dict[str, Any]]:
    s = [_slide(1, "6. Connect:", pics=4), _slide(2, "ANSWER!"), _slide(3, "A connect answer", pics=1),
         _slide(4, "ROUND 4: LONG VISUAL CONNECT"), _slide(5, f"{n_sets * per_set} visual elements connected by a theme", "RULES"),
         _slide(6, "WHAT CONNECTS ALL OF THESE IMAGES/CLUES?")]
    n, clue = 7, 1
    ladder = [(40, 20), (30, 15), (20, 10), (10, 5), (5, 0), (5, 0)]
    for set_no in range(1, n_sets + 1):
        p, w = ladder[set_no - 1]
        s.append(_slide(n, f"Set \u2013 {set_no} +{p}/-{w}")); n += 1
        for _ in range(per_set):
            s.append(_slide(n, f"{clue}.", pic_md5s=[f"k{clue}"])); n += 1; clue += 1
        s.append(_slide(n, f"Set \u2013 {set_no} +{p}/-{w}")); n += 1
    s.append(_slide(n, "ANSWER!")); n += 1
    s.append(_slide(n, "Theme\nin\nthe city!")); n += 1
    for c in range(1, clue):
        s.append(_slide(n, f"{c}.", pic_md5s=[f"k{c}"])); n += 1
        s.append(_slide(n, f"Answer {c}")); n += 1
    s.append(_slide(n, "ROUND 5!")); n += 1
    s.append(_slide(n, "1. Identify the company.", pics=1)); n += 1
    s.append(_slide(n, "ANSWER!")); n += 1
    s.append(_slide(n, "A company")); n += 1
    return s


def deck_four_sets() -> List[Dict[str, Any]]:
    s = [_slide(1, "Session intro"), _slide(2, "Long Visual Connect"),
         _slide(3, "Instructions", "12 elements divided across 4 sets connecting to one answer")]
    n, clue = 4, 1
    for set_no, (p, w) in enumerate(((40, 20), (30, 15), (20, 10), (10, 0)), 1):
        s.append(_slide(n, f"Set {set_no} +{p}/-{w}")); n += 1
        for _ in range(3):
            s.append(_slide(n, f"{clue}.", pic_md5s=[f"v{clue}"])); n += 1; clue += 1
    s.append(_slide(n, "What\u2019s the theme?")); n += 1
    s.append(_slide(n, "The real theme", pics=2)); n += 1
    for c in range(1, 13):
        s.append(_slide(n, f"{c}.", pic_md5s=[f"v{c}"])); n += 1
        if c == 12:
            break
        if c == 5:
            s.append(_slide(n, "5.", pic_md5s=[f"va{c}"])); n += 1          # the answer slide repeats the label
        else:
            s.append(_slide(n, f"Name {c} / Inspiration {c}", pic_md5s=[f"va{c}"])); n += 1
    s.append(_slide(n, "A long closing note about where the whole idea came from, written as a paragraph of "
                       "explanation for the room, not an answer to any one clue.")); n += 1
    s.append(_slide(n, "Round of Questions")); n += 1
    s.append(_slide(n, "A follow-up question about something else?", pics=1)); n += 1
    s.append(_slide(n, "Answer")); n += 1
    s.append(_slide(n, "Some material")); n += 1
    return s


def deck_no_sets() -> List[Dict[str, Any]]:
    s = [_slide(1, "Time for a game!"), _slide(2, "One last question for the day! Long Visual Connect"),
         _slide(3, "What connects all of these?", "Simple rules: | 8 images all connected by a theme."),
         _slide(4, "For example \u2013 Connect:", pics=2), _slide(5, "Answer!"), _slide(6, "An example answer", pics=1),
         _slide(7, "Ready?")]
    n = 8
    for c in range(1, 9):
        s.append(_slide(n, f"{c}.", pics=2)); n += 1
    s.append(_slide(n, " |  |  | Theme?")); n += 1
    s.append(_slide(n, "The theme", pics=1)); n += 1
    s.append(_slide(n, " |  |  | Answers")); n += 1
    for c in range(1, 5):
        s.append(_slide(n, pics=2)); n += 1
        s.append(_slide(n, f"Brand {c}", pics=1)); n += 1
    s.append(_slide(n, "That\u2019s it from us!", pics=1)); n += 1
    return s


def deck_mini_connects() -> List[Dict[str, Any]]:
    s = [_slide(1, "A last question", hidden=True), _slide(2, "Long Visual-Connect", hidden=True),
         _slide(3, "What connects all of these?", "Simple rules: | 6 images all connected by a theme.", hidden=True)]
    n = 4
    for c in range(1, 7):
        s.append(_slide(n, f"{c}. Connect:", "a clue part", "another part", pics=2, hidden=True)); n += 1
    s.append(_slide(n, "Answers!", hidden=True)); n += 1
    s.append(_slide(n, "Theme Answer!", hidden=True)); n += 1
    s.append(_slide(n, "The companies!", hidden=True)); n += 1
    for c in range(1, 7):
        s.append(_slide(n, f"{c}. Connect:", "a clue part", "another part", pics=2, hidden=True)); n += 1
        s.append(_slide(n, f"Company {c}", hidden=True)); n += 1
    return s


def _rounds(slides):
    return lvc.lvc_rounds_of_parser_slides(slides)


# ------------------------------------------------------------------------------------------------ detection

def test_sets_with_answer_prompts_and_picture_reveals():
    (r,) = _rounds(deck_sets_prompts())
    assert [c.n for c in r.clues] == list(range(1, 10))
    assert [(s.set_no, s.points) for s in r.sets] == [(1, 30), (2, 20), (3, 10)]
    assert [sum(c.set_no == k for c in r.clues) for k in (1, 2, 3)] == [3, 3, 3]
    assert r.start == 5 and r.theme_prompt_slide is not None and r.theme_answer_slide == r.theme_prompt_slide + 1
    assert all(c.answer_slide is not None for c in r.clues)          # picture-only reveal answers still pair
    assert r.stated_count == 9 and not r.reasons
    assert "TITLE" in r.signals and "SETS" in r.signals


def test_closing_set_headers_and_plain_answer_marker():
    (r,) = _rounds(deck_sets_closing())
    assert len(r.clues) == 15 and len(r.sets) == 5
    assert [(s.points, s.wrong) for s in r.sets][:2] == [(40, 20), (30, 15)]
    assert all(c.answer_slide is not None for c in r.clues)
    assert r.end < 7 + 5 * 5 + 2 + 30 + 1                            # stops before "ROUND 5!"


def test_clue_and_set_counts_are_derived_not_fixed():
    for n_sets, per in ((2, 3), (3, 4), (5, 3)):                     # 6, 12, 15 clues
        (r,) = _rounds(deck_sets_closing(n_sets, per))
        assert len(r.clues) == n_sets * per and len(r.sets) == n_sets
        assert {sum(c.set_no == s.set_no for c in r.clues) for s in r.sets} == {per}


def test_four_sets_closing_note_and_missing_last_answer():
    (r,) = _rounds(deck_four_sets())
    assert len(r.clues) == 12 and [(s.points, s.wrong) for s in r.sets][-1] == (10, 0)
    assert r.clues[4].answer_slide is not None                       # "5." repeated on the answer slide
    assert r.clues[11].answer_slide is None                          # the deck has none for the last clue
    slides = deck_four_sets()
    note = next(s["slide_number"] for s in slides if (s["extracted_text"] or "").startswith("A long closing note"))
    assert note in r.reveal_slides and r.end == note                  # the closing note stays with the round


def test_no_sets_unnumbered_reveal_is_absorbed_but_not_paired():
    (r,) = _rounds(deck_no_sets())
    assert len(r.clues) == 8 and not r.sets
    assert "THEME_PROMPT" in r.signals
    assert all(c.answer_slide is None for c in r.clues)
    assert any("not paired" in x for x in r.reasons)
    slides = deck_no_sets()
    assert r.end == max(s["slide_number"] for s in slides) - 1        # up to, not including, "That's it from us!"
    assert r.start == 2                                              # the worked example sits inside the round


def test_mini_connect_clues_hyphenated_title_and_theme_answer_label():
    (r,) = _rounds(deck_mini_connects())
    assert len(r.clues) == 6 and "TITLE" in r.signals and "NUMBERED_REVEAL" in r.signals
    slides = {s["slide_number"]: s for s in deck_mini_connects()}
    assert slides[r.theme_answer_slide]["extracted_text"] == "The companies!"
    assert all(c.answer_slide is not None for c in r.clues)


def test_agenda_slide_and_title_alone_are_not_rounds():
    agenda = [_slide(1, "Family Quiz!"), _slide(2, "About the Quiz", "4 Rounds. | 1 Long visual connect"),
              _slide(3, "Round 1 : Potpourri"), _slide(4, "1.", "A first question in this round?"),
              _slide(5, "Answer!"), _slide(6, "An opera house"), _slide(7, "2.", "A second question here?"),
              _slide(8, "Answer!"), _slide(9, "A streaming company"), _slide(10, "3. Connect:", pics=4),
              _slide(11, "Answer!"), _slide(12, "A cricketer")]
    assert _rounds(agenda) == []
    title_only = [_slide(1, "Long Visual Connect")] + [_slide(i + 2, f"{i + 1}.", pics=1) for i in range(6)] + \
                 [_slide(9, "Feedback time")]
    assert _rounds(title_only) == []                                 # numbered slides + a title: not enough


def test_stored_slide_view_matches_parser_view():
    rows = [(s["slide_number"], s["title"], s["extracted_text"], bool(s["shapes"] and any(x["type"] == "PICTURE" for x in s["shapes"])))
            for s in deck_sets_closing()]
    stored = lvc.find_lvc_rounds(lvc.view_of_stored_slide(*r) for r in rows)
    parsed = _rounds(deck_sets_closing())
    assert [(r.start, r.end, len(r.clues)) for r in stored] == [(r.start, r.end, len(r.clues)) for r in parsed]


# ------------------------------------------------------------------------------------------------ deck analysis + media

def test_repeated_clue_pictures_inside_a_round_are_not_furniture():
    slides = deck_four_sets()
    logo = "deck_logo"
    for s in slides[:3] + slides[-4:]:
        s["shapes"].append(_pic(logo))
    noise = noise_media(slides)
    assert "v1" not in noise                                         # clue picture: clue slide + reveal (+ answer)
    assert logo in noise                                             # a logo on many ordinary slides still is


def test_analyze_deck_makes_one_unit_per_round():
    slides = deck_sets_prompts()
    a = analyze_deck(slides)
    lvc_units = [u for u in a.units if u.lvc is not None]
    assert len(lvc_units) == 1
    u = lvc_units[0]
    r = u.lvc
    covered = set(u.content_slides) | {u.answer_slide} | set(u.extra_answer_slides)
    for other in a.units:
        if other is not u:
            assert not (set(other.content_slides) & covered)          # no slide of the round leaks into another unit
    assert u.answer_slide == r.theme_answer_slide


def test_round_header_slide_still_opens_the_round():
    a = analyze_deck(deck_sets_closing())
    u = next(u for u in a.units if u.lvc is not None)
    assert u.round_name is not None or u.round_number is not None


# ------------------------------------------------------------------------------------------------ extraction

def _extract(slides):
    from types import SimpleNamespace
    from backend.app.services.ingestion.format_extractors import Ctx, detect_format, extract_lvc, with_shapes
    a = analyze_deck(slides)
    u = next(u for u in a.units if u.lvc is not None)
    by_no = {s["slide_number"]: with_shapes(s) for s in slides}
    extractor = SimpleNamespace(_strip_data_uris=lambda t: t, _parse_question_and_options=lambda t: (t, []),
                                _parse_answer_and_explanation=lambda t: (t, ""))
    ctx = Ctx(u, by_no, a, extractor)
    return detect_format(ctx), extract_lvc(ctx)


def test_detect_format_puts_lvc_above_connect():
    fmt, _ = _extract(deck_sets_closing())                          # its round name contains "CONNECT"
    assert fmt == "LVC"


def test_payload_shape_theme_sets_points_and_answers():
    _, d = _extract(deck_sets_closing())
    p = d["format_payload"]
    assert p["type"] == "LVC" and p["theme_answer"] == "Theme in the city!"
    assert p["clue_count"] == 15 and p["set_count"] == 5 and p["stated_clue_count"] == 15
    assert [s["points"] for s in p["sets"]] == [40, 30, 20, 10, 5]
    first = p["sets"][0]["clues"][0]
    assert set(first) >= {"n", "images", "text", "answer"} and first["answer"] == "Answer 1" and first["images"]
    assert d["answer"] == "Theme in the city!" and d["question_format"] == "LVC"
    assert isinstance(p["extraction"], dict)


def test_text_only_clue_and_multi_picture_clue():
    _, d = _extract(deck_sets_prompts())
    clues = {c["n"]: c for s in d["format_payload"]["sets"] for c in s["clues"]}
    assert clues[6]["text"] and not clues[6]["images"]
    assert len(clues[9]["images"]) == 5
    assert all(c["answer_images"] for c in clues.values())           # picture-only reveal answers


# ------------------------------------------------------------------------------------------------ export

def _payload(n_sets=3, per=3):
    sets, k = [], 1
    for s in range(1, n_sets + 1):
        clues = []
        for _ in range(per):
            clues.append({"n": k, "images": [f"/m/c{k}.png"], "text": "a text clue" if k == 2 else "",
                          "answer": f"Answer {k}" if k % 2 else "", "answer_images": [f"/m/a{k}.png"]})
            k += 1
        sets.append({"set_no": s, "points": 40 - 10 * (s - 1), "wrong": 20 - 5 * (s - 1), "clues": clues})
    return {"type": "LVC", "theme_answer": "The theme", "sets": sets, "rules_text": "Rules of the round",
            "clue_count": k - 1, "set_count": n_sets, "extraction": {"confidence": 0.9, "needs_review": False,
                                                                       "route": "accept", "reasons": []}}


def _export(payload, tmp_path):
    from PIL import Image
    from pptx import Presentation
    from backend.app.services.export import format_slides
    files = {}

    def resolve(u):
        p = tmp_path / (u.strip("/").replace("/", "_"))
        if not p.exists():
            Image.new("RGB", (120, 90), (30, 90, 160)).save(p)
        files[u] = p
        return p

    prs = Presentation()
    blank = prs.slide_layouts[6]
    ok = format_slides.add_format_question(prs, blank, payload=payload, question_text="q", answer=payload["theme_answer"],
                                           explanation="", options=None, meta={}, idx=4, resolve=resolve)
    return ok, prs


def test_lvc_is_an_export_format_and_its_tokens_follow_slide_order():
    from backend.app.services.export import format_slides
    p = _payload()
    assert format_slides.export_format_of(p) == "LVC"
    blob, urls = format_slides.build_blob("LVC", p, "q", "The theme", "", None, {})
    clue_imgs = [c["images"][0] for st in p["sets"] for c in st["clues"]]
    ans_imgs = [c["answer_images"][0] for st in p["sets"] for c in st["clues"]]
    assert urls == clue_imgs + ans_imgs                               # all clue pictures first, then the reveal answers
    assert format_slides.parse_blob(blob)["format"] == "LVC"


def test_exported_round_is_found_again_by_the_detector(tmp_path):
    ok, prs = _export(_payload(), tmp_path)
    assert ok
    views = []
    for i, s in enumerate(prs.slides, 1):
        texts = [sh.text_frame.text for sh in s.shapes if sh.has_text_frame and sh.text_frame.text.strip()]
        views.append(lvc.SlideView(i, "\n".join(texts), any(sh.shape_type == 13 for sh in s.shapes)))
    (r,) = lvc.find_lvc_rounds(views)
    assert len(r.clues) == 9 and [(st.points, st.wrong) for st in r.sets] == [(40, 20), (30, 15), (20, 10)]
    assert views[r.theme_answer_slide - 1].text == "The theme"
    notes = prs.slides[r.theme_answer_slide - 1].notes_slide.notes_text_frame.text
    assert notes.startswith("QSHALA-FORMAT v1")                       # restore_from_export reads it back
    # the answer never appears before the theme answer slide
    assert not any("Answer 1" in v.text for v in views[:r.theme_answer_slide - 1])
