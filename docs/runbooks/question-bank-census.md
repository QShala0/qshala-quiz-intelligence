# Runbook: Question Bank anomaly census (read-only)

**Who runs it:** Antigravity, on the owner's Windows machine, with the owner present for one step (step 2).
**Time:** about 15 minutes.
**What it changes:** nothing. No data, no repo files, no commits, no branches, no PRs.

## Goal

The owner sees how many questions in the production Question Bank (Neon Postgres) have each kind of problem, so the
problems can be ranked and fixed in the right order. At the end the owner has:

1. A table: each anomaly type, how many rows, % of the bank, the 3 decks with the most.
2. The 10 worst decks.
3. 3 examples per anomaly type.
4. A false-alarm estimate for the checks most likely to be wrong.
5. Which repair scripts were already applied to production.
6. Whether the database login can write, and whether a read-only role exists.

The three things the owner complains about most map to these groups:

| Owner's words | Codes |
|---|---|
| Wrong format or broken layout | F1-F9 |
| Duplicates and junk rows | D1-D7 |
| Wrong or missing answers | A1-A5 |
| Other (search, topics, media) | O1-O4 |

## Hard rules (read first, follow always)

1. **Read-only.** Run only the script in this document. It uses SELECT and SHOW only. Never run UPDATE, INSERT, DELETE or
   ALTER. Never run any `backend\scripts` script, with or without `--apply`.
2. **Never print, log, echo, paste or commit the database URL** or any password. Never open or search `.env` files, Secret
   Manager, GCP, Neon or Vercel settings for it. The owner sets it in the terminal (step 2). If it is missing, STOP and ask.
3. **Output lives outside the repo**, in `%USERPROFILE%\qshala-census\`. Never copy the script or its output into the repo:
   the repo is public and the output contains deck titles and question text.
4. **Report only in chat to the owner.** Never paste results into GitHub, PRs or issues.
5. **Retry at most twice.** On the same error twice, STOP and report the exact error text, with any URL or password removed.
6. **Do not change the script.** Run it exactly as written. If it fails, report the failure; do not rewrite it.
7. **Stop after the report.** Do not start fixing anything. Fixes are planned and approved separately.

## Step 1: Prepare

1.1 Open PowerShell in the repo root (the folder that contains `backend\` and `frontend\`).

1.2 Check the repo state without changing it:

```powershell
git fetch origin
git status
```

If `git status` shows local changes, leave them alone. Do not stash, reset or commit; this task does not depend on them.

1.3 Find the Python environment. Run both lines and use whichever returns `True` as `<PY>` in every later command:

```powershell
Test-Path .\.venv\Scripts\python.exe
Test-Path .\venv\Scripts\python.exe
```

If neither is `True`, STOP and tell the owner.

1.4 Check the libraries:

```powershell
& <PY> -c "import sqlalchemy, psycopg2; print('ok', sqlalchemy.__version__)"
```

- Prints `ok ...`: continue.
- `psycopg2` missing: run `& <PY> -c "import psycopg; print('ok psycopg3')"`. If that prints ok, remember **psycopg3** for
  step 3.3. If both are missing, STOP and report. Do not install packages without the owner's OK.

1.5 Create the output folder:

```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\qshala-census" | Out-Null
```

## Step 2: The owner sets the database URL (the owner does this, not you)

2.1 Say to the owner exactly this, then wait for "done":

> Please run this in the PowerShell window I'm using, with your Neon connection string between the quotes. Don't paste
> the string in chat:
> `$env:DATABASE_URL = '<your Neon connection string>'`
> Tell me "done" when it's set.

2.2 Check it is set **without printing it**:

```powershell
if ($env:DATABASE_URL) { 'DATABASE_URL is set (length ' + $env:DATABASE_URL.Length + ')' } else { 'NOT SET' }
```

If it says `NOT SET`, go back to 2.1.

## Step 3: Save and run the census script

3.1 Save the code block below **exactly** as `%USERPROFILE%\qshala-census\census.py` (UTF-8). Change nothing.

3.2 What the script does:

- It refuses to run unless the database is Postgres, and the session is read-only.
- It reads every question, but never the embedding vector, only whether one exists.
- It applies the checks F1 to O4 and counts the results.
- It saves `census_<date>.md` and `census_<date>.json` in `%USERPROFILE%\qshala-census\`.

```python
"""Read-only census of Question Bank anomalies on the production database.

Never writes. Never prints the connection URL. Never reads the embedding column (only whether it is empty).
Output: <home>/qshala-census/census_<date>.md and .json (outside the repo; never commit them).
"""
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, text

