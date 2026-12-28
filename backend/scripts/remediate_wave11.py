"""Wave 11 (P1-7): re-attach the clip videos old ingests dropped, pointing at media that is ALREADY in R2.

Why rows lost their clip: PowerPoint stores an embedded clip as a picture shape whose <a:videoFile r:link> is an
external "video" relationship with the literal target "NULL"; the real file is on <p14:media r:embed>. Until
4aa1489 (23 Dec 2026) pptx_structure only followed r:link, so the shape was read as a still poster and the question
got no video, even though the parser had already uploaded the clip to R2 (slides/<doc>/media/<file>).

Two steps, both dry-run by default:
  scan    read each source deck (raw-uploads/<doc>.pptx in R2, or a local copy given with --local) through ranged
          GETs: only the zip index, presentation.xml and each slide's XML + rels are fetched, never the media.
          Maps slide position -> internal video/audio files, then HEADs slides/<doc>/media/<file> in R2.
          Read-only on R2 and Neon. Writes the scan JSON to --out-dir.
  plan    (default) for every row with a live MEDIA_CUE_NO_MEDIA anomaly (and every row of the audit's video-cue
          decks), propose question_videos / answer_videos / video_refs from that row's own slide range, then
          simulate media_type sync + canonicalize_question_orm() in memory and report the anomalies and hold that
          would follow. Rolled back. With --apply and --approved-ids it writes exactly those rows in place
          (ids, tags, embeddings and question_repeats untouched; no row is deleted or re-inserted) after saving a
          rollback file. It never uploads to R2: a clip that is not already stored is reported, not fixed.

Usage (repo root, PROD R2_* settings in the environment -- the local .env points at another R2 account):
  PYTHONPATH=. python backend/scripts/remediate_wave11.py scan --docs <id8,id8,...> [--local id8=PATH ...]
  PYTHONPATH=. python backend/scripts/remediate_wave11.py plan --scan FILE
  PYTHONPATH=. python backend/scripts/remediate_wave11.py plan --scan FILE --approved-ids FILE --apply
  PYTHONPATH=. python backend/scripts/remediate_wave11.py --rollback FILE --apply
"""
from __future__ import annotations

import argparse
import copy
import csv
import io
import json
import os
import posixpath
import re
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.scripts.remediate_wave9 import _ensure_env, _nums  # noqa: E402

ACTOR = "script:remediate_wave11"
VIDEO_EXT = (".mp4", ".mov", ".avi", ".wmv", ".mkv", ".webm", ".m4v", ".mpg", ".mpeg")
AUDIO_EXT = (".mp3", ".wav", ".m4a", ".wma", ".aac", ".ogg", ".flac")
FURNITURE_SLIDES = 3        # the same clip on this many slides is deck furniture (timer, round sting), not a clue
MAX_SPAN = 4                # a stored range wider than this mixes questions; a person decides
TIMERISH = re.compile(r"timer|countdown|1\s*min", re.I)
SNAP = ("question_videos", "answer_videos", "video_refs", "question_format", "question_text", "answer", "options",
        "question_images", "answer_images", "image_refs", "format_payload", "content_hash", "anomalies_json",
        "guard_version", "format_needs_review")
VIDEO_CUE = re.compile(r"\b(?:watch|this|following)\s+(?:the\s+)?video\b|\bvideo\s+clue\b", re.I)


# ----------------------------------------------------------------------------------------------- pure rules

def clue_files(slide: Dict[str, Any]) -> List[str]:
    """Clip files on one scanned slide that are clue media: stored in R2, not deck furniture, not a timer."""
    out = []
    for v in slide.get("vids") or []:
        if not v.get("r2"):
            continue
        if int(v.get("nslides") or 0) >= FURNITURE_SLIDES:
            continue
        if TIMERISH.search(v.get("file") or ""):
            continue
        out.append(v["file"])
    return out


