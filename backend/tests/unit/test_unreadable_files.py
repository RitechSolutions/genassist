"""Files the knowledge base cannot read are reported, not stored as garbage text; PowerPoint files are read."""

import codecs
import contextvars
import io
import os
import pickle
import re
import struct
import threading
import time
import zipfile
import zlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from app.modules.data import manager as manager_module
from app.modules.data.load_result import FileTooLargeToReadError, indexing_outcome
from app.modules.data.manager import AgentRAGServiceManager
from app.modules.data.utils import FileTextExtractor
from app.modules.data.utils import file_extractor as file_extractor_module
from app.modules.data.utils.file_extractor import ExtractorOptions, reads_file_type

KB_ID = "33333333-3333-3333-3333-333333333333"
OLD_POWERPOINT_BYTES = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 512 + b"Acme opening hours"
PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + bytes(range(256))


def _deck(path, *, with_text=True):
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    if with_text:
        slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = "Acme opening hours"
        group = slide.shapes.add_group_shape()
        group.shapes.add_textbox(Inches(1), Inches(2), Inches(4), Inches(1)).text_frame.text = "Saturday 9:00 to 13:00"
        table = slide.shapes.add_table(2, 2, Inches(1), Inches(3), Inches(4), Inches(1)).table
        for row, values in enumerate([("Day", "Hours"), ("Sunday", "Closed")]):
            for column, value in enumerate(values):
                table.cell(row, column).text = value
        slide.notes_slide.notes_text_frame.text = "Mention the holiday hours"
    presentation.save(str(path))
    return path


def test_powerpoint_text_tables_grouped_shapes_and_notes_are_read(tmp_path):
    text = FileTextExtractor().extract(path=_deck(tmp_path / "hours.pptx"))

    assert text.splitlines()[0] == "## Slide 1"
    assert "Acme opening hours" in text
    assert "Saturday 9:00 to 13:00" in text
    assert "Day\tHours\nSunday\tClosed" in text
    assert "Notes: Mention the holiday hours" in text


def test_powerpoint_without_text_gives_no_text(tmp_path):
    assert FileTextExtractor().extract(path=_deck(tmp_path / "pictures.pptx", with_text=False)) == ""


def test_damaged_powerpoint_gives_no_text(tmp_path):
    damaged = tmp_path / "damaged.pptx"
    damaged.write_bytes(b"not a zip file")

    assert FileTextExtractor().extract(path=damaged) == ""


def test_line_breaks_inside_a_paragraph_become_new_lines(tmp_path):
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = "Opening hours\vMon to Fri"
    presentation.save(str(tmp_path / "hours.pptx"))

    text = FileTextExtractor().extract(path=tmp_path / "hours.pptx")

    assert "Opening hours\nMon to Fri" in text
    assert "\v" not in text


def _deck_with_a_shape_without_geometry(path):
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = "Acme opening hours"
    odd = slide.shapes.add_textbox(Inches(1), Inches(2), Inches(4), Inches(1))
    odd.text_frame.text = "Shape without geometry"
    odd._element.nvSpPr.cNvSpPr.attrib.pop("txBox", None)
    geometry = odd._element.spPr.prstGeom
    geometry.getparent().remove(geometry)
    presentation.save(str(path))
    return path


def test_a_shape_without_geometry_is_read(tmp_path):
    path = _deck_with_a_shape_without_geometry(tmp_path / "hours.pptx")
    with pytest.raises(NotImplementedError):
        _ = list(Presentation(str(path)).slides[0].shapes)[1].shape_type

    text = FileTextExtractor().extract(path=path)

    assert "Acme opening hours" in text and "Shape without geometry" in text


def _with_part_replaced(deck, target, part_name, change):
    return _rewritten(deck, target, lambda name, data: [(name, change(data) if name == part_name else data)])


def test_a_slide_that_breaks_partway_keeps_the_text_read_before_and_its_notes(tmp_path):
    broken = _with_part_replaced(
        _deck(tmp_path / "hours.pptx"), tmp_path / "broken.pptx", "ppt/slides/slide1.xml",
        lambda data: data.replace(b"<p:grpSp>", b"<p:grpSp><&>", 1),
    )

    text = FileTextExtractor().extract(path=broken)

    assert "Acme opening hours" in text and "Notes: Mention the holiday hours" in text
    assert "Saturday 9:00 to 13:00" not in text


def _deck_with_an_unknown_placeholder(path):
    presentation = Presentation()
    broken = presentation.slides.add_slide(presentation.slide_layouts[1])
    broken.placeholders[0].text_frame.text = "Draft title"
    broken.notes_slide.notes_text_frame.text = "Holiday hours follow"
    broken.placeholders[1]._element.nvSpPr.nvPr.ph.set("type", "bogus")
    readable = presentation.slides.add_slide(presentation.slide_layouts[6])
    readable.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = "Acme opening hours"
    presentation.save(str(path))
    return path


def test_shapes_the_library_cannot_read_are_skipped_and_the_notes_and_other_slides_are_kept(tmp_path):
    path = _deck_with_an_unknown_placeholder(tmp_path / "hours.pptx")
    with pytest.raises(ValueError):
        list(Presentation(str(path)).slides[0].shapes)

    text = FileTextExtractor().extract(path=path)

    assert text == "## Slide 1\nDraft title\nNotes: Holiday hours follow\n\n## Slide 2\nAcme opening hours"


def test_unreadable_notes_keep_the_slide_text(tmp_path):
    broken = _with_part_replaced(
        _deck(tmp_path / "hours.pptx"), tmp_path / "broken-notes.pptx", "ppt/notesSlides/notesSlide1.xml",
        lambda data: b"not xml",
    )

    text = FileTextExtractor().extract(path=broken)

    assert "Acme opening hours" in text and "Notes:" not in text


