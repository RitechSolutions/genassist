import codecs
import csv
import logging
import os
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime, date
from pathlib import Path
from typing import Iterator, Optional
from fastapi import UploadFile
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.modules.data.load_result import FileTooLargeToReadError
from app.modules.data.utils.pptx_text import DeckLimits, deck_text
import re


logger = logging.getLogger(__name__)
# PyMuPDF is not thread-safe, and knowledge base files are read on two threads
_PDF_RENDERING = threading.Lock()


def _rendered_pages(pdf_path: Path, dpi: int, max_pages: Optional[int]) -> Iterator[bytes]:
    """The PDF's pages as PNG images; a page that cannot be rendered ends the OCR."""
    pdf = _LockedPdf(pdf_path)
    last_page = pdf.page_count if max_pages is None else min(pdf.page_count, max_pages)
    try:
        for index in range(last_page):
            png = pdf.page_png(index, dpi)
            if png is None:
                raise RuntimeError(f"PDF page {index + 1} could not be rendered")
            yield png
    finally:
        pdf.close()


class _LockedPdf:
    """A PDF whose PyMuPDF objects are created, used and released only while holding the lock."""

    def __init__(self, pdf_path: Path):
        self.document = None
        self.page_count = 0
        with _PDF_RENDERING:
            self._open(pdf_path)

    def _open(self, pdf_path: Path) -> None:
        import fitz  # PyMuPDF

        try:
            document = fitz.open(str(pdf_path))
            self.page_count = document.page_count
            self.document = document
        except Exception as e:
            logger.info(f"[extractor] OCR could not open the PDF: {e}")

    def page_png(self, index: int, dpi: int) -> Optional[bytes]:
        with _PDF_RENDERING:
            return self._render(index, dpi)

    def _render(self, index: int, dpi: int) -> Optional[bytes]:
        try:
            return self.document[index].get_pixmap(dpi=dpi).tobytes("png")
        except Exception as e:
            logger.info(f"[extractor] OCR could not render PDF page {index + 1}: {e}")
            return None

    def close(self) -> None:
        with _PDF_RENDERING:
            if self.document is not None:
                self.document.close()
                self.document = None


@dataclass
class OCRConfig:
    enabled: bool = True
    dpi: int = 220
    lang: str = "eng"
    max_pages: Optional[int] = None


@dataclass
class ExtractorOptions:
    ocr: OCRConfig = field(default_factory=OCRConfig)
    enable_generic_fallback: bool = True  # renamed from enable_generic_textract_fallback
    strict_pdf_header_check: bool = True

    # spreadsheet / delimited extraction guards
    excel_max_rows_per_sheet: Optional[int] = 10000  # None = no cap
    delimited_max_rows: Optional[int] = 100000
    include_sheet_headers: bool = True  # prepend "## Sheet: <name>"
    output_cell_sep: str = "\t"  # normalize to TSV-like text
    output_row_sep: str = "\n"  # row separator
    # how much to sample for dialect sniffing
    csv_sniff_limit_bytes: int = 4096

    # PowerPoint files are read one XML element at a time; these bound the work for one file
    pptx_max_parts: int = 10_000
    pptx_max_index_bytes: int = 2 * 1024 * 1024
    pptx_max_xml_unpacked_bytes: int = 20 * 1024 * 1024
    pptx_max_xml_elements: int = 1_750_000

    # html
    # when not using Markdown, keep "text (URL)" for anchors
    html_preserve_links: bool = True
    html_block_separator: str = "\n"  # separator for extracted text blocks


