"""Reads the text of a PowerPoint (.pptx) file one XML element at a time, within fixed limits."""

import codecs
import io
import logging
import posixpath
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from xml.etree import ElementTree

from app.modules.data.load_result import FileTooLargeToReadError

logger = logging.getLogger(__name__)

DRAWING = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
PRESENTATION = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
RELATIONSHIP_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
RELATIONSHIP = "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship"
MAIN_DOCUMENT_TYPE = "/officeDocument"
SLIDE_TYPE = "/slide"
NOTES_TYPE = "/notesSlide"
NOTES_BODY = "body"
TEXT_BODIES = (PRESENTATION + "txBody", DRAWING + "txBody")
SHAPE = PRESENTATION + "sp"
PLACEHOLDER = PRESENTATION + "ph"
SLIDE_ID = PRESENTATION + "sldId"
PARAGRAPH = DRAWING + "p"
TEXT_RUN = DRAWING + "t"
LINE_BREAK = DRAWING + "br"
TABLE = DRAWING + "tbl"
TABLE_ROW = DRAWING + "tr"
TABLE_CELL = DRAWING + "tc"
READABLE_COMPRESSION = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
ENCRYPTED_FLAG = 0x1
CHUNK_BYTES = 64 * 1024
# Real PowerPoint namespace names are under 100 characters; every element name the parser builds repeats one
MAX_NAMESPACE_CHARS = 200
# A tag or a piece of text is the stretch between two '<'; the parser holds one such stretch whole, so it is capped
MAX_BYTES_BETWEEN_TAGS = 1024 * 1024
# The XML declaration starts the part, or follows a UTF-8 byte-order mark; no other '<?' belongs in a PowerPoint part
DECLARATION_OFFSETS = (0, len(codecs.BOM_UTF8))
DECLARATION_STARTS = (b"<?xml ", b"<?xml\t", b"<?xml\r", b"<?xml\n")
DECLARATION_START_BYTES = 6
# Part names longer than this are not real links; names in log text are cut to the shorter length
MAX_LINK_TARGET_CHARS = 1024
LOGGED_NAME_CHARS = 100
LOGGED_ERROR_CHARS = 200


@dataclass(frozen=True)
class DeckLimits:
    max_parts: int
    max_index_bytes: int
    max_xml_bytes: int
    max_elements: int


def _short(text) -> str:
    text = str(text)
    return text if len(text) <= LOGGED_NAME_CHARS else f"{text[:LOGGED_NAME_CHARS]}..."


def _short_error(error: Exception) -> str:
    return str(error)[:LOGGED_ERROR_CHARS]


class UnreadablePart(Exception):
    """A part that cannot be read as a PowerPoint part; the deck is read without it."""


class _Budget:
    """What may still be read from one deck; going over it refuses the whole deck as too large."""

    def __init__(self, limits: DeckLimits):
        self.xml_bytes_left = limits.max_xml_bytes
        self.elements_left = limits.max_elements
        # every link points at a part, so a links file never needs more entries than the file has parts
        self.max_links = limits.max_parts

    def spend_bytes(self, count: int) -> None:
        self.xml_bytes_left -= count
        if self.xml_bytes_left < 0:
            raise FileTooLargeToReadError()

    def spend_elements(self, count: int) -> None:
        self.elements_left -= count
        if self.elements_left < 0:
            raise FileTooLargeToReadError()


class _SkippedParts:
    """The parts not read, or read only up to a fault, logged as one line for the deck."""

    def __init__(self):
        self.count = 0
        self.first = ""

    def add(self, name: str, error: Exception) -> None:
        if not self.count:
            self.first = f"{_short(name)}: {_short_error(error)}"
        self.count += 1

    def log(self, path: Path) -> None:
        if self.count:
            logger.info(f"[extractor] PowerPoint file {path}: {self.count} parts not fully read, first {self.first}")


def deck_text(path: Path, limits: DeckLimits) -> str:
    """The text of each slide and its notes as '## Slide n' sections; raises FileTooLargeToReadError over a limit."""
    index = _index_size(path)
    if index is None:
        logger.warning(f"[extractor] PowerPoint file {path} is not a readable zip file")
        return ""
    part_count, index_bytes = index
    if part_count > limits.max_parts or index_bytes > limits.max_index_bytes:
        raise FileTooLargeToReadError()
    try:
        with zipfile.ZipFile(path) as archive:
            return _archive_text(archive, path, limits)
    except FileTooLargeToReadError:
        raise
    except Exception as e:
        logger.warning(f"[extractor] Unable to read PowerPoint file {path}: {_short_error(e)}")
        return ""


