"""Read text out of an uploaded resume PDF (spec 3.4: PDF only, ≤ 3 MB, ≤ 5 pages, 15 s).

Nothing here is stored: callers get the text and the link targets, mask the contact
details, and drop the rest.
"""

import io
import logging
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field

from pypdf import PdfReader
from pypdf.errors import PdfReadError

logger = logging.getLogger(__name__)

MAX_BYTES = 3 * 1024 * 1024
MAX_PAGES = 5
TIMEOUT_S = 15.0
MIN_TEXT_CHARS = 50  # less than this from a whole resume means a scanned image

NO_TEXT = "We couldn't read text from this PDF. Export your resume as a text PDF and try again."
NOT_PDF = "That file isn't a PDF. Upload your resume as a PDF."
TOO_BIG = "That PDF is bigger than 3 MB. Export a smaller one and try again."
TOO_MANY_PAGES = "That PDF has more than 5 pages. Upload a resume of 5 pages or fewer."
UNREADABLE = "We couldn't open this PDF. Export it again (File › Save as PDF) and retry."
ENCRYPTED = "This PDF is password-protected. Export a copy without a password and try again."
TIMED_OUT = "This PDF took too long to read. Export a simpler version and try again."

# One worker per process: a slow PDF holds only this thread, never the request thread.
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pdf")


class ResumeFileError(ValueError):
    """A problem with the uploaded file. The message is safe to show to the user."""


@dataclass(frozen=True)
class PdfText:
    text: str
    page_count: int
    links: list[str] = field(default_factory=list)  # link targets, in page order


def check_upload(data: bytes) -> None:
    """Cheap checks before parsing anything."""
    if len(data) > MAX_BYTES:
        raise ResumeFileError(TOO_BIG)
    # PDF readers accept the %PDF- header anywhere in the first 1,024 bytes.
    if b"%PDF-" not in data[:1024]:
        raise ResumeFileError(NOT_PDF)


def _read(data: bytes) -> PdfText:
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            # Many "protected" PDFs open with an empty password (print restrictions only).
            try:
                if not reader.decrypt(""):
                    raise ResumeFileError(ENCRYPTED)
            except (PdfReadError, NotImplementedError) as exc:
                raise ResumeFileError(ENCRYPTED) from exc
        page_count = len(reader.pages)
        if page_count > MAX_PAGES:
            raise ResumeFileError(TOO_MANY_PAGES)
        texts: list[str] = []
        links: list[str] = []
        for page in reader.pages:
            texts.append(page.extract_text() or "")
            for annot_ref in page.get("/Annots") or []:
                annot = annot_ref.get_object()
                action = annot.get("/A")
                if annot.get("/Subtype") == "/Link" and action is not None:
                    uri = action.get_object().get("/URI")
                    if isinstance(uri, str) and uri.strip() and uri.strip() not in links:
                        links.append(uri.strip())
    except ResumeFileError:
        raise
    except Exception as exc:  # pypdf raises many types on malformed files
        logger.info("pdf unreadable: %s", type(exc).__name__)
        raise ResumeFileError(UNREADABLE) from exc
    text = "\n".join(t.strip("\n") for t in texts).strip()
    if len("".join(text.split())) < MIN_TEXT_CHARS:
        raise ResumeFileError(NO_TEXT)
    return PdfText(text=text, page_count=page_count, links=links)


def extract_text(data: bytes, timeout_s: float = TIMEOUT_S) -> PdfText:
    """Text and link targets of a resume PDF, or ResumeFileError with a user-facing message."""
    check_upload(data)
    future = _executor.submit(_read, data)
    try:
        return future.result(timeout=timeout_s)
    except FutureTimeout as exc:
        future.cancel()
        raise ResumeFileError(TIMED_OUT) from exc
