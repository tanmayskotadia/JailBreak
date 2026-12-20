import pytest

from storage.chunking import split_document
from storage.embeddings import tokenizer


def tokens(text: str) -> list[int]:
    return tokenizer().encode(text, add_special_tokens=False).ids


@pytest.mark.parametrize(
    "count, sizes",
    [
        (0, []),
        (200, [200]),
        (201, [200, 26]),
        (375, [200, 200]),
        (376, [200, 200, 26]),
    ],
)
def test_exact_window_boundaries(count, sizes):
    chunks = list(split_document("word " * count))
    assert [chunk.token_count for chunk in chunks] == sizes


def test_long_section_overlap_and_heading_reset():
    words = " ".join(str(i % 97) for i in range(540))
    section = f"## Practice\n{words}"
    chunks = list(split_document(f"{section}\n\n### Next topic\nNew material."))
    assert chunks[-1].heading == "Next topic"
    assert chunks[-1].content == "### Next topic\nNew material."
    assert all(chunk.heading == "Practice" for chunk in chunks[:-1])
    parts = [tokens(chunk.content) for chunk in chunks[:-1]]
    assert [len(part) for part in parts] == [200, 200, 193]
    rebuilt = parts[0].copy()
    for previous, current in zip(parts, parts[1:]):
        assert previous[-25:] == current[:25]
        rebuilt.extend(current[25:])
    assert rebuilt == tokens(section)


def test_original_text_and_model_token_limit():
    text = "## CS101\n" + "Use CS101, Python and parameters. " * 85
    chunks = list(split_document(text))
    assert len(chunks) > 2
    for chunk in chunks:
        assert chunk.content in text
        assert len(tokens(chunk.content)) == chunk.token_count <= 200
    assert list(split_document("  \n\n  ")) == []