CANON = {"STANDARD_QA", "CONNECT", "LIST_IT", "IMAGE_REVEAL", "STEPPED_CLUE", "ARRANGE_ORDER", "MCQ"}
PICTURE_FORMATS = {"CONNECT", "IMAGE_REVEAL"}

try:  # the repo's own rule, so the census and the app agree on what a format/round label is
    from backend.app.services.tagging.qshala_rules import is_format_or_round_label
except Exception:  # fallback if the import fails on this machine
    _W = ("clue", "connect", "list it", "arrange", "round", "reveal", "portfolio", "buzzer", "mcq", "rapid", "format")
    def is_format_or_round_label(label):
        low = (label or "").strip().lower()
        return (not low) or low in {"topic", "topics", "direct", "general"} or any(w in low for w in _W)

CLASSES = [
    # code, group, description
    ("F1", "Format", "question_format is not a canonical value (CONNECT_4 counts here)"),
    ("F2", "Format", "Structured format but format_payload is missing"),
    ("F3", "Format", "format_payload present but has no 'extraction' dict (every renderer ignores it)"),
    ("F4", "Format", "format_payload type does not match question_format"),
    ("F5", "Format", "Picture format (CONNECT / IMAGE_REVEAL) with no pictures at all"),
    ("F6", "Format", "STEPPED_CLUE with fewer than 3 clues"),
    ("F7", "Format", "CONNECT payload with no items"),
    ("F8", "Format", "ARRANGE_ORDER with no correct order"),
    ("F9", "Format", "MCQ with fewer than 2 options"),
    ("D1", "Duplicates/junk", "Marked POSSIBLE_DUPLICATE (waiting for review)"),
    ("D2", "Duplicates/junk", "Exact duplicate: same question text + answer as an earlier row (extra copies only)"),
    ("D3", "Duplicates/junk", "Question text shorter than 15 characters"),
    ("D4", "Duplicates/junk", "Question text contains a ____ blank"),
    ("D5", "Duplicates/junk", "Question text has a 'Points' or 'Round' line"),
    ("D6", "Duplicates/junk", "options is an empty list on a non-MCQ row"),
    ("D7", "Duplicates/junk", "Question text is empty"),
    ("A1", "Answers", "Answer is empty"),
    ("A2", "Answers", "Answer looks like a placeholder (a lone number, 'Slide N', 'Answer', 'TBD', '-', '?')"),
    ("A3", "Answers", "Answer starts with an option letter like 'A.' or '(b)'"),
    ("A4", "Answers", "Answer appears word-for-word inside the question text"),
    ("A5", "Answers", "Answer longer than 200 characters (probably merged slide text)"),
    ("O1", "Other", "format_needs_review is true"),
    ("O2", "Other", "No embedding (invisible to smart search and the quiz builder)"),
    ("O3", "Other", "Topic is a format or round label (e.g. 'THREE CLUES')"),
    ("O4", "Other", "Question mentions a picture/video but has no picture or video"),
]

PLACEHOLDER = re.compile(r"^\s*(\d{1,2}|slide\s*\d+|answer|ans|tbd|n/?a|-+|\?+|\.+)\s*$", re.I)
LETTER_PREFIX = re.compile(r"^\s*\(?[a-d][\.\)]\s+", re.I)
BLANK = re.compile(r"_{3,}")
POINTS_ROUND = re.compile(r"(?im)^\s*(points?|round)\b")
MENTIONS_MEDIA = re.compile(r"\b(this|these|the following|given|above|below)\s+(picture|image|photo|photograph|video|clip|logo|visual)s?\b", re.I)