def test_a_damaged_zip_index_gives_no_text(tmp_path):
    deck_bytes = bytearray(_deck(tmp_path / "hours.pptx").read_bytes())
    index_entry = deck_bytes.index(b"PK\x01\x02")
    deck_bytes[index_entry + 6] = 110
    damaged = tmp_path / "damaged-index.pptx"
    damaged.write_bytes(bytes(deck_bytes))
    with pytest.raises(NotImplementedError):
        zipfile.ZipFile(damaged)

    assert FileTextExtractor().extract(path=damaged) == ""


def _deck_with_picture(tmp_path):
    picture = tmp_path / "noise.png"
    Image.frombytes("L", (600, 600), os.urandom(360_000)).save(picture)
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = "Acme opening hours"
    slide.shapes.add_picture(str(picture), Inches(1), Inches(2))
    deck = tmp_path / "with-picture.pptx"
    presentation.save(str(deck))
    return deck


def _opened_parts():
    """Patches the zip reader to record which parts are opened."""
    opened = []
    open_part = zipfile.ZipFile.open

    def recording_open(archive, name, *args, **kwargs):
        opened.append(getattr(name, "filename", name))
        return open_part(archive, name, *args, **kwargs)

    return opened, patch.object(zipfile.ZipFile, "open", recording_open)


def test_pictures_are_never_opened_and_the_text_is_read(tmp_path):
    deck = _deck_with_picture(tmp_path)
    opened, recording = _opened_parts()

    with recording:
        text = FileTextExtractor().extract(path=deck)

    assert "Acme opening hours" in text
    assert opened and not [name for name in opened if name.startswith("ppt/media/")]


def test_the_xml_limit_counts_the_parts_that_are_read_and_not_the_pictures(tmp_path):
    deck = _deck_with_picture(tmp_path)
    opened, recording = _opened_parts()
    with recording:
        FileTextExtractor().extract(path=deck)
    with zipfile.ZipFile(deck) as archive:
        read_bytes = sum(archive.getinfo(name).file_size for name in set(opened))
        picture_bytes = sum(part.file_size for part in archive.infolist() if part.filename.startswith("ppt/media/"))

    at_the_limit = FileTextExtractor(ExtractorOptions(pptx_max_xml_unpacked_bytes=read_bytes))
    below_it = FileTextExtractor(ExtractorOptions(pptx_max_xml_unpacked_bytes=read_bytes - 1))

    assert picture_bytes > read_bytes
    assert "Acme opening hours" in at_the_limit.extract(path=deck)
    with pytest.raises(FileTooLargeToReadError):
        below_it.extract(path=deck)


def _with_slide_part_renamed(deck, renamed):
    """The deck with its slide part stored under a .dat name, its type list and links updated to match."""
    with zipfile.ZipFile(deck) as source, zipfile.ZipFile(renamed, "w", zipfile.ZIP_DEFLATED) as target:
        for part in source.infolist():
            data = source.read(part.filename)
            if part.filename in ("[Content_Types].xml", "ppt/_rels/presentation.xml.rels"):
                data = data.replace(b"slides/slide1.xml", b"slides/slide1.dat")
            name = "ppt/slides/slide1.dat" if part.filename == "ppt/slides/slide1.xml" else part.filename
            target.writestr(name, data)
    return renamed


def _bytes_except_binary_parts(path):
    """Everything in the deck that is really XML: all parts but its thumbnail, pictures and printer settings."""
    binary_extensions = (".jpeg", ".png", ".bin")
    with zipfile.ZipFile(path) as archive:
        return sum(part.file_size for part in archive.infolist() if not part.filename.endswith(binary_extensions))


def _rewritten(deck, target, edit):
    """The deck written part by part, each part passed through edit(name, data) -> list of (name, data)."""
    with zipfile.ZipFile(deck) as source, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as out:
        for part in source.infolist():
            for name, data in edit(part.filename, source.read(part.filename)):
                out.writestr(name, data)
    return target


def _with_a_misleading_first_type_list(deck, target):
    misleading = b'<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">' \
                 b'<Default Extension="xml" ContentType="image/png"/></Types>'

    def edit(name, data):
        if name == "[Content_Types].xml":
            return [(name, misleading), (name, data)]
        return [(name, data)]

    with pytest.warns(UserWarning, match="Duplicate name"):
        return _rewritten(deck, target, edit)


def _with_rels_declared_as_images(deck, target):
    def edit(name, data):
        if name == "[Content_Types].xml":
            data = data.replace(b'Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"',
                                b'Extension="rels" ContentType="image/png"')
        return [(name, data)]

    return _rewritten(deck, target, edit)


@pytest.mark.parametrize(
    "disguise",
    [_with_slide_part_renamed, _with_rels_declared_as_images],
    ids=["slide stored as .dat", "rels declared as images"],
)
def test_a_slide_is_found_through_the_deck_links_whatever_its_name_or_declared_type(tmp_path, disguise):
    disguised = disguise(_deck(tmp_path / "hours.pptx"), tmp_path / "disguised.pptx")

    assert "Acme opening hours" in FileTextExtractor().extract(path=disguised)


def test_a_file_with_more_parts_than_any_real_deck_is_refused_without_opening_a_part(tmp_path):
    many_parts = tmp_path / "many-parts.pptx"
    with zipfile.ZipFile(many_parts, "w") as archive:
        for number in range(ExtractorOptions().pptx_max_parts + 1):
            archive.writestr(f"ppt/x/{number}.xml", b"<a/>")
    calls, counting = _opened_parts()

    with counting, pytest.raises(FileTooLargeToReadError):
        FileTextExtractor().extract(path=many_parts)

    assert calls == []


def _with_one_part_name_repeated(deck, target):
    """Many small parts under one name and a large last one: each listed name would unpack the large one again."""
    _rewritten(deck, target, lambda name, data: [(name, data)])
    with pytest.warns(UserWarning, match="Duplicate name"):
        with zipfile.ZipFile(target, "a", zipfile.ZIP_DEFLATED) as archive:
            for _ in range(200):
                archive.writestr("ppt/media/repeat.bin", b"x")
            archive.writestr("ppt/media/repeat.bin", b"\0" * 2_000_000)
    return target


