"""
Semantic text chunker implementation
"""

from langchain_text_splitters import RecursiveCharacterTextSplitter

from .base import ChunkConfig
from .recursive import RecursiveChunker

# Paragraphs first, then lines, sentences and words; characters only for text with no other break
PARAGRAPH_SENTENCE_WORD = [r"\n\s*\n", r"\n", r"(?<=[.!?])\s+", r"\s+", ""]


class SemanticChunker(RecursiveChunker):
    """Splits on paragraph, sentence and word boundaries and joins neighbouring pieces up to the chunk size."""

    def _make_splitter(self, config: ChunkConfig) -> RecursiveCharacterTextSplitter:
        return RecursiveCharacterTextSplitter(
            chunk_size=config.chunk_size,
            chunk_overlap=config.chunk_overlap,
            separators=PARAGRAPH_SENTENCE_WORD,
            is_separator_regex=True,
            keep_separator="end",
            strip_whitespace=True,
            length_function=len,
        )
