"""Unit tests for the semantic and simple text chunkers: chunk sizes, repeated text and lost text."""

import re

import pytest

from app.modules.data.config import KbRAGConfig
from app.modules.data.providers.vector.chunking.base import ChunkConfig
from app.modules.data.providers.vector.chunking.semantic import SemanticChunker
from app.modules.data.providers.vector.chunking.simple import SimpleChunker

SENTENCE = "Acme refund rule {} applies to every order placed in the online store."
FORM_SIMPLE_SEPARATORS = ". ,! ,? , "


def _sentences(count, start=0):
    return " ".join(SENTENCE.format(i) for i in range(start, start + count))


def _page(paragraphs=8, sentences_each=12):
    return "\n\n".join(_sentences(sentences_each, start=p * 100) for p in range(paragraphs))


def _words(text):
    return re.findall(r"\S+", text)


def _parts(strategy, text, **settings):
    return [chunk.content for chunk in ChunkConfig(type=strategy, **settings).get().chunk_text(text)]


def test_saved_settings_select_the_semantic_chunker():
    saved = KbRAGConfig(vector={"enabled": True, "chunk_strategy": "semantic", "chunk_size": 600, "chunk_overlap": 50})

    chunker = saved.get_vector_config().chunking.get()

    assert isinstance(chunker, SemanticChunker)
    assert (chunker.splitter._chunk_size, chunker.splitter._chunk_overlap) == (600, 50)


def test_saved_settings_select_the_simple_chunker_with_its_separators():
    saved = KbRAGConfig(
        vector={"enabled": True, "chunk_strategy": "simple", "chunk_size": 600, "chunk_separators": FORM_SIMPLE_SEPARATORS}
    )

    chunker = saved.get_vector_config().chunking.get()

    assert isinstance(chunker, SimpleChunker)
    assert chunker.splitter._separators == [". ", "! ", "? ", " ", ""]


def test_semantic_cuts_a_paragraph_longer_than_the_chunk_size_at_sentence_ends():
    paragraph = _sentences(70)

    parts = _parts("semantic", paragraph, chunk_size=1000, chunk_overlap=0)

    assert len(parts) > 1
    assert all(len(part) <= 1000 for part in parts)
    assert all(part.endswith(".") for part in parts)


def test_semantic_joins_short_paragraphs_up_to_the_chunk_size():
    page = "\n\n".join(f"Step {i}: open Settings and choose option {i}." for i in range(60))

    parts = _parts("semantic", page, chunk_size=1000, chunk_overlap=0)

    assert 2 <= len(parts) < 10
    assert all(len(part) <= 1000 for part in parts)


@pytest.mark.parametrize(
    "text",
    [_page(), _sentences(70), " ".join(f"word{i}" for i in range(975))],
    ids=["paragraphs", "one long paragraph", "no sentence ends"],
)
def test_semantic_without_overlap_stores_every_word_once(text):
    parts = _parts("semantic", text, chunk_size=1000, chunk_overlap=0)

    assert _words(" ".join(parts)) == _words(text)


def test_semantic_repeats_at_most_the_chosen_overlap():
    page = _page()

    parts = _parts("semantic", page, chunk_size=1000, chunk_overlap=200)

    assert all(len(part) <= 1000 for part in parts)
    assert sum(len(part) for part in parts) <= len(page) + 200 * (len(parts) - 1)
    for earlier, later in zip(parts, parts[1:]):
        assert later not in earlier


def test_simple_joins_words_up_to_the_chunk_size_when_the_text_has_no_sentence_ends():
    paragraph = " ".join(f"word{i}" for i in range(975))

    parts = _parts("simple", paragraph, chunk_size=1000, separators=FORM_SIMPLE_SEPARATORS)

    assert len(parts) == 8
    assert all(800 <= len(part) <= 1000 for part in parts[:-1])
    assert _words(" ".join(parts)) == _words(paragraph)


def test_simple_joins_sentences_up_to_the_chunk_size_without_repeating_text():
    text = _sentences(80)

    parts = _parts("simple", text, chunk_size=1000, separators=FORM_SIMPLE_SEPARATORS)

    assert len(parts) == len(text) // 1000 + 1
    assert all(len(part) <= 1000 for part in parts)
    assert all(part.endswith(".") for part in parts)
    assert _words(" ".join(parts)) == _words(text)


def test_simple_without_kept_separators_loses_no_words_inside_a_chunk():
    text = _sentences(40)

    parts = _parts("simple", text, chunk_size=1000, separators=FORM_SIMPLE_SEPARATORS, keep_separator=False)

    assert all(len(part) <= 1000 for part in parts)
    assert ". ".join(parts) == text


def test_simple_cuts_text_with_none_of_the_separators_at_the_chunk_size():
    text = "x" * 2500

    parts = _parts("simple", text, chunk_size=1000, separators=". ")

    assert [len(part) for part in parts] == [1000, 1000, 500]


def test_simple_with_whitespace_kept_stores_no_chunk_of_only_whitespace():
    text = "x" * 995 + "\n\n" * 3 + "y" * 999

    chunks = ChunkConfig(type="simple", chunk_size=1000, separators="\\n\\n", strip_whitespace=False).get().chunk_text(text)

    assert [len(chunk.content.strip()) for chunk in chunks] == [995, 999]
    assert [chunk.index for chunk in chunks] == [0, 1]


@pytest.mark.parametrize("saved_overlap", [None, 200], ids=["no overlap saved", "overlap left from another strategy"])
@pytest.mark.parametrize("chunk_size", [100, 200])
def test_simple_accepts_the_smallest_chunk_sizes_its_form_offers(chunk_size, saved_overlap):
    vector = {"enabled": True, "chunk_strategy": "simple", "chunk_size": chunk_size, "chunk_separators": FORM_SIMPLE_SEPARATORS}
    if saved_overlap is not None:
        vector["chunk_overlap"] = saved_overlap

    chunker = KbRAGConfig(vector=vector).get_vector_config().chunking.get()
    parts = [chunk.content for chunk in chunker.chunk_text(_sentences(10))]

    assert chunker.config.chunk_overlap == 0
    assert all(len(part) <= chunk_size for part in parts)
    assert _words(" ".join(parts)) == _words(_sentences(10))


def test_overlap_larger_than_the_chunk_size_is_still_rejected_for_other_strategies():
    with pytest.raises(ValueError, match="chunk_overlap must be less than chunk_size"):
        ChunkConfig(type="semantic", chunk_size=200, chunk_overlap=200)
