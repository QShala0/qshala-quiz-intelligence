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
import re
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


# ------------------------------------------------------------------------------------------------ verified fixture
# The owner's verified slide map of a real 9-clue round (title at 60, theme answer at 78, reveal 79-96), with neutral
# text: this repo is public. Answer slides in the reveal carry a picture and NO text (the deck's alt text is an
# image-search caption). Run through the same classifier + extractor as an upload.

def deck_verified_9_clue_round() -> List[Dict[str, Any]]:
    s: List[Dict[str, Any]] = []
    n = 1
    while n < 58:                                                     # ordinary question / ANSWER / answer triples
        s.append(_slide(n, f"Q{n}. An ordinary question about topic {n}?", pics=1)); n += 1
        s.append(_slide(n, "ANSWER")); n += 1
        s.append(_slide(n, f"Ordinary answer {n}")); n += 1
    while n < 60:
        s.append(_slide(n, "SCORES!" if n == 58 else "")); n += 1
    s.append(_slide(60, "LONG VISUAL CONNECT\nROUND 2", pics=1))
    s.append(_slide(61, "Round 2 - Long Visual Connect", "9 elements spread across 3 sets\nWrite the overall theme on the "
                        "sheet of paper\nDo not shout"))
    layout = {62: ("SET 1 +30",), 66: ("ANSWER?", "SET 1 +30"), 67: ("SET 2 +20",), 71: ("ANSWER?", "SET 2 +20"),
              72: ("SET 3 +10",), 76: ("ANSWER?", "SET 3 +10"), 77: ("WHAT\u2019S THE THEME?",), 78: ("Theme word",)}
    clue_slide = {63: 1, 64: 2, 65: 3, 68: 4, 69: 5, 70: 6, 73: 7, 74: 8, 75: 9}
    for k in range(62, 79):
        if k in layout:
            s.append(_slide(k, *layout[k]))
        elif clue_slide[k] == 6:
            s.append(_slide(k, "6.", "A text-only clue with no picture."))
        elif clue_slide[k] == 9:
            s.append(_slide(k, "9.", pic_md5s=[f"rebus{i}" for i in range(5)]))
        else:
            s.append(_slide(k, f"{clue_slide[k]}.", pic_md5s=[f"clue{clue_slide[k]}"]))
    k = 79
    for c in range(1, 10):                                            # reveal: clue again, then a text-less answer picture
        if c == 6:
            s.append(_slide(k, "6.", "A text-only clue with no picture."))
        elif c == 9:
            s.append(_slide(k, "9.", pic_md5s=[f"rebus{i}" for i in range(5)]))
        else:
            s.append(_slide(k, f"{c}.", pic_md5s=[f"clue{c}"]))
        ans = _slide(k + 1, pic_md5s=[f"answer{c}"])
        ans["shapes"][-1]["alt_text"] = f"An image-search caption about answer {c}"
        s.append(ans)
        k += 2
    s.append(_slide(97, "AUDIENCE QUESTIONS"))
    s.append(_slide(98, "Which phrase is shown here?", pics=1))
    s.append(_slide(99, "ANSWER"))
    s.append(_slide(100, "A phrase"))
    return s


def _upload_extract(slides):
    from backend.app.services.ingestion.question_extractor import QuestionExtractor
    from backend.app.services.ingestion.slide_classifier import SlideClassifier
    for sl, t in zip(slides, SlideClassifier().classify_deck(slides)):
        sl["slide_type"] = t
    return QuestionExtractor().extract_from_slides(slides, doc_title="fixture", doc_year=None)


def test_verified_round_detection_matches_the_slide_map():
    (r,) = _rounds(deck_verified_9_clue_round())
    assert (r.start, r.end) == (60, 96)
    assert [(st.set_no, st.points) for st in r.sets] == [(1, 30), (2, 20), (3, 10)]
    assert [c.slide for c in r.clues] == [63, 64, 65, 68, 69, 70, 73, 74, 75]
    assert [c.answer_slide for c in r.clues] == [80, 82, 84, 86, 88, 90, 92, 94, 96]
    assert (r.theme_prompt_slide, r.theme_answer_slide) == (77, 78)
    assert r.stated_count == 9 and not r.reasons