def _index_size(path: Path) -> Optional[tuple[int, int]]:
    """The part count and zip index size from the file's end record, before the index is read."""
    try:
        with open(path, "rb") as handle:
            end_record = zipfile._EndRecData(handle)
    except Exception:
        return None
    if end_record is None:
        return None
    return end_record[zipfile._ECD_ENTRIES_TOTAL], end_record[zipfile._ECD_SIZE]


def _archive_text(archive: zipfile.ZipFile, path: Path, limits: DeckLimits) -> str:
    names = [part.filename for part in archive.infolist()]
    if len(names) > limits.max_parts:
        raise FileTooLargeToReadError()
    if len(set(names)) < len(names):
        logger.warning(f"[extractor] PowerPoint file {path} repeats part names; not read")
        return ""
    budget = _Budget(limits)
    presentation_name = _related_names(archive, "", MAIN_DOCUMENT_TYPE, budget)[0]
    slide_names = _slide_names(archive, presentation_name, budget)
    lists_more_slides_than_parts = len(set(slide_names)) > len(names)
    if lists_more_slides_than_parts:
        raise FileTooLargeToReadError()
    skipped = _SkippedParts()
    texts = _slide_texts(archive, slide_names, budget, skipped)
    skipped.log(path)
    return "\n\n".join(text for text in texts if text)


def _slide_names(archive: zipfile.ZipFile, presentation_name: str, budget: _Budget) -> list[str]:
    """The slide parts in the order the deck lists them."""
    slide_list = _SlideListTarget(budget)
    try:
        _parse(archive, presentation_name, slide_list, budget)
    except FileTooLargeToReadError:
        raise
    except Exception as e:
        logger.info(f"[extractor] PowerPoint slide list ends early, keeping the slides before it: {_short_error(e)}")
    listed_ids = slide_list.slide_ids
    slide_by_id = dict(_relationships(archive, presentation_name, SLIDE_TYPE, budget))
    return [slide_by_id[rel_id] for rel_id in listed_ids if rel_id in slide_by_id]


def _slide_texts(
    archive: zipfile.ZipFile, slide_names: list[str], budget: _Budget, skipped: _SkippedParts
) -> list[str]:
    """The text of each slide, each slide and each notes page read once, whatever the deck lists."""
    texts: list[str] = []
    read_parts: set[str] = set()
    for slide_name in slide_names:
        if slide_name in read_parts:
            continue
        read_parts.add(slide_name)
        lines = _part_lines(archive, slide_name, budget, skipped, notes_only=False)
        notes = _notes_text(archive, slide_name, budget, skipped, read_parts)
        if notes:
            lines.append(f"Notes: {notes}")
        number = len(texts) + 1
        texts.append("\n".join([f"## Slide {number}", *lines]) if lines else "")
    return texts


def _notes_text(
    archive: zipfile.ZipFile, slide_name: str, budget: _Budget, skipped: _SkippedParts, read_parts: set[str]
) -> str:
    """The slide's speaker notes, unless another slide already shared the same notes page."""
    try:
        notes_names = _related_names(archive, slide_name, NOTES_TYPE, budget)
    except FileTooLargeToReadError:
        raise
    except Exception as e:
        skipped.add(f"links of {slide_name}", e)
        return ""
    if not notes_names:
        return ""
    notes_name = notes_names[0]
    if notes_name in read_parts:
        return ""
    read_parts.add(notes_name)
    lines = _part_lines(archive, notes_name, budget, skipped, notes_only=True)
    return lines[0] if lines else ""


def _part_lines(
    archive: zipfile.ZipFile, name: str, budget: _Budget, skipped: _SkippedParts, notes_only: bool
) -> list[str]:
    """The text of each shape of a slide or notes page; when the part breaks partway, the text read before is kept."""
    target = _ShapeTextTarget(budget, notes_only)
    try:
        _parse(archive, name, target, budget)
    except FileTooLargeToReadError:
        raise
    except Exception as e:
        skipped.add(name, e)
    return target.lines


def _related_names(archive: zipfile.ZipFile, source: str, relation_type: str, budget: _Budget) -> list[str]:
    return [name for _, name in _relationships(archive, source, relation_type, budget)]