def j(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except Exception:
            return None
    return v


def norm(s):
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", (s or "").lower())).strip()


def lst(v):
    v = j(v)
    return v if isinstance(v, list) else []


def payload_images(p):
    if not isinstance(p, dict):
        return []
    out = []
    for it in p.get("items") or []:
        if isinstance(it, dict) and it.get("image"):
            out.append(it["image"])
    for c in p.get("clues") or []:
        if isinstance(c, dict):
            out += [x for x in (c.get("images") or []) if x]
    if p.get("full_image"):
        out.append(p["full_image"])
    return out


def classify(r):
    hits = []
    fmt = (r["question_format"] or "").strip()
    p = j(r["format_payload"])
    qt = r["question_text"] or ""
    ans = r["answer"] or ""
    opts = j(r["options"])
    pics = lst(r["question_images"]) + lst(r["image_refs"]) + lst(r["answer_images"]) + payload_images(p)
    vids = lst(r["question_videos"]) + lst(r["video_refs"])

    if fmt not in CANON:
        hits.append("F1")
    canon_fmt = "CONNECT" if fmt == "CONNECT_4" else fmt
    if canon_fmt not in ("STANDARD_QA", "") and not isinstance(p, dict):
        hits.append("F2")
    if isinstance(p, dict):
        if not isinstance(p.get("extraction"), dict):
            hits.append("F3")
        ptype = "CONNECT" if p.get("type") == "CONNECT_4" else p.get("type")
        if ptype and ptype != canon_fmt:
            hits.append("F4")
    if canon_fmt in PICTURE_FORMATS and not pics and not vids:
        hits.append("F5")
    if canon_fmt == "STEPPED_CLUE" and isinstance(p, dict) and len(p.get("clues") or []) < 3:
        hits.append("F6")
    if canon_fmt == "CONNECT" and isinstance(p, dict) and not (p.get("items") or []):
        hits.append("F7")
    if canon_fmt == "ARRANGE_ORDER" and isinstance(p, dict) and not (p.get("correct_order") or []):
        hits.append("F8")
    if canon_fmt == "MCQ":
        n = len(opts) if isinstance(opts, list) else 0
        if isinstance(p, dict):
            n = max(n, len(p.get("options") or []))
        if n < 2:
            hits.append("F9")

    if (r["duplicate_status"] or "") == "POSSIBLE_DUPLICATE":
        hits.append("D1")
    stripped = qt.strip()
    if not stripped:
        hits.append("D7")
    elif len(stripped) < 15:
        hits.append("D3")
    if BLANK.search(qt):
        hits.append("D4")
    if POINTS_ROUND.search(qt):
        hits.append("D5")
    if canon_fmt != "MCQ" and isinstance(opts, list) and len(opts) == 0:
        hits.append("D6")

    a = ans.strip()
    if not a:
        hits.append("A1")
    else:
        if PLACEHOLDER.match(a):
            hits.append("A2")
        if LETTER_PREFIX.match(a):
            hits.append("A3")
        na = norm(a)
        if len(na) >= 4 and not na.isdigit() and re.search(r"(?<!\w)" + re.escape(na) + r"(?!\w)", norm(qt)):
            hits.append("A4")
        if len(a) > 200:
            hits.append("A5")

    if r["format_needs_review"]:
        hits.append("O1")
    if r["no_emb"]:
        hits.append("O2")
    if r["topic"] and is_format_or_round_label(r["topic"]) and (r["topic"] or "").strip().lower() not in ("general",):
        hits.append("O3")
    if MENTIONS_MEDIA.search(qt) and not pics and not vids:
        hits.append("O4")
    return hits


def main():
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        sys.exit("STOP: DATABASE_URL is not set in this terminal. Ask the owner to set it; do not search for it.")
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    engine = create_engine(url, pool_pre_ping=True)
    if engine.dialect.name != "postgresql":
        sys.exit(f"STOP: expected postgresql, got {engine.dialect.name}. Not running against a non-production database.")

    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        ro = conn.execute(text("SHOW transaction_read_only")).scalar()
        if ro != "on":
            sys.exit("STOP: transaction is not read-only.")
        total = conn.execute(text("SELECT count(*) FROM questions")).scalar()
        rows = conn.execute(text("""
            SELECT q.id, q.document_id, d.title AS deck, q.question_text, q.answer, q.options, q.question_format,
                   q.format_payload, q.topic, q.duplicate_status, q.format_needs_review, q.question_images,
                   q.image_refs, q.answer_images, q.question_videos, q.video_refs, (q.embedding IS NULL) AS no_emb
            FROM questions q LEFT JOIN documents d ON d.id = q.document_id
        """)).mappings().all()
        who = conn.execute(text("SELECT current_user")).scalar()
        can_write = conn.execute(text("SELECT has_table_privilege(current_user, 'questions', 'UPDATE')")).scalar()
        ro_roles = [x[0] for x in conn.execute(text(
            "SELECT rolname FROM pg_roles WHERE rolname ILIKE '%read%' OR rolname ILIKE '%ro\\_%' ORDER BY 1")).all()]
        fmt_counts = dict(conn.execute(text(
            "SELECT question_format, count(*) FROM questions GROUP BY 1 ORDER BY 2 DESC")).all())

    by_class = defaultdict(list)
    deck_total = Counter()
    deck_bad = Counter()
    any_bad = 0
    seen = {}
    for r in rows:
        deck = r["deck"] or "(no deck)"
        deck_total[deck] += 1
        hits = classify(r)
        key = (norm(r["question_text"]), norm(r["answer"]))
        if key[0]:
            if key in seen:
                hits.append("D2")
            else:
                seen[key] = r["id"]
        for h in hits:
            by_class[h].append(r)
        if hits:
            any_bad += 1
            deck_bad[deck] += 1

    def ex(r):
        return {
            "id": r["id"][:8],
            "format": r["question_format"],
            "deck": (r["deck"] or "")[:60],
            "question": re.sub(r"\s+", " ", r["question_text"] or "")[:80],
            "answer": re.sub(r"\s+", " ", r["answer"] or "")[:60],
        }

    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "total_questions": total,
        "rows_read": len(rows),
        "rows_with_any_anomaly": any_bad,
        "format_counts": fmt_counts,
        "db_user_can_update_questions": bool(can_write),
        "db_user_is_named": bool(who),
        "read_only_like_roles": ro_roles,
        "classes": [],
        "worst_decks": [],
    }
    for code, group, desc in CLASSES:
        rs = by_class.get(code, [])
        decks = Counter((r["deck"] or "(no deck)") for r in rs).most_common(3)
        result["classes"].append({
            "code": code, "group": group, "description": desc, "count": len(rs),
            "pct": round(100.0 * len(rs) / total, 2) if total else 0.0,
            "top_decks": [{"deck": d[:60], "rows": n} for d, n in decks],
            "examples": [ex(r) for r in rs[:3]],
        })
    for deck, bad in deck_bad.most_common(10):
        result["worst_decks"].append({"deck": deck[:60], "anomalous_rows": bad, "deck_rows": deck_total[deck],
                                      "rate_pct": round(100.0 * bad / deck_total[deck], 1)})

    out_dir = Path.home() / "qshala-census"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    (out_dir / f"census_{stamp}.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")

    md = [f"# Question Bank census {result['generated_at']}", "",
          f"Total questions: **{total}** · rows with at least one anomaly: **{any_bad}** "
          f"({round(100.0 * any_bad / total, 1) if total else 0}%)", "",
          "| Code | Group | Anomaly | Rows | % | Top decks |", "|---|---|---|---:|---:|---|"]
    for c in result["classes"]:
        td = "; ".join(f"{d['deck']} ({d['rows']})" for d in c["top_decks"])
        md.append(f"| {c['code']} | {c['group']} | {c['description']} | {c['count']} | {c['pct']} | {td} |")
    md += ["", "## Worst decks", "", "| Deck | Anomalous rows | Deck rows | Rate % |", "|---|---:|---:|---:|"]
    for d in result["worst_decks"]:
        md.append(f"| {d['deck']} | {d['anomalous_rows']} | {d['deck_rows']} | {d['rate_pct']} |")
    md += ["", "## Format counts", ""] + [f"- {k}: {v}" for k, v in fmt_counts.items()]
    md += ["", "## Examples (3 per class)", ""]
    for c in result["classes"]:
        if c["examples"]:
            md.append(f"### {c['code']} {c['description']}")
            for e in c["examples"]:
                md.append(f"- `{e['id']}` [{e['format']}] {e['deck']} | Q: {e['question']} | A: {e['answer']}")
            md.append("")
    md += ["## Database access", "",
           f"- Current DB user can UPDATE questions: {result['db_user_can_update_questions']}",
           f"- Read-only-looking roles: {', '.join(ro_roles) or 'none found'}"]
    md_path = out_dir / f"census_{stamp}.md"
    md_path.write_text("\n".join(md), encoding="utf-8")
    print("\n".join(md))
    print(f"\nSaved: {md_path}")


