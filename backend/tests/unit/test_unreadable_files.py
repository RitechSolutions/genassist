"""Files the knowledge base cannot read are reported, not stored as garbage text; PowerPoint files are read."""

import os
import pickle
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.util import Inches

from app.modules.data import manager as manager_module
from app.modules.data.load_result import FileTooLargeToReadError, indexing_outcome
from app.modules.data.manager import AgentRAGServiceManager
from app.modules.data.utils import FileTextExtractor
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


def test_a_shape_that_cannot_be_read_is_skipped_and_the_rest_is_kept(tmp_path):
    deck = _deck(tmp_path / "hours.pptx")
    read_shape = FileTextExtractor._readable_shape_texts

    def fails_on_the_group(extractor, shape):
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            raise ValueError("unreadable shape")
        return read_shape(extractor, shape)

    with patch.object(FileTextExtractor, "_readable_shape_texts", fails_on_the_group):
        text = FileTextExtractor().extract(path=deck)

    assert "Acme opening hours" in text and "Sunday\tClosed" in text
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
    deck = _deck(tmp_path / "hours.pptx")

    with patch("pptx.slide.Slide.notes_slide", new_callable=lambda: property(lambda slide: 1 / 0)):
        text = FileTextExtractor().extract(path=deck)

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


def test_a_powerpoint_that_unpacks_beyond_the_cap_is_not_read(tmp_path):
    deck = _deck(tmp_path / "hours.pptx")
    small_cap = ExtractorOptions(pptx_max_unpacked_bytes=1000)

    with pytest.raises(FileTooLargeToReadError, match="file too large to read"):
        FileTextExtractor(small_cap).extract(path=deck)
    assert "Acme opening hours" in FileTextExtractor().extract(path=deck)


def _xml_bytes(path):
    with zipfile.ZipFile(path) as archive:
        return sum(part.file_size for part in archive.infolist() if part.filename.endswith((".xml", ".rels")))


def test_the_xml_cap_counts_only_xml_so_pictures_do_not_use_it_up(tmp_path):
    picture = tmp_path / "noise.png"
    Image.frombytes("L", (600, 600), os.urandom(360_000)).save(picture)
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = "Acme opening hours"
    slide.shapes.add_picture(str(picture), Inches(1), Inches(2))
    deck = tmp_path / "with-picture.pptx"
    presentation.save(str(deck))
    xml_bytes = _xml_bytes(deck)

    at_the_cap = FileTextExtractor(ExtractorOptions(pptx_max_xml_unpacked_bytes=xml_bytes))
    below_the_xml = FileTextExtractor(ExtractorOptions(pptx_max_xml_unpacked_bytes=xml_bytes - 1))

    assert picture.stat().st_size > xml_bytes
    assert "Acme opening hours" in at_the_cap.extract(path=deck)
    with pytest.raises(FileTooLargeToReadError):
        below_the_xml.extract(path=deck)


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
    [_with_slide_part_renamed, _with_a_misleading_first_type_list, _with_rels_declared_as_images],
    ids=["slide stored as .dat", "duplicate type list", "rels declared as images"],
)
def test_xml_counts_toward_the_xml_cap_whatever_its_name_or_declared_type(tmp_path, disguise):
    deck = _deck(tmp_path / "hours.pptx")
    disguised = disguise(deck, tmp_path / "disguised.pptx")
    assert "Acme opening hours" in Presentation(str(disguised)).slides[0].shapes[0].text_frame.text
    below_the_xml = FileTextExtractor(ExtractorOptions(pptx_max_xml_unpacked_bytes=_bytes_except_binary_parts(disguised) - 1))

    with pytest.raises(FileTooLargeToReadError):
        below_the_xml.extract(path=disguised)


def _counting_part_checks():
    """Patches the per-part check to count how many parts were opened."""
    calls = []
    check = FileTextExtractor._starts_like_xml.__func__

    def counted(cls, archive, part):
        calls.append(part.filename)
        return check(cls, archive, part)

    return calls, patch.object(FileTextExtractor, "_starts_like_xml", classmethod(counted))


def test_a_file_with_more_parts_than_any_real_deck_is_refused_without_opening_a_part(tmp_path):
    many_parts = tmp_path / "many-parts.pptx"
    with zipfile.ZipFile(many_parts, "w") as archive:
        for number in range(ExtractorOptions().pptx_max_parts + 1):
            archive.writestr(f"ppt/x/{number}.xml", b"<a/>")
    calls, counting = _counting_part_checks()

    with counting, pytest.raises(FileTooLargeToReadError):
        FileTextExtractor().extract(path=many_parts)

    assert calls == []


def test_a_deck_over_the_total_cap_is_refused_without_opening_a_part(tmp_path):
    deck = _deck(tmp_path / "hours.pptx")
    calls, counting = _counting_part_checks()

    with counting, pytest.raises(FileTooLargeToReadError):
        FileTextExtractor(ExtractorOptions(pptx_max_unpacked_bytes=1000)).extract(path=deck)

    assert calls == []


def test_looking_at_parts_stops_once_the_xml_cap_is_passed(tmp_path):
    deck = _deck(tmp_path / "hours.pptx")
    with zipfile.ZipFile(deck) as archive:
        part_count = len(archive.infolist())
    calls, counting = _counting_part_checks()

    with counting, pytest.raises(FileTooLargeToReadError):
        FileTextExtractor(ExtractorOptions(pptx_max_xml_unpacked_bytes=1)).extract(path=deck)

    assert 0 < len(calls) < part_count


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
async def test_a_text_file_of_another_type_is_still_stored(tmp_path):
    feed = tmp_path / "feed.xml"
    feed.write_text("<item>Acme opening hours</item>", encoding="utf-8")

    results, service = await _index_files([feed])

    assert indexing_outcome(results) == ("success", "")
    assert service.add_document.await_args.args[1] == "<item>Acme opening hours</item>"
