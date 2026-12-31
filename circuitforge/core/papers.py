"""Reads documents, pictures and notes page by page. The files are only read, never changed.

PDF files are read by PDFium through pypdfium2. It is loaded when the first
one is opened, and is not made for several threads, so it works behind a lock.
"""

from __future__ import annotations

import re
import threading
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

PICTURES = {".png", ".jpg", ".jpeg", ".jfif", ".bmp", ".gif", ".webp", ".tif", ".tiff"}
TEXTS = {".txt", ".md", ".csv", ".tsv", ".text", ".log", ".net", ".cir", ".sp", ".spice"}
WORD = ".docx"
PDF = ".pdf"
ALL = sorted({*PICTURES, *TEXTS, WORD, PDF})
MOST_PAGES = 600
LARGEST_FILE = 100_000_000
LARGEST_TEXT = 400_000  # characters of one text file
_LARGEST_PART = 40_000_000  # unpacked, inside a Word file
_pdfium = threading.RLock()


class PaperError(Exception):
    """The file cannot be read; the message says why, for the user."""


@dataclass(frozen=True, slots=True)
class Page:
    """One page of a document, a picture or a text."""

    name: str  # as the user knows it, such as "datasheet.pdf, page 3"
    text: str = ""
    picture: bytes = b""  # a picture file as it was found
    path: Path | None = None  # of a PDF file, whose pages are drawn when they are needed
    number: int = 0  # of a page in it, from 0

    @property
    def visible(self) -> bool:
        """Whether there is something to look at, and not only text."""
        return bool(self.picture) or self.path is not None


def read(path: Path) -> list[Page]:
    """All pages of a file."""
    kind = path.suffix.lower()
    try:
        if path.stat().st_size > LARGEST_FILE:
            raise PaperError(f"{path.name} is larger than {LARGEST_FILE // 1_000_000} MB.")
        if kind == PDF:
            return _read_pdf(path)
        if kind == WORD:
            return _read_word(path)
        if kind in PICTURES:
            return [Page(path.name, picture=path.read_bytes())]
        if kind == ".doc":
            raise PaperError(f"{path.name} is an old Word file. Save it as .docx or PDF, and add that.")
        if kind in TEXTS:
            return [_text_page(path.name, path.read_bytes())]
    except OSError as exc:
        raise PaperError(f"{path.name} could not be opened: {exc.strerror or exc}.") from exc
    raise PaperError(f"{path.name} is not a PDF, a picture, a Word file or a text.")


def _text_page(name: str, raw: bytes) -> Page:
    text = ""
    for coding in ("utf-16", "utf-8-sig", "cp1252", "latin-1"):
        if coding == "utf-16" and raw[:2] not in (b"\xff\xfe", b"\xfe\xff"):
            continue
        try:
            text = raw.decode(coding)
            break
        except UnicodeDecodeError:
            continue
    if text.count("\0") > 2:
        raise PaperError(f"{name} does not hold readable text.")
    text = text.replace("\r\n", "\n").strip()
    if not text:
        raise PaperError(f"{name} is empty.")
    if len(text) > LARGEST_TEXT:
        raise PaperError(f"{name} is too long. Keep only the part about the circuit.")
    return Page(name, text)


# -- PDF -----------------------------------------------------------------------


def _open(path: Path) -> Any:
    try:
        import pypdfium2
    except ImportError as exc:
        raise PaperError("PDF files cannot be read, because the package pypdfium2 is not installed.") from exc
    try:
        # From memory, so that the file is not kept open and can be replaced meanwhile.
        return pypdfium2.PdfDocument(path.read_bytes())
    except pypdfium2.PdfiumError as exc:
        locked = "password" in str(exc).casefold()
        why = "is protected by a password" if locked else "is damaged, or not a PDF file"
        raise PaperError(f"{path.name} {why}.") from exc


def _read_pdf(path: Path) -> list[Page]:
    with _pdfium:
        document = _open(path)
        try:
            if len(document) > MOST_PAGES:
                raise PaperError(f"{path.name} has more than {MOST_PAGES} pages. Save the pages you need as a new PDF.")
            found = []
            for number in range(len(document)):
                text = ""
                try:
                    page = document[number]
                    words = page.get_textpage()
                    text = _tidy(words.get_text_bounded())
                    words.close()
                    page.close()
                except Exception:  # one damaged page; it may still be possible to look at the others
                    text = ""
                found.append(Page(f"{path.name}, page {number + 1}", text, path=path, number=number))
        finally:
            document.close()
    if not found:
        raise PaperError(f"{path.name} has no pages.")
    return found