if __name__ == "__main__":
    main()
```

3.3 Run it **from the repo root**, so it uses the repo's own rule for format and round labels:

```powershell
$env:PYTHONPATH = "."
$env:PYTHONIOENCODING = "utf-8"
$env:REQUIRE_POSTGRES = "1"
& <PY> "$env:USERPROFILE\qshala-census\census.py"
```

If step 1.4 found only **psycopg3**, run this line first, then the four lines above. It changes only this terminal
session, prints nothing, and is not saved anywhere:

```powershell
$env:DATABASE_URL = $env:DATABASE_URL -replace '^postgres(ql)?://', 'postgresql+psycopg://'
```

3.4 **Success looks like this:** it prints a Markdown report and ends with `Saved: ...census_<date>.md`, usually within 2 minutes.

3.5 **If it fails:**

| Output | What to do |
|---|---|
| Line starting `STOP: DATABASE_URL is not set` | Go back to step 2 |
| `STOP: expected postgresql` | The URL is wrong. Ask the owner |
| `STOP: transaction is not read-only` | STOP and report. Do not work around it |
| Connection timeout or SSL error | Retry once. If it fails again, report it |
| `ModuleNotFoundError: No module named 'backend'` | You are not in the repo root. `cd` there and rerun |
| Anything else | Report the error text (no URL, no password). Do not edit the script |

## Step 4: Sanity-check the numbers (do not skip)

4.1 "Total questions" must be above 0, and no class count may be above the total. If either fails, STOP and report.

4.2 Open `census_<date>.json` and confirm `rows_read` equals `total_questions`.

4.3 **False-alarm estimate.** These four checks are the most likely to flag correct rows: **A2, A4, O3, O4**. For each, look
at its 3 examples in the report and decide per example whether it is a real problem or a false alarm. Write the result as
"A2: 2 of 3 real", and so on.

Examples of false alarms:

- A2: answer `1` to "How many moons does Earth have?" is a correct answer, not a placeholder.
- A4: the answer is a common word that legitimately appears in the question.
- O3: the topic is a real subject that happens to contain a word like "round".
- O4: "this picture" appears in a quote or the question names a famous painting, so no picture is needed.

4.4 **D2 check.** Look at the 3 D2 examples (exact duplicates). Say whether each is the same question asked twice, or a
deliberate repeat, such as the same question in another round or an example slide.

## Step 5: Which repair scripts were already applied to prod?

The repair scripts in `backend\scripts` are dry-run by default. With `--apply` they write a rollback file outside the repo.

5.1 List the rollback and backfill files. Show **names and dates only**, never their contents:

```powershell
Get-ChildItem "$env:USERPROFILE\.qshala-backfills" -Recurse -ErrorAction SilentlyContinue | Select-Object FullName, LastWriteTime
Get-ChildItem "$env:USERPROFILE\qshala-backups" -Recurse -ErrorAction SilentlyContinue | Select-Object FullName, LastWriteTime
Get-ChildItem "$env:USERPROFILE" -Recurse -Depth 3 -Include *rollback*,*backfill* -ErrorAction SilentlyContinue | Select-Object FullName, LastWriteTime
```

5.2 Fill in this table. The status is one of: **applied (date)**, **dry-run only**, or **no trace**.

| Script | Status | Evidence (file name) |
|---|---|---|
| repair_complex_formats | | |
| repair_three_clue_questions | | |
| fix_connect_payloads | | |
| fix_stepped_clue_payloads | | |
| heal_specialized_formats | | |
| repair_media_questions | | |
| strip_video_posters | | |
| fix_picture_sides | | |
| backfill_normalize_questions | | |
| fix_format_only_tags | | |
| retag_answer_led | | |
| backfill_embeddings | | |
| polish_arrange_order | | |
| backfill_question_format | | |

Use "applied" when the file name or folder says apply or rollback, "dry-run only" when it says dry, and "no trace" when
nothing matches.

5.3 Do **not** run any of these scripts in this task, not even in dry-run.

## Step 6: Clean up

6.1 Remove the URL from the terminal:

```powershell
Remove-Item Env:DATABASE_URL
```

6.2 Run `git status` and confirm this task left **no new files in the repo**. The census files must exist only in
`%USERPROFILE%\qshala-census\`.

## Step 7: Report to the owner (in chat, never on GitHub)

Use exactly this format:

```
Done:
- What you ran, which Python, how long it took