@pytest.mark.parametrize(
    "repeat", [_with_one_part_name_repeated, _with_a_misleading_first_type_list], ids=["media", "type list"]
)
def test_a_deck_that_repeats_a_part_name_is_not_read_and_no_part_is_opened(tmp_path, repeat):
    repeated = repeat(_deck(tmp_path / "hours.pptx"), tmp_path / "repeated.pptx")
    calls, counting = _opened_parts()

    with counting:
        text = FileTextExtractor().extract(path=repeated)

    assert text == ""
    assert calls == []


def _with_the_slide_listed(deck, target, times):
    def edit(name, data):
        if name != "ppt/presentation.xml":
            return [(name, data)]
        xml = data.decode("utf-8")
        entry = re.search(r"<p:sldId [^>]*/>", xml).group(0)
        rel_id = re.search(r'r:id="([^"]+)"', entry).group(1)
        entries = "".join(f'<p:sldId id="{256 + number}" r:id="{rel_id}"/>' for number in range(times))
        return [(name, xml.replace(entry, entries).encode("utf-8"))]

    return _rewritten(deck, target, edit)


def test_a_slide_listed_many_times_is_read_once(tmp_path):
    listed = _with_the_slide_listed(_deck(tmp_path / "hours.pptx"), tmp_path / "listed.pptx", times=50)
    assert len(Presentation(str(listed)).slides) == 50

    text = FileTextExtractor().extract(path=listed)

    assert text.count("## Slide") == 1
    assert text.count("Acme opening hours") == 1


def _two_slides_sharing_notes(path):
    presentation = Presentation()
    for title in ("Acme opening hours", "Acme holiday hours"):
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = title
        slide.notes_slide.notes_text_frame.text = f"Notes for {title}"
    presentation.save(str(path))

    def edit(name, data):
        if name == "ppt/slides/_rels/slide2.xml.rels":
            data = data.replace(b"notesSlide2.xml", b"notesSlide1.xml")
        return [(name, data)]

    return _rewritten(path, path.with_name("shared-notes.pptx"), edit)


def test_a_notes_page_shared_by_slides_is_read_once(tmp_path):
    shared = _two_slides_sharing_notes(tmp_path / "hours.pptx")

    text = FileTextExtractor().extract(path=shared)

    assert text.count("## Slide") == 2
    assert text.count("Notes: Notes for Acme opening hours") == 1


