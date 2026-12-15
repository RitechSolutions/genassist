"""
Simple text chunker implementation that splits text using separators
"""

from langchain_text_splitters import RecursiveCharacterTextSplitter

from .base import ChunkConfig
from .recursive import RecursiveChunker

DEFAULT_SEPARATORS = ["\n\n", "\n", " ", ""]


class SimpleChunker(RecursiveChunker):
    """Splits at the chosen separators and joins neighbouring pieces up to the chunk size, without overlap."""

    def _make_splitter(self, config: ChunkConfig) -> RecursiveCharacterTextSplitter:
        return RecursiveCharacterTextSplitter(
            chunk_size=config.chunk_size,
            chunk_overlap=0,
            separators=_with_character_fallback(config.separators or DEFAULT_SEPARATORS),
            keep_separator="end" if config.keep_separator else False,
            strip_whitespace=config.strip_whitespace,
            length_function=len,
        )


def _with_character_fallback(separators: list[str]) -> list[str]:
    """Text with none of the separators is still cut at the chunk size."""
    return separators if "" in separators else [*separators, ""]
