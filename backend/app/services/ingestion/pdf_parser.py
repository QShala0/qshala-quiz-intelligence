import asyncio
import hashlib
import io
import logging
import mimetypes
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.app.config import settings

logger = logging.getLogger(__name__)

_LEGACY_CONVERT_IMAGE_EXTS = {".tif", ".tiff", ".wmf", ".bmp"}
_NON_QUIZ_PDF_NAME_RE = re.compile(
    r"(?:\(\s*\d+\s*\)|^copy\s+of\b|\breference\s+material\b|\bhandouts?\b|\bworkbook\b"
    r"|\bbrochure\b|\bannual\s+report\b|\bsyllabus\b|\bmanual\b|\bguide\b)",
    re.IGNORECASE,
)


def is_garbled_or_krutidev(text: str) -> bool:
    """Detect KrutiDev / CID-garbled PDF text where ASCII symbols & digits replace real words."""
    s = (text or "").strip()
    if len(s) < 8:
        return False
    tokens = s.split()
    if not tokens:
        return False
    # KrutiDev / broken-ToUnicode typically mixes punctuation/digits inside alphabetic tokens (e.g. 'izkIr', 'ds fy,')
    garbled_tokens = sum(
        1 for t in tokens
        if re.search(r"[a-zA-Z][~`^\\{}\[\]|;:=+<>*@#$/\\][a-zA-Z]|[a-zA-Z]\d+[a-zA-Z]", t)
    )
    if garbled_tokens / len(tokens) >= 0.18:
        return True
    # Excessively high non-alphanumeric symbol density outside normal punctuation
    weird_chars = sum(1 for ch in s if ch in "~`^\\{}|<>")
    if weird_chars >= 3 and (weird_chars / len(s)) >= 0.04:
        return True
    return False


