"""Candidate chunking and context policies, without a model or database."""

import pytest

from homily_agent.rag.bible_parser import Verse
from homily_agent.rag.parent_child import (
    CanonicalChunk, build_bible, build_catechism, embedding_text, expand, pack_context,
)


def verse(number, chapter=15, text="word word"):
    return Verse("VANGELO SECONDO LUCA", "Lc", chapter, number, text, "NT", "Vangeli", "gospel")


def count(chunk):
    return len(chunk.content.split())


def test_complete_coverage_and_no_gap_or_chapter_crossing():
    verses = [verse(n) for n in (1, 2, 4, 5, 6, 7, 8, 9)] + [verse(1, chapter=16)]
    children, parents = build_bible(reversed(verses), count, child_tokens=6)
    expected = {(v.chapter, v.verse) for v in verses}
    for chunks in ([child.chunk for child in children], list(parents.values())):
        actual = {
            (chunk.metadata["chapter"], number)
            for chunk in chunks
            for number in range(chunk.metadata["verse_start"], chunk.metadata["verse_end"] + 1)
        }
        assert actual == expected
    assert len({child.chunk.chunk_id for child in children}) == len(children)


def test_overlapping_children_expand_to_deduplicated_parents_in_rank_order():
    children, parents = build_bible([verse(n) for n in range(1, 17)], count, child_tokens=6)
    crossing = next(child for child in children if len(child.parent_ids) == 2)
    result = expand([crossing, crossing, children[0]], parents)
    assert [parent.chunk_id for parent in result] == list(crossing.parent_ids)
    assert all(len(parent.content.split()) == 16 for parent in result)


def test_oversized_verse_remains_intact_and_progresses():
    children, _ = build_bible([verse(1, text="long " * 100), verse(2)], count, child_tokens=4)
    assert len(children) == 2
    assert children[0].chunk.content == "long " * 100


def test_duplicate_verse_is_rejected():
    with pytest.raises(ValueError, match="Duplicate"):
        build_bible([verse(1), verse(1)], count)


def test_catechism_children_do_not_replace_original_paragraph():
    paragraph = CanonicalChunk("ccc_263", "a b c d e f g h", {"source": "CCC", "paragraph_num": 263})
    children, parents = build_catechism([paragraph], count, child_tokens=3)
    assert len(children) == 3
    assert expand(children, parents)[0].content == paragraph.content
    assert "CCC §263" in embedding_text(children[0].chunk, True)
    assert embedding_text(children[0].chunk, False) == "a b c"


def test_whole_source_budget_preserves_content_and_deduplication():
    meta = {"source": "CCC", "paragraph_num": 1}
    oversized = CanonicalChunk("oversized", "x" * 2501, meta)
    valid = CanonicalChunk("valid", '"quoted"\n' * 100, meta)
    supplied, skipped, cost = pack_context([oversized, valid, valid])
    assert supplied == [valid]
    assert skipped == ["oversized"]
    assert cost <= 11998


def test_aggregate_budget_skips_without_truncating():
    chunks = [CanonicalChunk(str(n), "x" * 2500, {"source": "CCC", "paragraph_num": n + 1}) for n in range(10)]
    supplied, skipped, cost = pack_context(chunks)
    assert len(supplied) == 4
    assert len(skipped) == 6
    assert cost <= 11998
