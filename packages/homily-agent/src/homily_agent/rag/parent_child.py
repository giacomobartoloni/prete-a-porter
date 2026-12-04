"""Deterministic experimental canonical children and bounded context parents."""

import json
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from homily_agent.rag.bible_parser import Verse

MAX_BODY_CHARS = 2500
CONTEXT_BUDGET = 11998


@dataclass(frozen=True)
class CanonicalChunk:
    """Original evidence text and actual canonical metadata."""

    chunk_id: str
    content: str
    metadata: dict


@dataclass(frozen=True)
class Child:
    """Searchable fragment linked to one or more original-text parents."""

    chunk: CanonicalChunk
    parent_ids: tuple[str, ...]


def label(chunk: CanonicalChunk) -> str:
    """Label actual evidence, never the requested span."""
    meta = chunk.metadata
    if meta["source"] == "CCC":
        return f"CCC §{meta['paragraph_num']}"
    return f"Bible {meta['abbreviation']} {meta['chapter']},{meta['verse_start']}-{meta['verse_end']}"


def embedding_text(chunk: CanonicalChunk, enriched: bool) -> str:
    """Enrich the encoder input without modifying evidence text."""
    if not enriched:
        return chunk.content
    name = chunk.metadata.get("book", "Catechismo della Chiesa Cattolica")
    return f"{name}\n{label(chunk)}\n\n{chunk.content}"


def _bible_chunk(verses: Sequence[Verse], kind: str) -> CanonicalChunk:
    first, last = verses[0], verses[-1]
    return CanonicalChunk(
        f"{kind}_{first.abbreviation}_{first.chapter}_{first.verse}_{last.verse}",
        " ".join(verse.text for verse in verses),
        {
            "source": "Bible", "book": first.book, "abbreviation": first.abbreviation,
            "chapter": first.chapter, "verse_start": first.verse, "verse_end": last.verse,
        },
    )


def build_bible(
    verses: Iterable[Verse],
    count_tokens: Callable[[CanonicalChunk], int],
    *,
    child_tokens: int = 128,
    parent_verses: int = 8,
    overlap: int = 2,
) -> tuple[list[Child], dict[str, CanonicalChunk]]:
    """Pack verse-preserving windows; split gaps, never cross chapters."""
    if child_tokens < 1 or parent_verses < 1 or overlap < 0:
        raise ValueError("Invalid chunking bounds")
    chapters: dict[tuple[str, int], list[Verse]] = defaultdict(list)
    for verse in verses:
        if not verse.abbreviation or verse.chapter < 1 or verse.verse < 1 or not verse.text.strip():
            raise ValueError("Invalid source verse")
        chapters[verse.abbreviation, verse.chapter].append(verse)
    if not chapters:
        raise ValueError("No Bible verses")
    children: list[Child] = []
    parents: dict[str, CanonicalChunk] = {}
    for chapter in sorted(chapters):
        ordered = sorted(chapters[chapter], key=lambda verse: verse.verse)
        if len({v.verse for v in ordered}) != len(ordered) or len({v.book for v in ordered}) != 1:
            raise ValueError("Duplicate or ambiguous canonical verse")
        runs: list[list[Verse]] = []
        for verse in ordered:
            if not runs or verse.verse != runs[-1][-1].verse + 1:
                runs.append([])
            runs[-1].append(verse)
        for run in runs:
            blocks: dict[int, list[Verse]] = defaultdict(list)
            for verse in run:
                blocks[(verse.verse - 1) // parent_verses].append(verse)
            local_parents = [_bible_chunk(block, "parent") for block in blocks.values()]
            parents.update({parent.chunk_id: parent for parent in local_parents})
            start = 0
            while start < len(run):
                end = start + 1
                while end < len(run) and count_tokens(_bible_chunk(run[start:end + 1], "child")) <= child_tokens:
                    end += 1
                child = _bible_chunk(run[start:end], "child")
                # An oversized single verse is retained; the caller checks each
                # encoder's actual maximum before encoding, never truncates it.
                matches = []
                for parent in local_parents:
                    size = min(child.metadata["verse_end"], parent.metadata["verse_end"]) - max(
                        child.metadata["verse_start"], parent.metadata["verse_start"]
                    ) + 1
                    if size > 0:
                        matches.append((-size, parent.metadata["verse_start"], parent.chunk_id))
                children.append(Child(child, tuple(item[2] for item in sorted(matches))))
                if end == len(run):
                    break
                start = max(start + 1, end - overlap)
    return children, parents


def build_catechism(
    paragraphs: Iterable[CanonicalChunk],
    count_tokens: Callable[[CanonicalChunk], int],
    *,
    child_tokens: int = 128,
) -> tuple[list[Child], dict[str, CanonicalChunk]]:
    """Keep the original paragraph as parent; split only its search text."""
    if child_tokens < 1:
        raise ValueError("Invalid child token budget")
    children = []
    parents = {}
    for paragraph in paragraphs:
        number = paragraph.metadata.get("paragraph_num")
        if paragraph.metadata.get("source") != "CCC" or type(number) is not int or number < 1 or not paragraph.content.strip():
            raise ValueError("Invalid Catechism paragraph")
        identifier = f"parent_ccc_{number}"
        if identifier in parents:
            raise ValueError("Duplicate Catechism paragraph")
        parents[identifier] = CanonicalChunk(identifier, paragraph.content, paragraph.metadata)
        words = paragraph.content.split()
        start = 0
        while start < len(words):
            end = start + 1

            def make(stop: int) -> CanonicalChunk:
                return CanonicalChunk(f"child_ccc_{number}_{start}_{stop}", " ".join(words[start:stop]), paragraph.metadata)

            while end < len(words) and count_tokens(make(end + 1)) <= child_tokens:
                end += 1
            children.append(Child(make(end), (identifier,)))
            start = end
    return children, parents


def expand(ranked: Iterable[Child], parents: dict[str, CanonicalChunk]) -> list[CanonicalChunk]:
    """Preserve first child rank and deduplicate parent identity."""
    ids = dict.fromkeys(parent_id for child in ranked for parent_id in child.parent_ids)
    return [parents[parent_id] for parent_id in ids]


def pack_context(candidates: Iterable[CanonicalChunk]) -> tuple[list[CanonicalChunk], list[str], int]:
    """Simulate whole-source packing under the generator's serialized budget."""
    supplied = []
    skipped = []
    seen = set()
    cost = 0
    for candidate in candidates:
        if candidate.chunk_id in seen:
            continue
        seen.add(candidate.chunk_id)
        body = candidate.content.strip()
        source = {"id": f"S{len(supplied) + 1}", "source": label(candidate), "content": body}
        size = len(json.dumps(source, ensure_ascii=False)) + 2
        if not body or len(body) > MAX_BODY_CHARS or cost + size > CONTEXT_BUDGET:
            skipped.append(candidate.chunk_id)
            continue
        supplied.append(candidate)
        cost += size
    return supplied, skipped, cost