def propose(row_range: str, slide_types: Dict[int, str], scan_slides: List[Dict[str, Any]],
            base_url: str) -> Dict[str, Any]:
    """Proposed video columns for one row from its own slide range. Pure.

    Question side = every slide in the range except the answer slide (the last slide when it is typed ANSWER);
    ANSWER_TRANSITION dividers carry nothing. Mirrors what today's extractor stores for the same slides."""
    nums = _nums(row_range)
    if len(nums) < 2:
        return {"status": "no_range"}
    a, b = nums[0], nums[1]
    if b < a:
        return {"status": "bad_range"}
    if b - a + 1 > MAX_SPAN:
        return {"status": "range_too_wide_needs_person", "span": b - a + 1}
    by_pos = {s["pos"]: s for s in scan_slides}
    ans_pos = b if slide_types.get(b) == "ANSWER" else None
    q_files, a_files, missing, furniture = [], [], [], []
    for pos in range(a, b + 1):
        s = by_pos.get(pos)
        if s is None or slide_types.get(pos) == "ANSWER_TRANSITION":
            continue
        for v in s.get("vids") or []:
            if not v.get("r2"):
                missing.append(v.get("file"))
            elif int(v.get("nslides") or 0) >= FURNITURE_SLIDES or TIMERISH.search(v.get("file") or ""):
                furniture.append(v.get("file"))
        files = clue_files(s)
        (a_files if pos == ans_pos else q_files).extend(files)
    url = lambda f: f"{base_url}/{f}"
    qv = [url(f) for f in dict.fromkeys(q_files)]
    av = [url(f) for f in dict.fromkeys(a_files)]
    status = "recoverable" if qv else ("answer_side_only" if av else ("clip_not_in_r2" if missing else "no_clip_in_source"))
    return {"status": status, "question_videos": qv, "answer_videos": av,
            "video_refs": list(dict.fromkeys(qv + av)), "not_in_r2": sorted(set(missing)),
            "skipped_furniture": sorted(set(furniture))}


# ----------------------------------------------------------------------------------------------- scan

class _RangeFile(io.RawIOBase):
    """Seekable read-only view of one R2 object; every read is one ranged GET."""

    def __init__(self, client, bucket: str, key: str):
        self.c, self.b, self.k, self.pos, self.fetched = client, bucket, key, 0, 0
        self.size = client.head_object(Bucket=bucket, Key=key)["ContentLength"]

    def seekable(self): return True
    def readable(self): return True
    def tell(self): return self.pos

    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else (self.pos + off if whence == 1 else self.size + off)
        return self.pos

    def readinto(self, buf):
        if self.pos >= self.size or not len(buf):
            return 0
        end = min(self.size, self.pos + len(buf)) - 1
        data = self.c.get_object(Bucket=self.b, Key=self.k, Range=f"bytes={self.pos}-{end}")["Body"].read()
        buf[:len(data)] = data
        self.pos += len(data)
        self.fetched += len(data)
        return len(data)


def scan_deck(z: zipfile.ZipFile, exists) -> List[Dict[str, Any]]:
    """Per slide position: clip files (with how many slides use each and whether R2 has it), audio, http links."""
    names = set(z.namelist())
    pres = z.read("ppt/presentation.xml").decode("utf8", "ignore")
    prel = z.read("ppt/_rels/presentation.xml.rels").decode("utf8", "ignore")
    rid_target = {}
    for tag in re.findall(r"<Relationship\b[^>]*>", prel):
        rid_target[re.search(r'Id="([^"]+)"', tag).group(1)] = re.search(r'Target="([^"]+)"', tag).group(1)
    order = [posixpath.normpath(posixpath.join("ppt", rid_target[r])) for r in re.findall(r'<p:sldId [^>]*r:id="([^"]+)"', pres)]
    use: Dict[str, set] = {}
    slides = []
    for pos, part in enumerate(order, 1):
        rels_name = posixpath.join(posixpath.dirname(part), "_rels", posixpath.basename(part) + ".rels")
        rels = z.read(rels_name).decode("utf8", "ignore") if rels_name in names else ""
        vids, auds, links = [], [], []
        for tag in re.findall(r"<Relationship\b[^>]*>", rels):
            target = re.search(r'Target="([^"]+)"', tag).group(1)
            if 'TargetMode="External"' in tag:
                if target.lower().startswith(("http://", "https://")) and re.search(r"youtu|vimeo|\.mp4", target, re.I):
                    links.append(target)
                continue
            zn = posixpath.normpath(posixpath.join(posixpath.dirname(part), target))
            if zn.lower().endswith(VIDEO_EXT):
                vids.append(zn)
                use.setdefault(zn, set()).add(pos)
            elif zn.lower().endswith(AUDIO_EXT):
                auds.append(zn)
        xml = z.read(part).decode("utf8", "ignore")
        slides.append({"pos": pos, "vids": sorted(set(vids)), "auds": sorted(set(auds)), "links": links,
                       "text": " ".join(re.findall(r"<a:t>([^<]*)</a:t>", xml))[:160]})
    for s in slides:
        s["vids"] = [{"zip": v, "file": posixpath.basename(v), "nslides": len(use[v]),
                      "mb": round(z.getinfo(v).file_size / 1e6, 1), "r2": bool(exists(posixpath.basename(v)))}
                     for v in s["vids"]]
    return slides