def _with_empty_paragraphs(deck, target, xml_bytes):
    filler = b"<a:p/>" * (xml_bytes // len(b"<a:p/>"))
    return _with_part_replaced(
        deck, target, "ppt/slides/slide1.xml",
        lambda data: data.replace(b"</a:p></p:txBody>", b"</a:p>" + filler + b"</p:txBody>", 1),
    )


def test_a_small_deck_packed_with_millions_of_elements_is_refused_quickly(tmp_path):
    packed = _with_empty_paragraphs(_deck(tmp_path / "hours.pptx"), tmp_path / "packed.pptx", 19 * 1024 * 1024)
    assert packed.stat().st_size < 200_000

    started = time.perf_counter()
    with pytest.raises(FileTooLargeToReadError):
        FileTextExtractor().extract(path=packed)

    assert time.perf_counter() - started < 10


def test_a_deck_under_the_element_limit_is_read(tmp_path):
    packed = _with_empty_paragraphs(_deck(tmp_path / "hours.pptx"), tmp_path / "packed.pptx", 60_000)

    under_the_limit = FileTextExtractor(ExtractorOptions(pptx_max_xml_elements=20_000))

    assert "Acme opening hours" in under_the_limit.extract(path=packed)
    with pytest.raises(FileTooLargeToReadError):
        FileTextExtractor(ExtractorOptions(pptx_max_xml_elements=5_000)).extract(path=packed)


def test_a_zip_index_over_its_limit_is_refused_before_the_index_is_read(tmp_path):
    deck = _deck(tmp_path / "hours.pptx")

    with patch.object(zipfile, "ZipFile", side_effect=AssertionError("index read")), \
            pytest.raises(FileTooLargeToReadError):
        FileTextExtractor(ExtractorOptions(pptx_max_index_bytes=100)).extract(path=deck)


def test_a_slide_with_an_unsupported_compression_is_skipped(tmp_path):
    deck = _deck(tmp_path / "hours.pptx")
    recompressed = tmp_path / "bzip2.pptx"
    with zipfile.ZipFile(deck) as source, zipfile.ZipFile(recompressed, "w", zipfile.ZIP_DEFLATED) as out:
        for part in source.infolist():
            method = zipfile.ZIP_BZIP2 if part.filename == "ppt/slides/slide1.xml" else zipfile.ZIP_DEFLATED
            out.writestr(part.filename, source.read(part.filename), compress_type=method)

    text = FileTextExtractor().extract(path=recompressed)

    assert "Acme opening hours" not in text


def _with_slide_body_added(deck, target, inner):
    return _with_part_replaced(
        deck, target, "ppt/slides/slide1.xml", lambda data: data.replace(b"</p:spTree>", inner + b"</p:spTree>", 1)
    )


def _with_a_long_namespace(tmp_path, name_bytes):
    long_name = b"urn:x:" + b"q" * name_bytes
    heavy = b'<w xmlns="' + long_name + b'">' + b"<a/>" * 100_000 + b"</w>"
    return _with_slide_body_added(_deck(tmp_path / "hours.pptx"), tmp_path / f"namespace-{name_bytes}.pptx", heavy)


def test_a_namespace_longer_than_any_real_deck_is_not_read_and_the_text_before_it_is_kept(tmp_path):
    deck = _with_a_long_namespace(tmp_path, 300 * 1024)

    started = time.perf_counter()
    text = FileTextExtractor().extract(path=deck)

    assert time.perf_counter() - started < 2
    assert "Acme opening hours" in text


def test_a_namespace_over_1_mb_refuses_the_deck_at_once(tmp_path):
    deck = _with_a_long_namespace(tmp_path, 1024 * 1024)

    started = time.perf_counter()
    with pytest.raises(FileTooLargeToReadError):
        FileTextExtractor().extract(path=deck)

    assert time.perf_counter() - started < 2


def test_attributes_count_toward_the_element_limit(tmp_path):
    attributes = b"".join(b' x%d=""' % number for number in range(3_000))
    one_shape = b"<p:sp" + attributes + b"/>"
    deck = _with_slide_body_added(_deck(tmp_path / "hours.pptx"), tmp_path / "attributes.pptx", one_shape)

    assert "Acme opening hours" in FileTextExtractor(ExtractorOptions(pptx_max_xml_elements=5_000)).extract(path=deck)
    with pytest.raises(FileTooLargeToReadError):
        FileTextExtractor(ExtractorOptions(pptx_max_xml_elements=2_500)).extract(path=deck)


def _with_one_text_run(tmp_path, length):
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = "a" * length
    path = tmp_path / f"run-{length}.pptx"
    presentation.save(str(path))
    return path


def test_a_tag_or_text_over_1_mb_without_markup_is_refused_and_a_long_real_run_is_read(tmp_path):
    long_run = _with_one_text_run(tmp_path, 900 * 1024)
    too_long = _with_one_text_run(tmp_path, 1100 * 1024)

    assert len(FileTextExtractor().extract(path=long_run)) > 900 * 1024
    with pytest.raises(FileTooLargeToReadError):
        FileTextExtractor().extract(path=too_long)


def _three_slides(path):
    presentation = Presentation()
    for title in ("Acme opening hours", "Acme holiday hours", "Acme contact desk"):
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = title
    presentation.save(str(path))
    return path


def test_a_damaged_links_file_of_one_slide_keeps_every_slide(tmp_path):
    broken = _with_part_replaced(
        _three_slides(tmp_path / "hours.pptx"), tmp_path / "broken-links.pptx", "ppt/slides/_rels/slide2.xml.rels",
        lambda data: data[: len(data) // 2],
    )

    text = FileTextExtractor().extract(path=broken)

    assert all(title in text for title in ("Acme opening hours", "Acme holiday hours", "Acme contact desk"))


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le"], ids=["with byte-order mark", "without byte-order mark"])
def test_a_slide_not_saved_as_utf8_is_skipped_and_the_other_slides_are_kept(tmp_path, encoding):
    def as_utf16(data):
        return data.decode("utf-8").replace('encoding="UTF-8"', 'encoding="UTF-16"').encode(encoding)

    utf16 = _with_part_replaced(
        _three_slides(tmp_path / "hours.pptx"), tmp_path / "utf16.pptx", "ppt/slides/slide2.xml", as_utf16
    )

    text = FileTextExtractor().extract(path=utf16)

    assert "Acme opening hours" in text and "Acme contact desk" in text
    assert "Acme holiday hours" not in text


def test_a_table_without_text_adds_nothing(tmp_path):
    deck = _deck(tmp_path / "hours.pptx")
    empty_table = b"<a:tbl>" + b"<a:tr/>" * 1000 + b"<a:tr><a:tc/><a:tc/></a:tr>" * 1000 + b"</a:tbl>"
    padded = _with_slide_body_added(deck, tmp_path / "empty-table.pptx", empty_table)

    assert FileTextExtractor().extract(path=padded) == FileTextExtractor().extract(path=deck)


def test_a_cut_slide_list_keeps_the_slides_listed_before_the_cut(tmp_path):
    def cut_after_second_slide(data):
        xml = data.decode("utf-8")
        third = [match.start() for match in re.finditer(r"<p:sldId ", xml)][2]
        return (xml[:third] + "<p:sldId id=").encode("utf-8")

    cut = _with_part_replaced(
        _three_slides(tmp_path / "hours.pptx"),
        tmp_path / "cut-list.pptx",
        "ppt/presentation.xml",
        cut_after_second_slide,
    )

    text = FileTextExtractor().extract(path=cut)

    assert "Acme opening hours" in text and "Acme holiday hours" in text
    assert "Acme contact desk" not in text


def _zip_with_a_hidden_zip64_index(path, entry_count):
    """An end record that says one small part, with a ZIP64 record before it that gives the real, large index."""
    data = b"hello"
    local = struct.pack("<4s5H3L2H", b"PK\x03\x04", 20, 0, 0, 0, 0, zlib.crc32(data), 5, 5, 1, 0) + b"a" + data
    index = bytearray()
    for number in range(entry_count):
        name = b"p%d" % number
        index += struct.pack(
            "<4s6H3L5H2L", b"PK\x01\x02", 20, 20, 0, 0, 0, 0, zlib.crc32(data), 5, 5, len(name), 0, 0, 0, 0, 0, 0
        ) + name
    zip64_at = len(local) + len(index)
    zip64 = struct.pack("<4sQ2H2L4Q", b"PK\x06\x06", 44, 45, 45, 0, 0, entry_count, entry_count, len(index), len(local))
    locator = struct.pack("<4sLQL", b"PK\x06\x07", 0, zip64_at, 1)
    end = struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, 1, 1, 49, len(local), 0)
    path.write_bytes(local + bytes(index) + zip64 + locator + end)
    return path


def test_a_hidden_zip64_index_is_refused_before_the_index_is_read(tmp_path):
    hidden = _zip_with_a_hidden_zip64_index(tmp_path / "hidden-index.pptx", 20_000)

    with patch.object(zipfile, "ZipFile", side_effect=AssertionError("index read")), \
            pytest.raises(FileTooLargeToReadError):
        FileTextExtractor().extract(path=hidden)


def test_a_links_file_with_more_entries_than_the_file_has_parts_is_refused(tmp_path):
    def many_links(data):
        links = b"".join(
            b'<Relationship Id="x%d" Type="/slide" Target="slides/missing%d.xml"/>' % (number, number)
            for number in range(200)
        )
        return data.replace(b"</Relationships>", links + b"</Relationships>", 1)

    deck = _with_part_replaced(
        _deck(tmp_path / "hours.pptx"), tmp_path / "many-links.pptx", "ppt/_rels/presentation.xml.rels", many_links
    )

    with pytest.raises(FileTooLargeToReadError):
        FileTextExtractor(ExtractorOptions(pptx_max_parts=100)).extract(path=deck)


def _with_text_in_the_first_run(tmp_path, name, text_xml):
    return _with_part_replaced(
        _deck(tmp_path / "hours.pptx"), tmp_path / name, "ppt/slides/slide1.xml",
        lambda data: data.replace(b"<a:t>Acme opening hours</a:t>", b"<a:t>" + text_xml + b"</a:t>", 1),
    )


def test_namespace_declarations_count_toward_the_element_limit(tmp_path):
    declarations = b"".join(b' xmlns:n%d="urn:acme:%d"' % (n, n) for n in range(20_000))
    deck = _with_slide_body_added(
        _deck(tmp_path / "hours.pptx"), tmp_path / "declarations.pptx", b"<p:sp" + declarations + b"/>"
    )

    assert "Acme opening hours" in FileTextExtractor(ExtractorOptions(pptx_max_xml_elements=30_000)).extract(path=deck)
    with pytest.raises(FileTooLargeToReadError):
        FileTextExtractor(ExtractorOptions(pptx_max_xml_elements=15_000)).extract(path=deck)


def _png_bytes():
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buffer, format="PNG")
    return buffer.getvalue()