Not done:
- Anything skipped, and why

Numbers:
- Total questions: N · rows with at least one anomaly: N (x%)
- The class table from the report (Code | Anomaly | Rows | % | Top decks)
- The 10 worst decks table
- Format counts

Evidence:
- Paths of census_<date>.md and census_<date>.json (do not attach them anywhere public)
- 3 examples per class (copied from the report)
- False-alarm estimate (step 4.3) and D2 check (step 4.4)
- Repair-script table (step 5)
- Database access: can the current DB user UPDATE questions (True/False)? Read-only roles found?

Surprises:
- Anything unexpected, compared with the old November audit (3,551 rows): 557 non-canonical formats, 307 "____" blanks,
  33 Points/Round lines, 25 empty options on non-MCQ, 22 texts under 15 chars, 14 "A." answers, 4 empty answers,
  2 empty question texts.

Risks:
- For example: the DB user can write, so future scripts need a read-only role.

Questions:
- Anything the owner must decide.
```

**Then stop.** The owner and Claude will rank the problems with these numbers and approve fixes one by one, each as a dry
run first.

## Appendix: what each code means

| Code | Meaning | Why it matters |
|---|---|---|
| F1 | `question_format` is not one of STANDARD_QA, CONNECT, LIST_IT, IMAGE_REVEAL, STEPPED_CLUE, ARRANGE_ORDER, MCQ | Filters and export treat it as plain Q&A |
| F2 | A structured format with no `format_payload` | The format view and export cannot draw it |
| F3 | `format_payload` without an `extraction` dict | Every renderer ignores it and falls back to merged text |
| F4 | Payload type differs from `question_format` | Wrong layout is shown or exported |
| F5 | Connect or Image Reveal with no pictures or video | An empty or broken slide |
| F6 | 3 clue with fewer than 3 clues | Broken clue ladder |
| F7 | Connect payload with no items | Empty Connect slide |
| F8 | Arrange the Order with no correct order | No answer to check against |
| F9 | MCQ with fewer than 2 options | Not a real multiple-choice question |
| D1 | Waiting in Possible Duplicates | Review backlog |
| D2 | Same question text and answer as an earlier row | True duplicate copies |
| D3 | Question text under 15 characters | Usually a fragment or label |
| D4 | Contains `____` | A blank left in the text |
| D5 | Contains a "Points" or "Round" line | Slide furniture leaked into the question |
| D6 | Empty options list on a non-MCQ | Harmless data noise, low priority |
| D7 | Empty question text | Junk row |
| A1 | Empty answer | Unusable in a quiz |
| A2 | Placeholder answer such as `1`, `Slide 4`, `TBD` | Probably the wrong text was read as the answer |
| A3 | Answer starts with `A.` or `(b)` | Letter prefix left in |
| A4 | The answer appears inside the question | Gives the answer away on the question slide |
| A5 | Answer longer than 200 characters | Probably merged slide text |
| O1 | `format_needs_review` is true | Excluded from the quiz builder |
| O2 | No embedding | Invisible to smart search and the quiz builder |
| O3 | Topic is a format or round label | Wrong topic filters and quiz picks |
| O4 | Mentions a picture or video, but has none | The question cannot be answered |