def cmd_scan(db, args, out_dir: Path) -> Path:
    from sqlalchemy import text

    from backend.app.models.document import Document
    from backend.app.services.storage.r2_storage import get_media_storage

    db.execute(text("SET TRANSACTION READ ONLY"))
    r2 = get_media_storage()
    if not (r2 and r2.is_configured):
        raise SystemExit("R2 is not configured (set the PROD R2_* settings)")
    client, bucket = r2._client, r2.bucket_name
    local = dict(kv.split("=", 1) for kv in (args.local or []))
    prefixes = [d.strip() for d in args.docs.split(",") if d.strip()]
    out: Dict[str, Any] = {}
    for doc in db.query(Document).filter(text("left(documents.id, 8) = ANY(:p)")).params(p=prefixes).all():
        def exists(fn, _d=doc.id):
            try:
                client.head_object(Bucket=bucket, Key=f"slides/{_d}/media/{fn}")
                return True
            except Exception:
                return False
        src, fetched = None, None
        lp = local.get(doc.id[:8])
        try:
            if lp:
                z, src = zipfile.ZipFile(lp), f"local:{Path(lp).name}"
            else:
                ext = os.path.splitext(doc.storage_path or doc.filename or "")[1] or ".pptx"
                rf = _RangeFile(client, bucket, f"raw-uploads/{doc.id}{ext}")
                z, src = zipfile.ZipFile(io.BufferedReader(rf, buffer_size=128 << 10)), "r2:raw-uploads"
        except Exception as e:
            out[doc.id] = {"title": doc.title, "source": None, "error": type(e).__name__}
            print(f"{doc.id[:8]} no source deck ({type(e).__name__})")
            continue
        slides = scan_deck(z, exists)
        fetched = getattr(locals().get("rf"), "fetched", None) if not lp else None
        out[doc.id] = {"title": doc.title, "source": src, "slide_count_db": doc.slide_count, "slides": slides,
                       "base_url": f"{r2.public_base_url}/slides/{doc.id}/media"}
        print(f"{doc.id[:8]} {doc.title[:40]}: {len(slides)} slides from {src}"
              + (f", fetched {fetched / 1e6:.1f} MB" if fetched else ""))
    db.rollback()
    path = out_dir / f"wave11_scan_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
    path.write_text(json.dumps(out, indent=1), encoding="utf-8")
    return path


# ----------------------------------------------------------------------------------------------- plan / apply

def _snap(q) -> Dict[str, Any]:
    return {c: copy.deepcopy(getattr(q, c, None)) for c in SNAP}


def _high(q, has_emb: bool) -> List[str]:
    from backend.app.services.ingestion.anomaly_rules import detect_anomalies
    return [a.code for a in detect_anomalies(q, has_embedding=has_emb) if a.severity == "HIGH"]