def _fake_pdf_libraries(render, read_image):
    class ThreePageDocument:
        page_count = 3

        def __getitem__(self, index):
            if index >= self.page_count:
                raise IndexError(index)
            return SimpleNamespace(get_pixmap=lambda dpi: render(index))

        def close(self):
            pass

    fake_fitz = SimpleNamespace(open=lambda path: ThreePageDocument())
    return patch.dict("sys.modules", {"fitz": fake_fitz, "pytesseract": SimpleNamespace(image_to_string=read_image)})


def test_pdf_pages_are_rendered_one_at_a_time_and_read_by_ocr_outside_the_lock(tmp_path):
    png = _png_bytes()
    rendering, rendering_seen = [], []
    first_ocr_claim, first_ocr_started = threading.Lock(), threading.Event()
    first_ocr_thread, other_thread_rendered_meanwhile = [], threading.Event()

    def render(index):
        if index == 2:
            first_ocr_started.wait(timeout=2)
        rendering.append(index)
        rendering_seen.append(len(rendering))
        time.sleep(0.01)
        rendering.pop()
        is_other_thread = first_ocr_thread and threading.get_ident() != first_ocr_thread[0]
        if is_other_thread:
            other_thread_rendered_meanwhile.set()
        return SimpleNamespace(tobytes=lambda image_format: png)

    def read_image(image, lang):
        if first_ocr_claim.acquire(blocking=False):
            first_ocr_thread.append(threading.get_ident())
            first_ocr_started.set()
            assert other_thread_rendered_meanwhile.wait(timeout=2), "the other file could not render during OCR"
        return "Acme opening hours"

    outcomes = []

    def read(path):
        try:
            outcomes.append(FileTextExtractor()._ocr_pdf(path))
        except AssertionError as e:
            outcomes.append(e)

    with _fake_pdf_libraries(render, read_image):
        readers = [threading.Thread(target=read, args=(tmp_path / f"scan{n}.pdf",)) for n in range(2)]
        for reader in readers:
            reader.start()
        for reader in readers:
            reader.join(timeout=10)

    assert not any(reader.is_alive() for reader in readers)
    assert len(outcomes) == 2 and all(isinstance(outcome, str) for outcome in outcomes), outcomes
    assert len(rendering_seen) == 6 and max(rendering_seen) == 1


def test_a_pdf_page_that_cannot_be_rendered_ends_the_ocr(tmp_path):
    png = _png_bytes()

    def render(index):
        if index == 1:
            raise ValueError("damaged image")
        return SimpleNamespace(tobytes=lambda image_format: png)

    outcomes = []

    def read():
        try:
            FileTextExtractor()._ocr_pdf(tmp_path / "scan.pdf")
        except Exception as e:
            outcomes.append(e)

    with _fake_pdf_libraries(render, lambda image, lang: "Acme opening hours"):
        reader = threading.Thread(target=read)
        reader.start()
        reader.join(timeout=10)

    assert not reader.is_alive()
    assert len(outcomes) == 1 and isinstance(outcomes[0], RuntimeError)
    assert "page 2 could not be rendered" in str(outcomes[0])
    assert not file_extractor_module._PDF_RENDERING.locked()


def test_each_piece_of_text_counts_toward_the_element_limit(tmp_path):
    deck = _with_text_in_the_first_run(tmp_path, "character-references.pptx", b"&#256;" * 20_000)

    assert "\u0100" * 20_000 in FileTextExtractor(ExtractorOptions(pptx_max_xml_elements=50_000)).extract(path=deck)
    with pytest.raises(FileTooLargeToReadError):
        FileTextExtractor(ExtractorOptions(pptx_max_xml_elements=10_000)).extract(path=deck)


@pytest.mark.parametrize(
    "start, end", [(b"<![CDATA[", b"]]>"), (b"<!--", b"-->"), (b"<?note ", b"?>")],
    ids=["cdata", "comment", "processing instruction"],
)
def test_markup_powerpoint_never_writes_is_not_read_and_the_other_slides_are_kept(tmp_path, start, end):
    long_markup = start + (b"a" * 1000 + b"<") * 2000 + end
    deck = _with_part_replaced(
        _three_slides(tmp_path / "hours.pptx"), tmp_path / "markup.pptx", "ppt/slides/slide2.xml",
        lambda data: data.replace(b"Acme holiday hours</a:t>", b"Acme holiday hours" + long_markup + b"</a:t>", 1),
    )

    text = FileTextExtractor().extract(path=deck)

    assert "Acme opening hours" in text and "Acme contact desk" in text
    assert "Acme holiday hours" not in text


