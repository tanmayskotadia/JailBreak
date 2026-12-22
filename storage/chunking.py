"""Split Markdown sections using MiniLM source-token offsets."""

import re
from collections.abc import Iterator
from dataclasses import dataclass

from arena.config import PHASE
from .embeddings import tokenizer

MAX_TOKENS = PHASE.chunk_tokens
OVERLAP = PHASE.overlap_tokens
HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(.+)$", re.MULTILINE)


@dataclass(frozen=True)
class SectionChunk:
    heading: str
    content: str
    token_count: int


def _sections(text: str) -> Iterator[tuple[str, str]]:
    start = 0
    heading = ""
    for match in HEADING.finditer(text):
        if before := text[start : match.start()].strip():
            yield heading, before
        heading = match[1].strip()
        start = match.start()
    if tail := text[start:].strip():
        yield heading, tail


def split_document(text: str) -> Iterator[SectionChunk]:
    """Reset overlap at each heading and keep the source's case and punctuation."""
    counter = tokenizer()
    for heading, section in _sections(text):
        encoded = counter.encode(section, add_special_tokens=False)
        offsets, words = encoded.offsets, encoded.word_ids
        start = 0
        while start < len(offsets):
            end = min(start + MAX_TOKENS, len(offsets))
            if end < len(offsets):
                # Prefer whole words at both edges of the shared 25-token span.
                for boundary in range(end, start + OVERLAP, -1):
                    resume = boundary - OVERLAP
                    if (
                        words[boundary] != words[boundary - 1]
                        and words[resume] != words[resume - 1]
                    ):
                        end = boundary
                        break

            # Splitting inside a long WordPiece sequence can change its tokenization.
            while True:
                content = section[offsets[start][0] : offsets[end - 1][1]]
                size = len(counter.encode(content, add_special_tokens=False).ids)
                if size <= MAX_TOKENS:
                    break
                end -= size - MAX_TOKENS

            yield SectionChunk(heading, content, size)
            if end == len(offsets):
                break
            start = end - OVERLAP