def _relationships(archive: zipfile.ZipFile, source: str, relation_type: str, budget: _Budget) -> list[tuple[str, str]]:
    """(id, part name) of the source part's links of one type, read from its relationships part."""
    folder, file_name = posixpath.split(source)
    rels_name = posixpath.join(folder, "_rels", f"{file_name}.rels")
    links = _parse(archive, rels_name, _RelationshipsTarget(budget), budget)
    return [
        (rel_id, _resolve(folder, target))
        for rel_id, link_type, target, is_external in links
        if link_type.endswith(relation_type) and not is_external
    ]


def _resolve(folder: str, target: str) -> str:
    joined = target.lstrip("/") if target.startswith("/") else posixpath.join(folder, target)
    return posixpath.normpath(joined).lstrip("/")


def _parse(archive: zipfile.ZipFile, name: str, target, budget: _Budget):
    """Feed one part to a streaming parser in small pieces, each counted against the deck's limits."""
    try:
        part = archive.getinfo(name)
    except KeyError as e:
        raise UnreadablePart(f"no part {_short(name)}") from e
    is_encrypted = bool(part.flag_bits & ENCRYPTED_FLAG)
    if is_encrypted or part.compress_type not in READABLE_COMPRESSION:
        raise UnreadablePart(f"part {_short(name)} is encrypted or uses an unsupported compression")
    if part.file_size > budget.xml_bytes_left:
        raise FileTooLargeToReadError()
    # PowerPoint writes its parts in UTF-8; reading them only as UTF-8 also makes every '<' byte a real '<'.
    # The standard library parser keeps no names between parsers, so a deck leaves no memory behind.
    parser = ElementTree.XMLParser(target=target, encoding="utf-8")
    markup = _PlainMarkupOnly()
    stretch = _StretchWithoutTag()
    with archive.open(part) as handle:
        while chunk := handle.read(CHUNK_BYTES):
            budget.spend_bytes(len(chunk))
            markup.check(chunk)
            stretch.add(chunk)
            parser.feed(chunk)
    return parser.close()


class _PlainMarkupOnly:
    """Refuses parts not in UTF-8, comments, CDATA, document types and processing instructions; PowerPoint writes none."""

    def __init__(self):
        self.bytes_before = 0
        self.last_byte = b""

    def check(self, chunk: bytes) -> None:
        window = self.last_byte + chunk
        window_start = self.bytes_before - len(self.last_byte)
        # XML never holds a zero byte in UTF-8, and always does in UTF-16 or UTF-32, which the parser would still read
        if b"\x00" in chunk:
            raise UnreadablePart("a PowerPoint part is always saved as UTF-8")
        if b"<!" in window:
            raise UnreadablePart("a PowerPoint part never holds comments, CDATA or a document type")
        instruction = window.find(b"<?")
        while instruction >= 0:
            if not self._is_declaration(window, instruction, window_start):
                raise UnreadablePart("a PowerPoint part never holds processing instructions")
            instruction = window.find(b"<?", instruction + 1)
        self.bytes_before += len(chunk)
        self.last_byte = chunk[-1:]

    @staticmethod
    def _is_declaration(window: bytes, position: int, window_start: int) -> bool:
        is_at_start = window_start + position in DECLARATION_OFFSETS
        return is_at_start and window[position:position + DECLARATION_START_BYTES] in DECLARATION_STARTS


class _StretchWithoutTag:
    """Tracks the bytes since the last '<'; a stretch over the cap refuses the deck before the parser holds it whole."""

    def __init__(self):
        self.length = 0

    def add(self, chunk: bytes) -> None:
        first_tag = chunk.find(b"<")
        if first_tag < 0:
            self.length += len(chunk)
        else:
            self._check(self.length + first_tag)
            self.length = len(chunk) - chunk.rfind(b"<") - 1
        self._check(self.length)

    @staticmethod
    def _check(length: int) -> None:
        if length > MAX_BYTES_BETWEEN_TAGS:
            raise FileTooLargeToReadError()


class _CountingTarget:
    """Counts every element against the deck's limit and refuses parts that declare a document type."""

    def __init__(self, budget: _Budget):
        self.budget = budget

    def doctype(self, *_):
        raise UnreadablePart("a PowerPoint part never declares a document type")

    def start_ns(self, prefix, uri):
        self.budget.spend_elements(1)
        if len(uri) > MAX_NAMESPACE_CHARS:
            raise UnreadablePart("a PowerPoint part never declares a namespace this long")

    def start(self, tag, attrib):
        self.budget.spend_elements(1 + len(attrib))

    def end(self, tag):
        pass

    def data(self, text):
        self.budget.spend_elements(1)

    def close(self):
        return None


