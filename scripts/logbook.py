#!/usr/bin/env python3
"""
Krushala / QShala Engineering Logbook CLI Helper.

Appends (prepends newest-first) structured entries to docs/logbook/YYYY-MM.md,
updates docs/LOGBOOK.md if a new month file is created, and blocks accidental
secret/credential leaks before writing.
"""

import argparse
import datetime
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LOGBOOK_INDEX = REPO_ROOT / "docs" / "LOGBOOK.md"
LOGBOOK_DIR = REPO_ROOT / "docs" / "logbook"

ENTRIES_MARKER = "<!-- LOGBOOK_ENTRIES_START -->"
MONTHLY_INDEX_MARKER = "<!-- MONTHLY_INDEX_START -->"

CATEGORIES = [
    "Architecture",
    "Bugfix",
    "Feature",
    "Env & Console",
    "Database",
    "Prompting",
    "Deploy",
]

# Patterns that must never be committed to this public repository.
SECRET_PATTERNS = [
    (re.compile(r"AIza[0-9A-Za-z\-_]{20,}"), "Google/Gemini API key"),
    (re.compile(r"\bsk-[0-9A-Za-z]{20,}"), "OpenAI/Anthropic-style secret key"),
    (re.compile(r"\bghp_[0-9A-Za-z]{20,}"), "GitHub personal access token"),
    (re.compile(r"\bpostgres(?:ql)?://[^:\s]+:[^@\s]+@"), "Postgres URL with embedded password"),
    (re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"), "Private key block"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*\b"), "Bearer token"),
]


def check_for_secrets(text: str) -> list[str]:
    """Return a list of secret pattern descriptions found in text."""
    hits = []
    for pattern, label in SECRET_PATTERNS:
        if pattern.search(text):
            hits.append(label)
    return hits


def ensure_month_file(month_str: str) -> Path:
    """Ensure docs/logbook/YYYY-MM.md exists and is linked in docs/LOGBOOK.md."""
    LOGBOOK_DIR.mkdir(parents=True, exist_ok=True)
    month_file = LOGBOOK_DIR / f"{month_str}.md"
    if not month_file.exists():
        dt = datetime.datetime.strptime(month_str, "%Y-%m")
        pretty_month = dt.strftime("%B %Y")
        month_file.write_text(
            f"# Engineering Logbook — {pretty_month}\n\n"
            "> Back to [Logbook Index & Rules](../LOGBOOK.md) | [Architecture Docs](../README.md)\n\n"
            f"{ENTRIES_MARKER}\n\n"
            "<!-- LOGBOOK_ENTRIES_END -->\n",
            encoding="utf-8",
        )
        # Register in docs/LOGBOOK.md if present
        if LOGBOOK_INDEX.exists():
            index_text = LOGBOOK_INDEX.read_text(encoding="utf-8")
            link_line = f"- [{month_str} ({pretty_month})](logbook/{month_str}.md)"
            if link_line not in index_text and MONTHLY_INDEX_MARKER in index_text:
                index_text = index_text.replace(
                    MONTHLY_INDEX_MARKER,
                    f"{MONTHLY_INDEX_MARKER}\n{link_line}",
                    1,
                )
                LOGBOOK_INDEX.write_text(index_text, encoding="utf-8")
    return month_file


def format_entry(
    date_str: str,
    title: str,
    author: str,
    category: str,
    summary: str,
    solution: str,
    env_impact: str,
    files_ref: str,
) -> str:
    """Format a single Markdown logbook entry."""
    return (
        f"### {date_str} — {title.strip()}\n"
        f"- **Author:** {author.strip()}\n"
        f"- **Category:** {category.strip()}\n"
        f"- **Summary:** {summary.strip()}\n"
        f"- **Root Cause & Solution:** {solution.strip()}\n"
        f"- **Env / Console / Config Impact:** {env_impact.strip() or 'None'}\n"
        f"- **Files / Ref:** {files_ref.strip() or 'N/A'}\n"
    )