def cmd_plan(db, args, out_dir: Path) -> Dict[str, Any]:
    from sqlalchemy import text

    from backend.app.models.document import Document, Slide
    from backend.app.models.question import Question
    from backend.app.models.qshala_tag import QshalaQuestionMetadata as QuestionMeta
    from backend.app.services.ingestion.canonical_gate import canonicalize_question_orm, set_format_review, stale_hold_reason
    from backend.app.services.question_meta_service import infer_media_type

    scan = json.loads(Path(args.scan).expanduser().read_text(encoding="utf-8"))
    approved = (set(json.loads(Path(args.approved_ids).expanduser().read_text(encoding="utf-8")))
                if args.approved_ids else None)
    release = (set(json.loads(Path(args.release_ids).expanduser().read_text(encoding="utf-8")))
               if args.release_ids else None)
    if not args.apply:
        db.execute(text("SET TRANSACTION READ ONLY"))
    emb = {r[0] for r in db.execute(text("SELECT id FROM questions WHERE embedding IS NOT NULL"))}
    docs = {d.id: d for d in db.query(Document).all()}

    rows = []
    for q in db.query(Question).all():
        codes = _high(q, q.id in emb)
        cue = (q.question_format == "VIDEO_CLUE" or VIDEO_CUE.search(q.question_text or "")) \
            and not (q.question_videos or []) and not (q.video_refs or [])
        if "MEDIA_CUE_NO_MEDIA" in codes or cue:
            rows.append(q)

    plan, rollback = [], {}
    with db.no_autoflush:
        for q in rows:
            d = docs.get(q.document_id)
            entry = {"id": q.id, "doc": q.document_id, "deck": d.title if d else None,
                     "source": d.source if d else None, "range": q.source_slide_range,
                     "question": (q.question_text or "")[:140], "answer": (q.answer or "")[:60],
                     "held_before": bool(q.format_needs_review), "dup": q.duplicate_status,
                     "high_before": _high(q, q.id in emb)}
            sd = scan.get(q.document_id)
            if not sd or not sd.get("slides"):
                entry.update(status="no_source_deck")
                plan.append(entry)
                continue
            types = {s.slide_number: s.slide_type for s in
                     db.query(Slide.slide_number, Slide.slide_type).filter(Slide.document_id == q.document_id)}
            prop = propose(q.source_slide_range or "", types, sd["slides"], sd["base_url"])
            entry.update(prop)
            if prop["status"] not in ("recoverable", "answer_side_only"):
                plan.append(entry)
                continue
            before = _snap(q)
            meta = db.query(QuestionMeta).filter(QuestionMeta.question_id == q.id).first()
            entry["media_type_before"] = meta.media_type if meta else None
            q.question_videos = prop["question_videos"]
            q.answer_videos = prop["answer_videos"]
            q.video_refs = prop["video_refs"]
            if meta is not None and "media_type" not in (meta.manual_fields or []):
                meta.media_type = infer_media_type(q)
            canonicalize_question_orm(q, has_embedding=q.id in emb, preserve_human_release=True)
            if q.question_format == "STANDARD_QA" and q.question_videos:
                fp = copy.deepcopy(q.format_payload) if isinstance(q.format_payload, dict) else {}
                if fp.get("media_kind") != "VIDEO":
                    fp["media_kind"] = "VIDEO"
                    q.format_payload = fp
            after_high = _high(q, q.id in emb)
            hold = stale_hold_reason(q, after_high, has_embedding=q.id in emb) if q.format_needs_review else "not_held"
            entry.update(media_type_after=meta.media_type if meta else None, high_after=after_high,
                         hash_changed=before["content_hash"] != q.content_hash,
                         format_changed=before["question_format"] != q.question_format,
                         media_kind_after=(q.format_payload or {}).get("media_kind") if isinstance(q.format_payload, dict) else None,
                         hold_after=hold)
            write = args.apply and approved is not None and q.id in approved
            if write and (entry["hash_changed"] or entry["format_changed"]):
                entry["refused"] = "content hash or format would change"
                write = False
            if write:
                rollback[q.id] = {"question": before, "media_type": entry["media_type_before"]}
                entry["applied"] = True
                if (release is not None and q.id in release and q.format_needs_review and hold is None
                        and not after_high and q.duplicate_status == "UNIQUE"):
                    set_format_review(q, False, reason="wave11: clip video re-attached from R2; no HIGH anomaly left",
                                      actor=ACTOR, db=db)
                    entry["released"] = True
            else:
                db.expire(q)
                if meta is not None:
                    db.expire(meta)
            plan.append(entry)

    report = {"generated": f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}", "apply": bool(args.apply),
              "rows": plan}
    if args.apply:
        if not rollback:
            db.rollback()
            raise SystemExit("nothing approved matched a recoverable row; nothing written")
        rb = out_dir / f"wave11_rollback_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
        rb.write_text(json.dumps(rollback, indent=1, default=str), encoding="utf-8")   # saved BEFORE the commit
        report["rollback_file"] = str(rb)
        db.commit()
    else:
        db.rollback()
    return report