class FileTextExtractor:
    """
        Unified text extractor for common document types.

        Inputs
        ------
        - path (str | Path): local filesystem path
        - filename and content (bytes): in-memory file; `filename` is used to infer type
        - file (fastapi.UploadFile): reads name and bytes from the upload

        Supported types
        ---------------
        - PDF (.pdf): pdfminer.six → OCR fallback (Tesseract/pdf2image) → pypdf/pdftotext fallback
        - Word: .docx via docx2txt; .doc via antiword (subprocess)
        - Plain text: .txt, .md, .log (UTF-8 with latin-1 fallback)
        - Delimited: .csv, .tsv, .tab (dialect sniff; normalized to tab-separated text)
        - Excel: .xlsx (openpyxl), .xls (xlrd<2.0)
        - PowerPoint: .pptx (read one XML element at a time: slide text, tables and speaker notes)
        - HTML: .html, .htm (BeautifulSoup/readability → plain text; optional Markdown if enabled)
        - YAML: .yaml, .yml (PyYAML safe_load → formatted text; fallback to plaintext)
        - JSON: .json (json.loads → formatted text; fallback to plaintext)
        - Other/unknown: optional generic fallback (plaintext attempt; binary files give no text)

        Behavior
        --------
        - Returns extracted text as `str`.
        - Cleans up any temporary files it creates.
        - Raises AppException(ErrorKey.FILE_EXTRACT_USAGE) if called without a valid input combination.
        Examples
        --------
        extractor.extract(path="/data/report.pdf")
        extractor.extract(filename="notes.docx", content=blob)
        extractor.extract(file=upload_file)
    """

    # (moved .csv out to delimited handler)
    TEXT_SUFFIXES = {".txt", ".md", ".log", ".jsonl"}
    DELIMITED_SUFFIXES = {".csv", ".tsv", ".tab"}
    # (extend later for .xlsb via pyxlsb if needed)
    EXCEL_SUFFIXES = {".xlsx", ".xls"}
    PPTX_SUFFIXES = {".pptx"}
    HTML_SUFFIXES = {".html", ".htm"}
    YAML_SUFFIXES = {".yaml", ".yml"}
    JSON_SUFFIXES = {".json"}
    WORD_AND_PDF_SUFFIXES = {".pdf", ".docx", ".doc"}
    KNOWN_SUFFIXES = (
        WORD_AND_PDF_SUFFIXES | TEXT_SUFFIXES | DELIMITED_SUFFIXES | EXCEL_SUFFIXES
        | PPTX_SUFFIXES | HTML_SUFFIXES | YAML_SUFFIXES | JSON_SUFFIXES
    )
    # Share of control bytes above which a file of an unknown type counts as binary
    BINARY_CONTROL_BYTE_SHARE = 0.1
    # Share of undecodable characters above which UTF-16 or UTF-32 content counts as binary
    REPLACED_CHARACTER_SHARE = 0.01
    TEXT_CONTROL_CHARACTERS = "\t\n\r\f\b"
    # Text saved as UTF-16 or UTF-32 starts with one of these marks; UTF-32 first, as its mark begins like UTF-16's
    TEXT_BYTE_ORDER_MARKS = (
        (codecs.BOM_UTF32_LE, "utf-32"),
        (codecs.BOM_UTF32_BE, "utf-32"),
        (codecs.BOM_UTF16_LE, "utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16"),
    )


    def __init__(self, options: Optional[ExtractorOptions] = None):
        self.options = options or ExtractorOptions()


    # ---------- Public API ----------

    def extract(self, *, file: Optional[UploadFile] = None, filename: Optional[str] = None,
                content: Optional[bytes] = None,
                path: Optional[str | Path] = None) -> str:
        # Provide either (Path) or (filename and content) or file(UploadFile type).
        if path is not None:
            return self.extract_from_path(path)
        if filename is not None and content is not None:
            if len(content) == 0:
                logger.warning(
                        f"No content provided for {filename}, returning empty string")
                return ""
            return self.extract_from_bytes(filename, content)
        if file is not None:
            return self.extract_from_bytes(file.filename, file.file.read())
        raise AppException(ErrorKey.FILE_EXTRACT_USAGE)


    def extract_from_bytes(self, filename: str, content: bytes) -> str:
        suffix = (Path(filename).suffix or ".bin").lower()

        if suffix == ".pdf" and self.options.strict_pdf_header_check:
            if not self._looks_like_pdf(content[:8]):
                logger.warning(
                        f"[extractor] Not a real PDF for {filename} (head={content[:8]!r}); decoding as text.")
                encoding = self._text_encoding(content[:8192])
                if encoding is None:
                    return ""
                return content.decode(encoding, errors="replace")

        tmp_path: Optional[str] = None
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tmp.write(content)
                tmp.flush()
                tmp_path = tmp.name
            return self._extract_by_suffix(Path(tmp_path))
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass


    def extract_from_path(self, path: str | Path) -> str:
        return self._extract_by_suffix(Path(path))


    # ---------- Routing ----------

    def _extract_by_suffix(self, path: Path) -> str:
        sfx = path.suffix.lower()

        if sfx == ".pdf":
            return self._extract_pdf(path)
        if sfx == ".docx":
            return self._extract_docx(path)
        if sfx == ".doc":
            return self._extract_doc(path)
        if sfx in self.EXCEL_SUFFIXES:
            return self._extract_excel(path)
        if sfx in self.PPTX_SUFFIXES:
            return self._extract_pptx(path)
        if sfx in self.DELIMITED_SUFFIXES:
            return self._extract_delimited(path)
        if sfx in self.HTML_SUFFIXES:
            return self._extract_html(path)
        if sfx in self.YAML_SUFFIXES:
            return self._extract_yaml(path)
        if sfx in self.JSON_SUFFIXES:
            return self._extract_json(path)
        if sfx in self.TEXT_SUFFIXES:
            return self._extract_plaintext(path)

        return self._extract_generic_fallback(path) if self.options.enable_generic_fallback else ""


    # ---------- Concrete extractors ----------

    def _extract_pdf(self, path: Path) -> str:
        txt = ""
        try:
            from pdfminer.high_level import extract_text as pdfminer_extract_text

            txt = pdfminer_extract_text(str(path)) or ""
            logger.info("[extractor] pdf used=pdfminer.six")
        except Exception as e:
            logger.info(f"[extractor] pdfminer failed: {e}")

        if self._is_mostly_pagebreaks(txt) and self.options.ocr.enabled:
            has_tesseract = bool(shutil.which("tesseract"))
            logger.info(
                    f"[extractor] pdf empty; OCR fallback (tesseract={has_tesseract})")
            if has_tesseract:
                try:
                    ocr_txt = self._ocr_pdf(path)
                    if ocr_txt.strip():
                        logger.info("[extractor] pdf used=OCR(pytesseract)")
                        return ocr_txt
                except Exception as e:
                    logger.info(f"[extractor] OCR failed: {e}")

            # Try pdftotext command-line tool
            if shutil.which("pdftotext"):
                try:
                    result = subprocess.run(
                            ["pdftotext", "-layout", str(path), "-"],
                            capture_output=True,
                            text=True,
                            check=True,
                            timeout=30
                            )
                    if result.stdout.strip():
                        logger.info("[extractor] pdf used=pdftotext(subprocess)")
                        return result.stdout
                except Exception as e:
                    logger.info(f"[extractor] pdftotext subprocess failed: {e}")

            # Try pypdf as last resort
            try:
                import pypdf

                reader = pypdf.PdfReader(str(path))
                pages_text = []
                for page in reader.pages:
                    pages_text.append(page.extract_text() or "")
                extracted = "\n".join(pages_text)
                if extracted.strip():
                    logger.info("[extractor] pdf used=pypdf")
                    return extracted
            except Exception as e:
                logger.info(f"[extractor] pypdf failed: {e}")

        return txt


    def _extract_docx(self, path: Path) -> str:
        try:
            import docx2txt

            logger.info("[extractor] docx used=docx2txt")
            return docx2txt.process(str(path)) or ""
        except Exception as e:
            logger.info(f"[extractor] docx2txt failed: {e}")
            # Try as zip with plaintext fallback
            return self._extract_generic_fallback(path)


    def _extract_plaintext(self, path: Path) -> str:
        logger.info("[extractor] used=plaintext")
        with path.open("rb") as handle:
            encoding = self._marked_text_encoding(handle.read(4)) or "utf-8"
        try:
            return path.read_text(encoding=encoding, errors="replace")
        except Exception:
            return path.read_text(encoding="latin-1", errors="replace")


    def _extract_doc(self, path: Path) -> str:
        """Extract text from legacy .doc files using antiword"""
        # Try antiword via subprocess
        if shutil.which("antiword"):
            try:
                result = subprocess.run(
                        ["antiword", str(path)],
                        capture_output=True,
                        text=True,
                        check=True,
                        timeout=30
                        )
                logger.info("[extractor] doc used=antiword(subprocess)")
                return result.stdout
            except subprocess.CalledProcessError as e:
                logger.info(f"[extractor] antiword failed with code {e.returncode}: {e.stderr}")
            except subprocess.TimeoutExpired:
                logger.info("[extractor] antiword timed out")
            except Exception as e:
                logger.info(f"[extractor] antiword failed: {e}")

        # Try catdoc if available
        if shutil.which("catdoc"):
            try:
                result = subprocess.run(
                        ["catdoc", str(path)],
                        capture_output=True,
                        text=True,
                        check=True,
                        timeout=30
                        )
                logger.info("[extractor] doc used=catdoc(subprocess)")
                return result.stdout
            except Exception as e:
                logger.info(f"[extractor] catdoc failed: {e}")

        # Last resort: try as plaintext
        logger.warning("[extractor] No .doc converter available (antiword/catdoc not found)")
        return self._extract_generic_fallback(path)


    def _extract_delimited(self, path: Path) -> str:
        """
        CSV/TSV/TAB → normalized tab-separated text.
        """
        logger.info("[extractor] used=csv(tsv/tab)")
        encodings = ("utf-8", "latin-1")
        sample_bytes = self.options.csv_sniff_limit_bytes

        for enc in encodings:
            try:
                with path.open("r", encoding=enc, errors="replace", newline="") as f:
                    sample = f.read(sample_bytes)
                    f.seek(0)

                    # Try sniffing; fall back to extension-based delimiter
                    delim = None
                    try:
                        dialect = csv.Sniffer().sniff(sample)
                        delim = dialect.delimiter
                    except Exception:
                        sfx = path.suffix.lower()
                        if sfx == ".tsv" or sfx == ".tab":
                            delim = "\t"
                        else:
                            delim = ","

                    reader = csv.reader(f, delimiter=delim)
                    lines = []
                    max_rows = self.options.delimited_max_rows
                    for i, row in enumerate(reader):
                        if max_rows is not None and i >= max_rows:
                            break
                        lines.append(self.options.output_cell_sep.join(
                                self._fmt_cell(v) for v in row))
                    return self.options.output_row_sep.join(lines)
            except Exception as e:
                logger.info(
                        f"[extractor] CSV read with encoding={enc} failed: {e}")
        return ""


    def _extract_excel(self, path: Path) -> str:
        sfx = path.suffix.lower()
        out_parts: list[str] = []
        rows_cap = self.options.excel_max_rows_per_sheet

        if sfx == ".xlsx":
            try:
                from openpyxl import load_workbook

                wb = load_workbook(filename=str(
                        path), read_only=True, data_only=True)
                for ws in wb.worksheets:
                    if self.options.include_sheet_headers:
                        out_parts.append(f"## Sheet: {ws.title}")
                    count = 0
                    for row in ws.iter_rows(values_only=True):
                        if rows_cap is not None and count >= rows_cap:
                            break
                        out_parts.append(self.options.output_cell_sep.join(
                                self._fmt_cell(v) for v in row))
                        count += 1
                logger.info("[extractor] xlsx used=openpyxl")
                return self.options.output_row_sep.join(out_parts)
            except Exception as e:
                logger.info(f"[extractor] openpyxl failed: {e}")

        if sfx == ".xls":
            try:
                import xlrd  # xlrd<2.0 supports .xls

                book = xlrd.open_workbook(str(path))
                for sheet in book.sheets():
                    if self.options.include_sheet_headers:
                        out_parts.append(f"## Sheet: {sheet.name}")
                    count = 0
                    for r in range(sheet.nrows):
                        if rows_cap is not None and count >= rows_cap:
                            break
                        vals = []
                        for c in range(sheet.ncols):
                            vals.append(self._fmt_cell(sheet.cell_value(r, c)))
                        out_parts.append(
                                self.options.output_cell_sep.join(vals))
                        count += 1
                logger.info("[extractor] xls used=xlrd")
                return self.options.output_row_sep.join(out_parts)
            except Exception as e:
                logger.info(f"[extractor] xlrd failed: {e}")

        # If both failed, return empty (spreadsheets need specialized libraries)
        logger.warning(f"[extractor] Unable to extract Excel file: {path}")
        return ""


    def _extract_pptx(self, path: Path) -> str:
        """PowerPoint → the text of each slide (text boxes, tables, grouped shapes) and its speaker notes."""
        limits = DeckLimits(
            max_parts=self.options.pptx_max_parts,
            max_index_bytes=self.options.pptx_max_index_bytes,
            max_xml_bytes=self.options.pptx_max_xml_unpacked_bytes,
            max_elements=self.options.pptx_max_xml_elements,
        )
        try:
            return deck_text(path, limits)
        except FileTooLargeToReadError:
            logger.warning(f"[extractor] PowerPoint file {path} is beyond the size limits; not read")
            raise


    def _extract_html(self, path: Path) -> str:
        """
        HTML/HTM → clean text (or Markdown if enabled and available).
        Strategy:
          - Try readability-lxml to isolate main content (optional)
          - Parse with BeautifulSoup; drop scripts/styles/noscript
          - Optionally keep links as "text (URL)" or emit Markdown via html2text/markdownify
        """
        raw = path.read_bytes()

        # Try robust decoding first (BeautifulSoup's UnicodeDammit is great at this)
        try:
            from bs4 import UnicodeDammit

            decoded = UnicodeDammit(raw).unicode_markup or raw.decode(
                    "utf-8", errors="replace")
        except Exception:
            decoded = raw.decode("utf-8", errors="replace")
        html_to_parse = decoded

        try:
            import html2text

            h = html2text.HTML2Text()
            h.ignore_links = not self.options.html_preserve_links
            h.ignore_images = True
            h.body_width = 0  # no hard wraps
            md = h.handle(html_to_parse or "")
            return self._normalize_whitespace(md)
        except Exception as e:
            logger.info(f"[extractor] html2text failed: {e}")

        # Plain-text extraction via BeautifulSoup
        try:
            from bs4 import BeautifulSoup

            # Prefer lxml if installed; fallback to html.parser
            parser = "lxml"
            try:
                import lxml  # noqa: F401
            except Exception:
                parser = "html.parser"

            soup = BeautifulSoup(html_to_parse or "", parser)

            # Remove non-text elements
            for tag in soup(["script", "style", "noscript", "template", "meta", "link", "iframe"]):
                tag.decompose()

            # Optionally preserve anchor targets (when not using Markdown)
            if self.options.html_preserve_links:
                for a in soup.find_all("a"):
                    href = (a.get("href") or "").strip()
                    text = a.get_text(strip=True)
                    # Replace link node with "text (URL)" or just URL if no text
                    if href:
                        repl = f"{text} ({href})" if text else href
                        a.replace_with(repl)
                    else:
                        a.replace_with(text)

            # Replace <br> with newlines to avoid run-on lines
            for br in soup.find_all("br"):
                br.replace_with(self.options.html_block_separator)

            # Get text with chosen block separator
            text = soup.get_text(separator=self.options.html_block_separator)

            return self._normalize_whitespace(text)
        except Exception as e:
            logger.info(f"[extractor] BeautifulSoup html parsing failed: {e}")
            # last resort: strip tags naively
            stripped = re.sub(r"<[^>]+>", " ", html_to_parse or "")
            return self._normalize_whitespace(stripped)


    def _extract_yaml(self, path: Path) -> str:
        """
        YAML → formatted text representation.
        Parses YAML and converts it to a readable string format.
        """
        logger.info("[extractor] used=yaml")
        try:
            import yaml

            # Try UTF-8 first, fall back to latin-1
            try:
                content = path.read_text(encoding="utf-8", errors="replace")
            except Exception:
                content = path.read_text(encoding="latin-1", errors="replace")

            # Parse YAML
            data = yaml.safe_load(content)

            # Convert to formatted string
            if data is None:
                return ""

            # Use yaml.dump for clean formatting
            return yaml.dump(data, default_flow_style=False, allow_unicode=True, sort_keys=False)

        except Exception as e:
            logger.info(
                    f"[extractor] yaml parsing failed: {e}, falling back to plaintext")
            # Fallback to plaintext if YAML parsing fails
            return self._extract_plaintext(path)


    def _extract_json(self, path: Path) -> str:
        """
        JSON → formatted text representation.
        Parses JSON and converts it to a readable string format.
        """
        logger.info("[extractor] used=json")
        try:
            import json

            # Try UTF-8 first, fall back to latin-1
            try:
                content = path.read_text(encoding="utf-8", errors="replace")
            except Exception:
                content = path.read_text(encoding="latin-1", errors="replace")

            # Parse JSON
            data = json.loads(content)

            # Convert to formatted string with indentation
            return json.dumps(data, indent=2, ensure_ascii=False)

        except Exception as e:
            logger.info(
                    f"[extractor] json parsing failed: {e}, falling back to plaintext")
            # Fallback to plaintext if JSON parsing fails
            return self._extract_plaintext(path)


    # Small helper to collapse excessive whitespace/newlines

    def _normalize_whitespace(self, s: str) -> str:
        s = re.sub(r"[ \t]+\n", "\n", s)  # trailing spaces before newlines
        s = re.sub(r"\n{3,}", "\n\n", s)  # collapse 3+ blank lines to 2
        s = re.sub(r"[ \t]{2,}", " ", s)  # collapse runs of spaces/tabs
        return s.strip()


    def _extract_generic_fallback(self, path: Path) -> str:
        """
        Generic fallback for unknown file types.
        Attempts to read as plaintext.
        """
        if not self.options.enable_generic_fallback:
            return ""

        logger.info("[extractor] used=generic_fallback(plaintext)")
        try:
            with path.open("rb") as handle:
                sample = handle.read(8192)
        except OSError as e:
            logger.info(f"[extractor] generic fallback failed: {e}")
            return ""
        encoding = self._text_encoding(sample)
        if encoding is None:
            logger.info(f"[extractor] {path.suffix or 'file without extension'} looks binary; no text read")
            return ""
        try:
            return path.read_text(encoding=encoding, errors="replace")
        except Exception:
            try:
                # Try reading as latin-1
                return path.read_text(encoding="latin-1", errors="replace")
            except Exception as e:
                logger.info(f"[extractor] generic fallback failed: {e}")
                return ""


    # ---------- Helpers ----------

    @staticmethod
    def _looks_like_pdf(head8: bytes) -> bool:
        return head8.startswith(b"%PDF-")


    @classmethod
    def _text_encoding(cls, sample: bytes) -> Optional[str]:
        """The encoding to read the content with: its byte-order mark's, else UTF-8; None when it is not text."""
        marked_encoding = cls._marked_text_encoding(sample)
        if marked_encoding is None:
            return None if cls._looks_binary(sample) else "utf-8"
        decoded = sample.decode(marked_encoding, errors="replace")
        return None if cls._looks_binary_text(decoded) else marked_encoding


    @classmethod
    def _marked_text_encoding(cls, sample: bytes) -> Optional[str]:
        """The encoding named by the byte-order mark the sample starts with, if any."""
        for mark, encoding in cls.TEXT_BYTE_ORDER_MARKS:
            if sample.startswith(mark):
                return encoding
        return None


    @classmethod
    def _looks_binary_text(cls, text: str) -> bool:
        """True for decoded content that is not text: a zero character, many undecodable or many control characters."""
        if "\x00" in text:
            return True
        # the sample may end partway through a character
        whole_characters = text[:-1]
        replaced = whole_characters.count("\ufffd")
        controls = sum(1 for char in whole_characters if cls._is_control_character(char))
        has_many_replaced = replaced > len(text) * cls.REPLACED_CHARACTER_SHARE
        has_many_controls = controls > len(text) * cls.BINARY_CONTROL_BYTE_SHARE
        return has_many_replaced or has_many_controls


    @classmethod
    def _is_control_character(cls, char: str) -> bool:
        return char < " " and char not in cls.TEXT_CONTROL_CHARACTERS


    @classmethod
    def _looks_binary(cls, sample: bytes) -> bool:
        """True for content that is not text: a zero byte, or many control bytes other than whitespace."""
        if b"\x00" in sample:
            return True
        control_bytes = sum(1 for byte in sample if byte < 32 and byte not in b"\t\n\r\f\b")
        return bool(sample) and control_bytes / len(sample) > cls.BINARY_CONTROL_BYTE_SHARE


    @staticmethod
    def _is_mostly_pagebreaks(s: str) -> bool:
        return len(s.strip().replace("\x0c", "")) < 10


    def _ocr_pdf(self, pdf_path: Path) -> str:
        import pytesseract
        from PIL import Image
        import io

        texts: list[str] = []
        pages = _rendered_pages(pdf_path, self.options.ocr.dpi, self.options.ocr.max_pages)
        try:
            for png in pages:
                img = Image.open(io.BytesIO(png))
                texts.append(pytesseract.image_to_string(img, lang=self.options.ocr.lang))
        finally:
            pages.close()
        return "\n".join(texts)


    @staticmethod
    def _fmt_cell(v) -> str:
        if v is None:
            return ""
        if isinstance(v, (datetime, date)):
            return v.isoformat()
        return str(v)