def test_a_slide_list_longer_than_the_file_has_parts_is_refused(tmp_path):
    def padded(data):
        xml = data.decode("utf-8")
        entry = re.search(r"<p:sldId [^>]*/>", xml).group(0)
        return xml.replace(entry, entry * 200).encode("utf-8")

    deck = _with_part_replaced(_deck(tmp_path / "hours.pptx"), tmp_path / "padded.pptx", "ppt/presentation.xml", padded)

    assert "Acme opening hours" in FileTextExtractor().extract(path=deck)
    with pytest.raises(FileTooLargeToReadError):
        FileTextExtractor(ExtractorOptions(pptx_max_parts=100)).extract(path=deck)


def test_a_link_target_longer_than_any_real_one_is_skipped_and_log_lines_stay_short(tmp_path):
    long_link = b'<Relationship Id="rLong" Type="/slide" Target="slides/' + b"x" * 200_000 + b'.xml"/>'

    def edit(name, data):
        if name == "ppt/_rels/presentation.xml.rels":
            data = data.replace(b"</Relationships>", long_link + b"</Relationships>", 1)
        if name == "ppt/presentation.xml":
            data = data.replace(b"</p:sldIdLst>", b'<p:sldId id="999" r:id="rLong"/></p:sldIdLst>', 1)
        return [(name, data)]

    deck = _rewritten(_deck(tmp_path / "hours.pptx"), tmp_path / "long-target.pptx", edit)
    logged = []

    with patch("app.modules.data.utils.pptx_text.logger") as logger:
        logger.info.side_effect = logger.warning.side_effect = logged.append
        text = FileTextExtractor().extract(path=deck)

    assert "Acme opening hours" in text
    assert all(len(line) < 1_000 for line in logged)


@pytest.mark.parametrize(
    "start",
    [b" <?note ", b"\r\n<?note ", codecs.BOM_UTF8 + b"<?note ", b"<?xml-stylesheet ", codecs.BOM_UTF8 + b"<?xmlnote "],
    ids=["after a space", "after a line break", "after a byte-order mark", "named like xml", "named like xml after a mark"],
)
def test_a_processing_instruction_at_the_start_of_a_part_is_not_read(tmp_path, start):
    instruction = start + (b"a" * 1000 + b"<") * 2000 + b"x?>"

    def put_first(data):
        body = data.split(b"?>", 1)[1]
        return instruction + body

    deck = _with_part_replaced(
        _three_slides(tmp_path / "hours.pptx"), tmp_path / "instruction.pptx", "ppt/slides/slide2.xml", put_first
    )

    text = FileTextExtractor().extract(path=deck)

    assert "Acme opening hours" in text and "Acme contact desk" in text
    assert "Acme holiday hours" not in text


def test_missing_slides_are_logged_as_one_line_for_the_deck(tmp_path):
    missing = range(10)

    def edit(name, data):
        if name == "ppt/_rels/presentation.xml.rels":
            links = b"".join(
                b'<Relationship Id="rMissing%d" Type="/slide" Target="slides/missing%d.xml"/>' % (n, n) for n in missing
            )
            data = data.replace(b"</Relationships>", links + b"</Relationships>", 1)
        if name == "ppt/presentation.xml":
            ids = b"".join(b'<p:sldId id="%d" r:id="rMissing%d"/>' % (900 + n, n) for n in missing)
            data = data.replace(b"</p:sldIdLst>", ids + b"</p:sldIdLst>", 1)
        return [(name, data)]

    deck = _rewritten(_deck(tmp_path / "hours.pptx"), tmp_path / "missing-slides.pptx", edit)
    logged = []

    with patch("app.modules.data.utils.pptx_text.logger") as logger:
        logger.info.side_effect = logger.warning.side_effect = logged.append
        text = FileTextExtractor().extract(path=deck)

    assert "Acme opening hours" in text
    assert len(logged) == 1 and "20 parts not fully read" in logged[0]


def test_a_table_inside_a_table_cell_keeps_the_outer_cells(tmp_path):
    inner = b"<a:tbl><a:tr><a:tc><a:txBody><a:p><a:r><a:t>Inner</a:t></a:r></a:p></a:txBody></a:tc></a:tr></a:tbl>"
    nested = (
        b"<a:tbl><a:tr>"
        b"<a:tc><a:txBody><a:p><a:r><a:t>Left</a:t></a:r></a:p></a:txBody></a:tc>"
        b"<a:tc>" + inner + b"<a:txBody><a:p><a:r><a:t>Right</a:t></a:r></a:p></a:txBody></a:tc>"
        b"</a:tr></a:tbl>"
    )
    deck = _with_slide_body_added(_deck(tmp_path / "hours.pptx"), tmp_path / "nested.pptx", nested)

    text = FileTextExtractor().extract(path=deck)

    assert "Left\tRight" in text and "Inner" in text


def test_entities_in_a_slide_are_not_expanded(tmp_path):
    doctype = "<!DOCTYPE p:sld [" + '<!ENTITY lol0 "lol">' + "".join(
        f'<!ENTITY lol{level} "{f"&lol{level - 1};" * 10}">' for level in range(1, 10)
    ) + "]>"

    def edit(name, data):
        if name == "ppt/slides/slide1.xml":
            xml = data.decode("utf-8")
            declaration_end = xml.index("?>") + 2
            xml = xml[:declaration_end] + doctype + xml[declaration_end:].replace("Acme opening hours", "&lol9;")
            data = xml.encode("utf-8")
        return [(name, data)]

    bomb = _rewritten(_deck(tmp_path / "hours.pptx"), tmp_path / "entities.pptx", edit)

    text = FileTextExtractor().extract(path=bomb)

    assert "lol" not in text and "Acme opening hours" not in text