def restore(db, path: Path, apply: bool) -> int:
    from sqlalchemy import text

    from backend.app.models.question import Question
    from backend.app.models.qshala_tag import QshalaQuestionMetadata as QuestionMeta

    if not apply:
        db.execute(text("SET TRANSACTION READ ONLY"))
    data = json.loads(path.read_text(encoding="utf-8"))
    n = 0
    for qid, saved in data.items():
        q = db.query(Question).filter(Question.id == qid).first()
        if q is None:
            continue
        for c, v in saved["question"].items():
            setattr(q, c, v)
        meta = db.query(QuestionMeta).filter(QuestionMeta.question_id == qid).first()
        if meta is not None and saved.get("media_type") is not None:
            meta.media_type = saved["media_type"]
        n += 1
    db.commit() if apply else db.rollback()
    return n


def write_csv(report: Dict[str, Any], out_dir: Path, stamp: str) -> Path:
    p = out_dir / f"wave11_P1-7_video_plan_{stamp}.csv"
    cols = ["id", "deck", "source", "range", "status", "question_videos", "answer_videos", "not_in_r2",
            "skipped_furniture", "media_type_before", "media_type_after", "high_before", "high_after",
            "hold_after", "hash_changed", "format_changed", "media_kind_after", "applied", "released", "refused", "dup", "question", "answer"]
    with p.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in report["rows"]:
            w.writerow({k: (";".join(r[k]) if isinstance(r.get(k), list) else r.get(k)) for k in cols})
    return p


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", default="plan", choices=("scan", "plan"))
    ap.add_argument("--docs", help="scan: comma list of document id prefixes")
    ap.add_argument("--local", action="append", help="scan: id8=PATH to read a local copy instead of R2")
    ap.add_argument("--scan", help="plan: scan JSON from the scan step")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--approved-ids", default=None)
    ap.add_argument("--release-ids", default=None, help="plan --apply: JSON list of approved rows whose hold may be released")
    ap.add_argument("--rollback", default=None)
    ap.add_argument("--out-dir", default=str(Path.home() / "qshala_wave9"))
    args = ap.parse_args()
    out_dir = Path(args.out_dir).expanduser()
    if REPO_ROOT in out_dir.resolve().parents or out_dir.resolve() == REPO_ROOT:
        raise SystemExit("--out-dir must be outside the repo")
    out_dir.mkdir(parents=True, exist_ok=True)
    if args.apply and not args.rollback and not args.approved_ids:
        raise SystemExit("--apply needs --approved-ids (the list approved from the dry-run)")
    if args.apply and args.cmd == "scan":
        raise SystemExit("scan is read-only")

    _ensure_env()
    from backend.app.database import SessionLocal

    db = SessionLocal()
    try:
        if db.get_bind().dialect.name != "postgresql":
            raise SystemExit("refusing to run: not connected to Postgres")
        if args.rollback:
            n = restore(db, Path(args.rollback), args.apply)
            print(f"rollback {'applied' if args.apply else 'dry-run'}: {n} rows")
            return 0
        if args.cmd == "scan":
            if not args.docs:
                raise SystemExit("scan needs --docs")
            print(f"scan: {cmd_scan(db, args, out_dir)}")
            return 0
        if not args.scan:
            raise SystemExit("plan needs --scan FILE")
        report = cmd_plan(db, args, out_dir)
    finally:
        db.close()
    stamp = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
    rp = out_dir / f"wave11_{'apply' if args.apply else 'dryrun'}_{stamp}.json"
    rp.write_text(json.dumps(report, indent=1, default=str, ensure_ascii=False), encoding="utf-8")
    from collections import Counter
    print("status:", dict(Counter(r["status"] for r in report["rows"])))
    print(f"csv: {write_csv(report, out_dir, stamp)}")
    print(f"full report: {rp}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