def is_non_quiz_pdf(slides_data: List[Dict[str, Any]], filename: str = "") -> Optional[str]:
    """Return reason string when a PDF looks like non-quiz reference/collateral/copy material."""
    stem = Path(filename or "").stem.strip()
    m = _NON_QUIZ_PDF_NAME_RE.search(stem)
    if m and not re.search(r"\b(?:quiz|prelims?|finals?|questions?|round)\b", stem, re.IGNORECASE):
        return f"filename_collateral:{m.group(0).strip()}"
    if not slides_data:
        return "empty_pdf"
    joined = "\n".join((s.get("extracted_text") or "") for s in slides_data)
    q_signals = len(re.findall(r"(?:\?|\b(?:answer|ans|question|q\s*\d+)\b)", joined, re.IGNORECASE))
    if q_signals == 0 and len(slides_data) >= 3:
        avg_chars = len(joined) / max(len(slides_data), 1)
        if avg_chars > 600 or re.search(r"\b(?:table\s+of\s+contents|learning\s+objectives|course\s+outline)\b", joined, re.IGNORECASE):
            return "prose_or_reference_without_quiz_signals"
    # A worksheet, lesson plan or textbook also has question marks. A quiz has answers: labelled ("Answer: ..."), or lettered
    # choices. Without at least two of either (one, on a PDF of a page or two) there is nothing to build a question from.
    answers = len(re.findall(r"(?:^|\n)\W*(?:correct\s+)?(?:answers?|ans)\s*(?:[:.\-\u2013]|\d|\n|$)", joined, re.IGNORECASE))
    choices = len(re.findall(r"(?:^|\n)\s*\(?a\s*[.)]\s+\S.*\n\s*\(?b\s*[.)]\s+\S", joined, re.IGNORECASE))
    need = 1 if len(slides_data) <= 2 else 2
    if answers < need and choices < max(need, len(slides_data) // 4):      # a textbook has a few exercises among many pages
        return "no_answers_found"
    return None


class PDFParser:
    """Extracts structured pages, text, embedded images, and OCR fallback from PDF quiz decks."""

    def __init__(self, file_path: str, document_id: str, write_to_disk: bool = True):
        self.file_path = file_path
        self.document_id = document_id
        self.write_to_disk = write_to_disk
        self.output_media_dir = Path(settings.STORAGE_DIR) / "slides" / document_id / "media"
        self._seen_hashes: Dict[str, str] = {}

    def _store_image_bytes(self, img_bytes: bytes, page_idx: int, img_idx: int, ext: str = ".png") -> Optional[str]:
        if not img_bytes or len(img_bytes) < 1024:
            return None
        clean_ext = ("." + (ext or "png").split("?")[0].split("&")[0].lstrip(".")).lower()
        if clean_ext == ".":
            clean_ext = ".png"
        if clean_ext in _LEGACY_CONVERT_IMAGE_EXTS:
            try:
                from PIL import Image
                with Image.open(io.BytesIO(img_bytes)) as im:
                    im.seek(0)
                    out = io.BytesIO()
                    im.convert("RGBA" if im.mode in ("RGBA", "LA", "P") else "RGB").save(out, format="PNG")
                    img_bytes = out.getvalue()
                    clean_ext = ".png"
            except Exception as conv_err:
                logger.debug("PDF image PNG conversion failed on p%d_%d (%s)", page_idx, img_idx, conv_err)

        digest = hashlib.md5(img_bytes).hexdigest()
        if digest in self._seen_hashes:
            return self._seen_hashes[digest]

        filename = f"pdf_p{page_idx}_img{img_idx}{clean_ext}"
        content_type = mimetypes.guess_type(filename)[0] or "image/png"
        rel_url = f"/static/slides/{self.document_id}/media/{filename}"
        local_path: Optional[Path] = None
        if self.write_to_disk:
            self.output_media_dir.mkdir(parents=True, exist_ok=True)
            local_path = self.output_media_dir / filename
            local_path.write_bytes(img_bytes)

        try:
            from backend.app.services.storage.r2_storage import get_media_storage
            r2 = get_media_storage()
            if r2 is not None:
                key = f"slides/{self.document_id}/media/{filename}"
                r2.upload_bytes(key, img_bytes, content_type=content_type)
                rel_url = r2.public_url(key)
        except Exception as e:
            logger.debug("PDF R2 upload fallback to local URL for %s: %s", filename, e)

        self._seen_hashes[digest] = rel_url
        return rel_url

    @staticmethod
    def _run_coro_sync(coro) -> Any:
        """Run an async coroutine safely whether or not an event loop is already running."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coro)
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result()

    def _ocr_page_with_vision(self, page_idx: int) -> str:
        """Render one PDF page via pypdfium2 and OCR with Gemini Vision when enabled."""
        if os.getenv("PDF_OCR_FALLBACK", "1").strip().lower() in ("0", "false", "no", "off"):
            return ""
        if not getattr(settings, "GEMINI_API_KEY", None):
            return ""
        try:
            import pypdfium2 as pdfium
            from backend.app.services.ai.gemini_provider import GeminiLLMProvider

            pdf_doc = pdfium.PdfDocument(self.file_path)
            try:
                page = pdf_doc[page_idx - 1]
                bitmap = page.render(scale=2.0)
                pil_img = bitmap.to_pil()
            finally:
                pdf_doc.close()

            buf = io.BytesIO()
            pil_img.save(buf, format="PNG")
            provider = GeminiLLMProvider()
            return self._run_coro_sync(provider.describe_image(buf.getvalue(), mime_type="image/png")) or ""
        except Exception as e:
            logger.warning("PDF OCR fallback failed on page %d (%s): %s", page_idx, self.document_id, e)
            return ""

    def parse(self) -> List[Dict[str, Any]]:
        slides_data: List[Dict[str, Any]] = []
        pypdf_reader = None
        try:
            from pypdf import PdfReader
            pypdf_reader = PdfReader(self.file_path)
        except Exception:
            pypdf_reader = None

        # Attempt 1: pdfplumber (best for layout and rich extraction)
        try:
            import pdfplumber
            with pdfplumber.open(self.file_path) as pdf:
                for page_idx, page in enumerate(pdf.pages, start=1):
                    extracted_text = (page.extract_text() or "").strip()
                    img_urls: List[str] = []
                    if pypdf_reader is not None and page_idx - 1 < len(pypdf_reader.pages):
                        try:
                            for idx, img in enumerate(pypdf_reader.pages[page_idx - 1].images):
                                ext = Path(getattr(img, "name", "") or "img.png").suffix.lower() or ".png"
                                url = self._store_image_bytes(getattr(img, "data", b""), page_idx, idx, ext)
                                if url and url not in img_urls:
                                    img_urls.append(url)
                        except Exception:
                            pass

                    has_images = bool(img_urls) or (len(page.images) > 0 if hasattr(page, "images") else False)
                    ocr_used = False
                    if (len(extracted_text) < 20 and has_images) or is_garbled_or_krutidev(extracted_text):
                        ocr_text = self._ocr_page_with_vision(page_idx)
                        if ocr_text.strip():
                            extracted_text = ocr_text.strip()
                            ocr_used = True

                    lines = [line.strip() for line in extracted_text.splitlines() if line.strip()]
                    title = lines[0] if lines else f"Page {page_idx}"
                    slides_data.append({
                        "slide_number": page_idx,
                        "title": title,
                        "extracted_text": extracted_text,
                        "speaker_notes": "",
                        "image_paths": img_urls,
                        "has_images": has_images,
                        "metadata_json": {
                            "width": float(page.width),
                            "height": float(page.height),
                            "image_count": max(len(img_urls), len(page.images) if hasattr(page, "images") else 0),
                            "ocr_used": ocr_used,
                        },
                    })
            if slides_data:
                return slides_data
        except Exception as e:
            logger.warning("pdfplumber extraction failed (%s), falling back to pypdf", e)

        # Attempt 2: pypdf (pure Python fallback)
        slides_data = []
        try:
            from pypdf import PdfReader
            reader = pypdf_reader or PdfReader(self.file_path)
            for page_idx, page in enumerate(reader.pages, start=1):
                extracted_text = (page.extract_text() or "").strip()
                img_urls = []
                try:
                    for idx, img in enumerate(page.images):
                        ext = Path(getattr(img, "name", "") or "img.png").suffix.lower() or ".png"
                        url = self._store_image_bytes(getattr(img, "data", b""), page_idx, idx, ext)
                        if url and url not in img_urls:
                            img_urls.append(url)
                except Exception:
                    pass
                has_images = bool(img_urls)
                ocr_used = False
                if (len(extracted_text) < 20 and has_images) or is_garbled_or_krutidev(extracted_text):
                    ocr_text = self._ocr_page_with_vision(page_idx)
                    if ocr_text.strip():
                        extracted_text = ocr_text.strip()
                        ocr_used = True
                lines = [line.strip() for line in extracted_text.splitlines() if line.strip()]
                title = lines[0] if lines else f"Page {page_idx}"
                slides_data.append({
                    "slide_number": page_idx,
                    "title": title,
                    "extracted_text": extracted_text,
                    "speaker_notes": "",
                    "image_paths": img_urls,
                    "has_images": has_images,
                    "metadata_json": {"image_count": len(img_urls), "ocr_used": ocr_used},
                })
        except Exception as e:
            logger.error("pypdf extraction failed: %s", e)

        return slides_data