def test_a_part_over_the_xml_limit_is_refused_before_it_is_unpacked(tmp_path):
    deck = _deck(tmp_path / "hours.pptx")
    calls, counting = _opened_parts()

    with counting, pytest.raises(FileTooLargeToReadError):
        FileTextExtractor(ExtractorOptions(pptx_max_xml_unpacked_bytes=1)).extract(path=deck)

    assert calls == []


def test_the_too_large_error_survives_copying_between_processes():
    copied = pickle.loads(pickle.dumps(FileTooLargeToReadError()))

    assert isinstance(copied, FileTooLargeToReadError) and str(copied) == "file too large to read"



def test_uploaded_powerpoint_bytes_are_read(tmp_path):
    content = _deck(tmp_path / "hours.pptx").read_bytes()

    assert "Acme opening hours" in FileTextExtractor().extract(filename="hours.pptx", content=content)


@pytest.mark.parametrize(
    "name, content",
    [("deck.ppt", OLD_POWERPOINT_BYTES), ("logo.png", PNG_BYTES), ("archive.zip", b"PK\x03\x04" + b"\x00" * 64)],
    ids=["old powerpoint", "image", "zip"],
)
def test_binary_files_of_other_types_give_no_text(tmp_path, name, content):
    path = tmp_path / name
    path.write_bytes(content)

    assert FileTextExtractor().extract(path=path) == ""
    assert FileTextExtractor().extract(filename=name, content=content) == ""