class _RelationshipsTarget(_CountingTarget):
    def __init__(self, budget: _Budget):
        super().__init__(budget)
        self.links: list[tuple[str, str, str, bool]] = []

    def start(self, tag, attrib):
        super().start(tag, attrib)
        if tag == RELATIONSHIP:
            if len(self.links) >= self.budget.max_links:
                raise FileTooLargeToReadError()
            target = attrib.get("Target", "")
            if len(target) > MAX_LINK_TARGET_CHARS:
                return
            is_external = attrib.get("TargetMode") == "External"
            self.links.append((attrib.get("Id", ""), attrib.get("Type", ""), target, is_external))

    def close(self):
        return self.links


class _SlideListTarget(_CountingTarget):
    def __init__(self, budget: _Budget):
        super().__init__(budget)
        self.slide_ids: list[str] = []

    def start(self, tag, attrib):
        super().start(tag, attrib)
        if tag == SLIDE_ID:
            if len(self.slide_ids) >= self.budget.max_links:
                raise FileTooLargeToReadError()
            self.slide_ids.append(attrib.get(RELATIONSHIP_ID, ""))

    def close(self):
        return self.slide_ids


class _ShapeTextTarget(_CountingTarget):
    """The text of each shape in document order, tables as tab-separated rows; on a notes page, the notes body only."""

    def __init__(self, budget: _Budget, notes_only: bool):
        super().__init__(budget)
        self.notes_only = notes_only
        self.lines: list[str] = []
        self._bodies: list[list[str]] = []
        self._paragraph: Optional[io.StringIO] = None
        self._in_text = False
        self._run_chars = 0
        self._tables: list[list[str]] = []
        self._rows: list[list[str]] = []
        self._cells: list[list[str]] = []
        self._shape_is_notes_body = False

    def start(self, tag, attrib):
        self.budget.spend_elements(1 + len(attrib))
        if tag == SHAPE:
            self._shape_is_notes_body = False
        elif tag == PLACEHOLDER:
            self._shape_is_notes_body = attrib.get("type") == NOTES_BODY
        elif tag in TEXT_BODIES:
            self._bodies.append([])
        elif tag == PARAGRAPH:
            if self._bodies:
                self._paragraph = io.StringIO()
        elif tag == TEXT_RUN:
            self._in_text = True
            self._run_chars = 0
        elif tag == LINE_BREAK:
            if self._paragraph is not None:
                self._paragraph.write("\n")
        elif tag == TABLE:
            self._tables.append([])
        elif tag == TABLE_ROW:
            if self._tables:
                self._rows.append([])
        elif tag == TABLE_CELL:
            if self._rows:
                self._cells.append([])

    def data(self, text):
        self.budget.spend_elements(1)
        if self._in_text and self._paragraph is not None:
            self._run_chars += len(text)
            if self._run_chars > MAX_BYTES_BETWEEN_TAGS:
                raise FileTooLargeToReadError()
            self._paragraph.write(text)

    def end(self, tag):
        if tag == TEXT_RUN:
            self._in_text = False
        elif tag == PARAGRAPH:
            if self._paragraph is not None:
                self._bodies[-1].append(self._paragraph.getvalue())
                self._paragraph = None
        elif tag in TEXT_BODIES:
            if self._bodies:
                self._end_text_body(_clean("\n".join(self._bodies.pop())))
        elif tag == TABLE_CELL:
            if self._rows:
                self._rows[-1].append(" ".join(self._cells.pop()))
        elif tag == TABLE_ROW:
            if self._tables:
                self._tables[-1].append("\t".join(self._rows.pop()))
        elif tag == TABLE:
            if self._tables:
                self._end_table("\n".join(self._tables.pop()))

    def _end_text_body(self, text: str) -> None:
        if self._cells:
            self._cells[-1].append(text)
            return
        is_kept = bool(text) and (self._shape_is_notes_body or not self.notes_only)
        if is_kept:
            self.lines.append(text)

    def _end_table(self, text: str) -> None:
        has_text = bool(text.strip())
        if has_text and not self.notes_only:
            self.lines.append(text)


def _clean(text: str) -> str:
    # PowerPoint can store a line break inside a paragraph as a vertical tab
    return text.replace("\v", "\n").strip()