def insert_entry(month_file: Path, entry_md: str, dry_run: bool = False) -> None:
    """Insert formatted entry immediately below ENTRIES_MARKER."""
    content = month_file.read_text(encoding="utf-8")
    if ENTRIES_MARKER not in content:
        raise ValueError(f"Marker '{ENTRIES_MARKER}' not found in {month_file}")
    updated = content.replace(
        ENTRIES_MARKER,
        f"{ENTRIES_MARKER}\n\n{entry_md.rstrip()}",
        1,
    )
    if dry_run:
        print("--- DRY RUN (no files written) ---")
        print(entry_md)
        return
    month_file.write_text(updated, encoding="utf-8")
    print(f"Added entry to {month_file.relative_to(REPO_ROOT)}")


def prompt_if_missing(value: str | None, prompt_text: str, default: str = "") -> str:
    if value is not None:
        return value
    suffix = f" [{default}]" if default else ""
    resp = input(f"{prompt_text}{suffix}: ").strip()
    return resp or default


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Add a structured entry to the QShala monthly engineering logbook."
    )
    parser.add_argument("--author", help="Author name (e.g. GB, Akshay, AI + GB)")
    parser.add_argument("--category", choices=CATEGORIES, help="Change category")
    parser.add_argument("--title", help="Short entry title")
    parser.add_argument("--summary", help="What changed or problem encountered")
    parser.add_argument("--solution", help="Root cause and solution / decision")
    parser.add_argument("--env", default=None, help="Env vars, console settings, or config changed (NO SECRETS)")
    parser.add_argument("--files", default=None, help="Modified files, branch, or commit SHA")
    parser.add_argument("--date", default=datetime.date.today().isoformat(), help="Entry date YYYY-MM-DD")
    parser.add_argument("--dry-run", action="store_true", help="Print formatted entry without writing")
    args = parser.parse_args()

    print("Reminder: Run 'git pull' before making local changes so GB & Akshay stay in sync.\n")

    author = prompt_if_missing(args.author, "Author (GB / Akshay / AI + Name)", "GB")
    if args.category:
        category = args.category
    else:
        print("Categories:", ", ".join(f"{i+1}={c}" for i, c in enumerate(CATEGORIES)))
        raw_cat = input("Category [1]: ").strip() or "1"
        if raw_cat.isdigit() and 1 <= int(raw_cat) <= len(CATEGORIES):
            category = CATEGORIES[int(raw_cat) - 1]
        elif raw_cat in CATEGORIES:
            category = raw_cat
        else:
            print(f"Invalid category '{raw_cat}'. Defaulting to Architecture.")
            category = "Architecture"

    title = prompt_if_missing(args.title, "Short title")
    if not title:
        print("Error: title is required.", file=sys.stderr)
        return 1
    summary = prompt_if_missing(args.summary, "Summary (what changed / problem)")
    solution = prompt_if_missing(args.solution, "Root cause & solution")
    env_impact = prompt_if_missing(args.env, "Env / Console / Config impact (NO SECRETS)", "None")
    files_ref = prompt_if_missing(args.files, "Files / Branch / Commit", "N/A")

    entry_md = format_entry(
        date_str=args.date,
        title=title,
        author=author,
        category=category,
        summary=summary,
        solution=solution,
        env_impact=env_impact,
        files_ref=files_ref,
    )

    secret_hits = check_for_secrets(entry_md)
    if secret_hits:
        print(
            f"ABORTED: Potential secret detected ({', '.join(secret_hits)}). "
            "Never log credentials or API keys in this public repo.",
            file=sys.stderr,
        )
        return 2

    month_str = args.date[:7]
    month_file = ensure_month_file(month_str) if not args.dry_run else (LOGBOOK_DIR / f"{month_str}.md")
    if args.dry_run and not month_file.exists():
        print("--- DRY RUN (new month file would be created) ---")
        print(entry_md)
        return 0

    insert_entry(month_file, entry_md, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