def _tidy(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\ufffe", "").replace("\x00", "")
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()[:LARGEST_TEXT]


Area = tuple[float, float, float, float]  # left, top, right and bottom, as shares of the page
WHOLE: Area = (0.0, 0.0, 1.0, 1.0)


def text_in(page: Page, part: Area) -> str:
    """The text in a part of a page of a PDF file, or nothing where that cannot be told."""
    if page.path is None or part == WHOLE:
        return page.text
    with _pdfium:
        document = _open(page.path)
        try:
            sheet = document[page.number]
            if sheet.get_rotation():
                return ""
            x0, y0, x1, y1 = sheet.get_cropbox()
            wide, high = x1 - x0, y1 - y0
            words = sheet.get_textpage()
            left, top, right, bottom = part
            return _tidy(
                words.get_text_bounded(x0 + left * wide, y1 - bottom * high, x0 + right * wide, y1 - top * high)
            )
        except Exception:  # the picture is what counts
            return ""
        finally:
            document.close()


class Drawings:
    """Draws pages of PDF files, and keeps the last file open, because pages are drawn one after another."""

    def __init__(self) -> None:
        self._path: Path | None = None
        self._document: Any = None

    def draw(self, page: Page, longest: int, part: Area = WHOLE) -> tuple[int, int, int, bytes]:
        """Width, height, bytes per line, and the pixels as blue, green, red, unused, of a part of a page."""
        assert page.path
        with _pdfium:
            if self._path != page.path:
                self.close()
                self._document, self._path = _open(page.path), page.path
            try:
                sheet = self._document[page.number]
                width, height = sheet.get_size()
                left, top, right, bottom = part
                scale = min(8.0, longest / max(width * (right - left), height * (bottom - top), 1.0))
                cut = (left * width, (1 - bottom) * height, (1 - right) * width, top * height)
                bitmap = sheet.render(
                    scale=scale, crop=cut, rev_byteorder=False, prefer_bgrx=True, force_bitmap_format=4
                )
                found = bitmap.width, bitmap.height, bitmap.stride, bytes(bitmap.buffer)
                bitmap.close()
                sheet.close()
                return found
            except Exception as exc:
                raise PaperError(f"{page.name} cannot be drawn.") from exc

    def close(self) -> None:
        with _pdfium:
            if self._document is not None:
                self._document.close()
            self._document = self._path = None


# -- Word ----------------------------------------------------------------------

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _read_word(path: Path) -> list[Page]:
    try:
        with zipfile.ZipFile(path) as archive:
            text = _word_text(_part(archive, "word/document.xml"))
            names = [n for n in archive.namelist() if n.startswith("word/media/")]
            pictures = [
                Page(f"{path.name}, picture {number}", picture=_part(archive, name))
                for number, name in enumerate((n for n in names if Path(n).suffix.lower() in PICTURES), 1)
            ]
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, ValueError, NotImplementedError, RuntimeError) as exc:
        raise PaperError(f"{path.name} is damaged, or not a Word file.") from exc
    found = [Page(path.name, text[:LARGEST_TEXT])] if text else []
    if not found and not pictures:
        raise PaperError(f"{path.name} is empty.")
    return found + pictures[:50]


def _part(archive: zipfile.ZipFile, name: str) -> bytes:
    with archive.open(name) as file:
        data = file.read(_LARGEST_PART + 1)
    if len(data) > _LARGEST_PART:
        raise ValueError("too large")
    return data


def _word_text(raw: bytes) -> str:
    if b"<!DOCTYPE" in raw[:2000] or b"<!ENTITY" in raw:
        raise ValueError("not written by a word processor")
    body = ElementTree.fromstring(raw).find(f"{_W}body")
    lines: list[str] = []

    def words(node: ElementTree.Element) -> str:
        said = {f"{_W}tab": "\t", f"{_W}br": "\n"}
        return "".join(n.text or "" if n.tag == f"{_W}t" else said.get(n.tag, "") for n in node.iter())

    for block in body if body is not None else ():
        if block.tag == f"{_W}tbl":
            for row in block.iter(f"{_W}tr"):
                lines.append(" | ".join(words(cell).strip() for cell in row.iter(f"{_W}tc")))
        else:
            lines.append(words(block))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# -- which pages matter ----------------------------------------------------------

_HINTS = (
    (8, r"typical application|application circuit|reference (?:design|schematic)|circuit diagram|example circuit"),
    (6, r"\bschematics?\b|wiring diagram|test circuit|typical connection"),
    (6, r"pin (?:configuration|description|function|assignment|definition)s?|pinout|pin no\b"),
    (3, r"bill of materials?|\bBOM\b|parts? list|component (?:list|selection)"),
)
FEW = 4  # shorter documents are taken as a whole


def interest(page: Page, about: str = "") -> int:
    """How likely it is that a page shows the circuit, or the pins of its parts."""
    text = page.text.casefold()
    if len(re.findall(r"\.{5,}|(?:\. ){5,}", text)) > 5:
        return 0  # a table of contents names everything
    score = sum(points for points, pattern in _HINTS if re.search(pattern, text, re.I))
    score += min(6, len(set(re.findall(r"\b[RCLDQU]\d{1,2}\b", page.text))))
    words = {w for w in re.findall(r"[a-z0-9-]{4,}", about.casefold())}
    return score + min(6, 2 * sum(w in text for w in words))


def suggested(pages: list[Page], about: str = "") -> set[int]:
    """Indexes of the pages of one document that are worth sending."""
    if len(pages) <= FEW:
        return set(range(len(pages)))
    ranked = sorted(range(len(pages)), key=lambda n: (-interest(pages[n], about), n))
    good = [n for n in ranked[:FEW] if interest(pages[n], about) >= 6]
    return set(good or [0])