def test_verified_round_is_one_question_through_the_upload_path():
    qs = _upload_extract(deck_verified_9_clue_round())
    lvc_rows = [q for q in qs if q.get("question_format") == "LVC"]
    assert len(lvc_rows) == 1                                         # reason 4: 37 slides, ONE question
    q = lvc_rows[0]
    assert q["source_slide_range"] == "Slide 60-96" and q["answer"] == "Theme word"
    for other in qs:                                                  # reason 1: the ANSWER? prompts pair with nothing
        if other is q:
            continue
        nums = [int(x) for x in re.findall(r"\d+", other["source_slide_range"])]
        assert nums[-1] < 60 or nums[0] > 96, other["source_slide_range"]
    p = q["format_payload"]
    assert [(st["set_no"], st["points"], len(st["clues"])) for st in p["sets"]] == [(1, 30, 3), (2, 20, 3), (3, 10, 3)]
    clues = {c["n"]: c for st in p["sets"] for c in st["clues"]}
    assert all(clues[n]["images"] for n in (1, 2, 3, 4, 5, 7, 8))    # reason 3: a bare "1." is a clue, not junk
    assert clues[6]["text"] and not clues[6]["images"]                # text-only clue
    assert len(clues[9]["images"]) == 5                               # the five-picture rebus
    for n, c in clues.items():                                        # reason 2: picture-only reveal answers
        assert c["answer"] == "" and c["answer_images"], n
        assert c["answer_alt_text"].startswith("An image-search caption"), n   # evidence, never the answer



def test_long_table_clue_and_set_by_set_reveal():
    # rules slide naming the round, 3 sets of 3 numbered clues (one is a long table), "THEME?", the theme, then
    # "ANSWERS" with the answers laid out set by set
    s = [_slide(1, "Session 5"), _slide(2, "Topic: something"),
         _slide(3, "Long Visual Connect", "9 elements divided into sets of 3 each | Find the common theme or connection")]
    n, c = 4, 1
    for set_no, (p, w) in enumerate(((30, 15), (20, 10), (10, 0)), 1):
        s.append(_slide(n, f"Set {set_no}", f"+{p}/-{w}")); n += 1
        for _ in range(3):
            body = (" | ".join(f"Row {i} of a long table" for i in range(40))) if c == 8 else f"A text clue number {c}"
            s.append(_slide(n, f"{c}.", body, pics=1)); n += 1; c += 1
    s.append(_slide(n, "THEME?")); n += 1
    s.append(_slide(n, "The theme", pics=1)); n += 1
    s.append(_slide(n, "ANSWERS")); n += 1
    a = 1
    for set_no, (p, w) in enumerate(((30, 15), (20, 10), (10, 0)), 1):
        s.append(_slide(n, f"Set {set_no}", f"+{p}/-{w}")); n += 1
        for _ in range(3):
            s.append(_slide(n, f"Answer {a}", pics=1)); n += 1; a += 1
    s.append(_slide(n, "Team Presentations")); n += 1
    (r,) = _rounds(s)
    table = next(x["slide_number"] for x in s if "long table" in (x["extracted_text"] or ""))
    assert len(r.clues) == 9 and r.clues[7].slide == table           # the 700-character table clue is clue 8
    assert all(x.answer_slide is not None for x in r.clues) and not r.reasons
    by_no = {x["slide_number"]: x for x in s}
    assert [by_no[x.answer_slide]["extracted_text"] for x in r.clues] == [f"Answer {i}" for i in range(1, 10)]
    assert r.end == n - 2                                              # stops before "Team Presentations"


def test_clue_text_strips_set_headers_normalizes_tabs_and_keeps_shape_breaks():
    s = [
        _slide(1, "Long Visual Connect"),
        _slide(2, "Set 1 +30/-15"),
        _slide(3, "1.", "SET 1", pics=1),
        _slide(4, "2.", "SET 2\nHimalayas\t\tParliament House", pics=2),
        _slide(5, "3.", "Electrical Grids by Regen Energy", "A problem with complex grids.", pics=1),
        _slide(6, "4.", "Set of three elements in nature", pics=1),
        _slide(7, "What\u2019s the theme?"),
        _slide(8, "The Theme"),
        _slide(9, "1.", pics=1), _slide(10, "Answer 1"),
        _slide(11, "2.", pics=2), _slide(12, "SET 2 Answer 2"),
        _slide(13, "3.", pics=1), _slide(14, "Answer 3"),
        _slide(15, "4.", pics=1), _slide(16, "Answer 4"),
    ]
    qs = _upload_extract(s)
    lvc_rows = [q for q in qs if q.get("question_format") == "LVC"]
    assert len(lvc_rows) == 1
    clues = {c["n"]: c for st in lvc_rows[0]["format_payload"]["sets"] for c in st["clues"]}
    assert clues[1]["text"] == ""
    assert clues[2]["text"] == "Himalayas \u00b7 Parliament House"
    assert clues[2]["answer"] == "Answer 2"
    assert clues[3]["text"] == "Electrical Grids by Regen Energy\nA problem with complex grids."
    assert clues[4]["text"] == "Set of three elements in nature"
    assert "\n" not in lvc_rows[0]["question_text"]