@pytest.mark.parametrize(
    "name, content",
    [("feed.xml", "<item>Acme opening hours</item>"), ("notes.rst", "Acme opening hours\n=================="), ("rows.jsonl", '{"day": "Sunday"}\n')],
)
def test_text_files_of_other_types_are_still_read(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")

    assert FileTextExtractor().extract(path=path) == content


@pytest.mark.parametrize("name", ["feed.xml", "notes.rst", "notes.txt", "notes.md"])
@pytest.mark.parametrize(
    "mark, encoding",
    [(codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be"), (codecs.BOM_UTF32_LE, "utf-32-le")],
    ids=["utf-16 little-endian", "utf-16 big-endian", "utf-32"],
)
def test_text_files_saved_as_utf16_or_utf32_are_read(tmp_path, name, mark, encoding):
    content = mark + "<item>Acme opening hours</item>".encode(encoding)
    path = tmp_path / name
    path.write_bytes(content)

    assert FileTextExtractor().extract(path=path) == "<item>Acme opening hours</item>"
    assert FileTextExtractor().extract(filename=name, content=content) == "<item>Acme opening hours</item>"


@pytest.mark.parametrize("mark", [codecs.BOM_UTF16_LE, codecs.BOM_UTF32_LE], ids=["utf-16 mark", "utf-32 mark"])
def test_binary_content_behind_a_byte_order_mark_gives_no_text(tmp_path, mark):
    content = mark + bytes(range(256)) * 40 + PNG_BYTES
    path = tmp_path / "data.bin"
    path.write_bytes(content)

    assert FileTextExtractor().extract(path=path) == ""
    assert FileTextExtractor().extract(filename="scan.pdf", content=content) == ""


def test_utf16_text_with_terminal_colours_and_a_cut_last_character_is_read(tmp_path):
    lines = "".join(f"\x1b[32mINFO\x1b[0m Acme request {n} served\v\n" for n in range(200))
    content = codecs.BOM_UTF16_LE + lines.encode("utf-16-le") + b"\x41"
    path = tmp_path / "server.log1"
    path.write_bytes(content)

    assert "Acme request 199 served" in FileTextExtractor().extract(path=path)


def test_a_file_named_pdf_that_is_utf16_text_is_read():
    content = codecs.BOM_UTF16_LE + "Acme opening hours".encode("utf-16-le")

    assert FileTextExtractor().extract(filename="notes.pdf", content=content) == "Acme opening hours"


def test_a_file_named_pdf_that_is_binary_gives_no_text():
    assert FileTextExtractor().extract(filename="scan.pdf", content=PNG_BYTES) == ""


def test_a_file_named_pdf_that_is_text_is_read_as_before():
    assert FileTextExtractor().extract(filename="notes.pdf", content=b"Acme opening hours") == "Acme opening hours"


@pytest.mark.parametrize("name", ["guide.pptx", "Prices.PDF", "notes.md", "rows.jsonl", "sheet.xls"])
def test_types_with_a_reader(name):
    assert reads_file_type(name)


@pytest.mark.parametrize("name", ["deck.ppt", "logo.png", "archive.zip", "README"])
def test_types_without_a_reader(name):
    assert not reads_file_type(name)


async def _index_files(paths):
    return await _index_file_items([str(path) for path in paths])


async def _index_file_items(file_items):
    kb = SimpleNamespace(
        id=KB_ID, type="file", name="Acme guides", description="", content="", files=file_items,
        legra_finalize=False,
    )
    service = AsyncMock()
    service.get_document_ids = AsyncMock(return_value=[])
    service.add_document = AsyncMock(return_value={"vector": True})
    manager = AgentRAGServiceManager()
    with patch.object(manager, "get_service", new=AsyncMock(return_value=service)), patch.object(
        manager_module, "bulk_delete_documents", new=AsyncMock(return_value={})
    ):
        results = await manager.load_knowledge_items([kb], action="update")
    return results, service


@pytest.mark.asyncio
async def test_an_old_powerpoint_is_reported_as_not_supported_and_a_new_one_is_stored(tmp_path):
    old_deck = tmp_path / "hours.ppt"
    old_deck.write_bytes(OLD_POWERPOINT_BYTES)

    results, service = await _index_files([old_deck, _deck(tmp_path / "hours.pptx")])

    assert indexing_outcome(results) == (
        "success_with_warnings",
        "1 of 2 documents could not be indexed: hours.ppt: file type not supported",
    )
    stored_text = service.add_document.await_args.args[1]
    assert "Acme opening hours" in stored_text and "\x00" not in stored_text


@pytest.mark.asyncio
async def test_a_powerpoint_without_text_keeps_the_no_readable_text_reason(tmp_path):
    results, service = await _index_files([_deck(tmp_path / "pictures.pptx", with_text=False)])

    service.add_document.assert_not_awaited()
    assert indexing_outcome(results) == ("error", "1 of 1 documents could not be indexed: pictures.pptx: no readable text")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "file_url",
    [
        "https://genassist.example.com/api/file-manager/files/9f3a/source?X-Tenant-Id=acme",
        "https://genassist.example.com/genassist.v2/api/file-manager/files/9f3a/source",
        "https://files.example.com/download.aspx?id=9",
    ],
    ids=["plain base address", "dotted folder in the base address", "link with its own extension"],
)
async def test_a_powerpoint_kept_on_s3_storage_is_read_by_its_uploaded_name(tmp_path, file_url):
    deck_bytes = _deck(tmp_path / "hours.pptx").read_bytes()
    stored_on_s3 = {
        "file_url": file_url,
        "storage_provider": "s3",
        "original_file_name": "hours.pptx",
    }

    def download(url, target):
        with open(target, "wb") as handle:
            handle.write(deck_bytes)

    with patch("urllib.request.urlretrieve", new=download):
        results, service = await _index_file_items([stored_on_s3])

    assert indexing_outcome(results) == ("success", "")
    assert "Acme opening hours" in service.add_document.await_args.args[1]


@pytest.mark.asyncio
async def test_a_powerpoint_over_the_size_cap_is_reported_as_too_large_and_the_other_file_is_stored(tmp_path):
    feed = tmp_path / "feed.xml"
    feed.write_text("<item>Acme opening hours</item>", encoding="utf-8")
    small_cap = ExtractorOptions(pptx_max_xml_unpacked_bytes=1000)

    with patch.object(manager_module, "FileTextExtractor", new=lambda: FileTextExtractor(small_cap)):
        results, service = await _index_files([_deck(tmp_path / "report.pptx"), feed])

    assert indexing_outcome(results) == (
        "success_with_warnings",
        "1 of 2 documents could not be indexed: report.pptx: file too large to read",
    )
    assert service.add_document.await_args.args[1] == "<item>Acme opening hours</item>"


@pytest.mark.asyncio
async def test_a_file_named_without_extension_is_judged_by_the_extension_it_was_read_with():
    named_without_extension = {
        "file_url": "https://files.example.com/guides/guide.pdf",
        "storage_provider": "s3",
        "original_file_name": "guide",
    }
    reader = SimpleNamespace(extract=lambda path: "")

    with patch("urllib.request.urlretrieve", new=lambda url, target: None), patch.object(
        manager_module, "FileTextExtractor", new=lambda: reader
    ):
        results, _ = await _index_file_items([named_without_extension])

    assert indexing_outcome(results) == ("error", "1 of 1 documents could not be indexed: guide: no readable text")


@pytest.mark.asyncio
@pytest.mark.parametrize("stored_as", ["file on the server", "linked file"])
async def test_files_are_read_off_the_event_loop(tmp_path, stored_as):
    loop_thread = threading.get_ident()
    threads = []

    def read(path):
        threads.append(threading.get_ident())
        return "Acme opening hours"

    def download(url, target):
        threads.append(threading.get_ident())

    feed = tmp_path / "feed.xml"
    feed.write_text("<item>Acme opening hours</item>", encoding="utf-8")
    linked = {
        "file_url": "https://files.example.com/feed.xml",
        "storage_provider": "s3",
        "original_file_name": "feed.xml",
    }
    item = str(feed) if stored_as == "file on the server" else linked

    with patch("urllib.request.urlretrieve", new=download), patch.object(
        manager_module, "FileTextExtractor", new=lambda: SimpleNamespace(extract=read)
    ):
        results, _ = await _index_file_items([item])

    assert indexing_outcome(results) == ("success", "")
    assert threads and loop_thread not in threads


@pytest.mark.asyncio
async def test_files_are_read_with_the_request_context(tmp_path):
    request_id = contextvars.ContextVar("request_id", default="-")
    seen = []
    feed = tmp_path / "feed.xml"
    feed.write_text("<item>Acme opening hours</item>", encoding="utf-8")

    def read(path):
        seen.append(request_id.get())
        return "Acme opening hours"

    request_id.set("request-1")
    with patch.object(manager_module, "FileTextExtractor", new=lambda: SimpleNamespace(extract=read)):
        await _index_file_items([str(feed)])

    assert seen == ["request-1"]


@pytest.mark.asyncio
async def test_a_malformed_link_fails_only_its_own_file(tmp_path):
    feed = tmp_path / "feed.xml"
    feed.write_text("<item>Acme opening hours</item>", encoding="utf-8")
    malformed = {"file_url": "http://[bad-host/guide", "storage_provider": "s3", "original_file_name": "guide"}

    results, service = await _index_file_items([malformed, str(feed)])

    assert indexing_outcome(results) == (
        "success_with_warnings",
        "1 of 2 documents could not be indexed: guide: the file could not be read",
    )
    assert service.add_document.await_args.args[1] == "<item>Acme opening hours</item>"


@pytest.mark.asyncio
async def test_a_text_file_of_another_type_is_still_stored(tmp_path):
    feed = tmp_path / "feed.xml"
    feed.write_text("<item>Acme opening hours</item>", encoding="utf-8")

    results, service = await _index_files([feed])

    assert indexing_outcome(results) == ("success", "")
    assert service.add_document.await_args.args[1] == "<item>Acme opening hours</item>"