def reads_extension(extension: str) -> bool:
    """Whether files with this extension (e.g. ".pptx") have a reader of their own."""
    return extension.lower() in FileTextExtractor.KNOWN_SUFFIXES


def reads_file_type(filename: str) -> bool:
    """Whether files with this name's extension have a reader of their own."""
    return reads_extension(Path(filename).suffix)


class FileExtractor:
    """Handles extraction of text content from various file formats"""


    @staticmethod
    def extract_from_pdf(file_path: str) -> str:
        """Extract text from PDF files"""
        try:
            text = FileTextExtractor().extract(path=file_path)
            return text.strip()
        except Exception as e:
            logger.error(f"Error extracting from PDF: {str(e)}")
            return ""


    @staticmethod
    def extract_from_docx(file_path: str) -> str:
        """Extract text from DOCX files"""
        try:
            text = FileTextExtractor().extract(path=file_path)
            return text.strip()
        except Exception as e:
            logger.error(f"Error extracting from DOCX: {str(e)}")
            return ""


    @staticmethod
    def extract_from_image(file_path: str) -> str:
        """Extract text from image files using OCR"""
        try:
            from PIL import Image
            import pytesseract

            image = Image.open(file_path)
            text = pytesseract.image_to_string(image)
            return text.strip()
        except Exception as e:
            logger.error(f"Error extracting from image: {str(e)}")
            return ""

    @staticmethod
    def extract_from_image_bytes(content: bytes) -> str:
        """Extract text from image bytes using OCR"""
        try:
            from io import BytesIO
            from PIL import Image
            import pytesseract

            image = Image.open(BytesIO(content))
            text = pytesseract.image_to_string(image)
            return text.strip()
        except Exception as e:
            logger.error(f"Error extracting from image: {str(e)}")
            return ""


    @staticmethod
    def extract_from_txt(file_path: str) -> str:
        """Extract text from plain text files"""
        try:
            text = FileTextExtractor().extract(path=file_path)
            return text.strip()
        except Exception as e:
            logger.error(f"Error extracting from text file: {str(e)}")
            return ""