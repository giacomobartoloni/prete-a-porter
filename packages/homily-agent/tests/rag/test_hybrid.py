from homily_agent.rag.hybrid import fuse
from homily_agent.rag.retrieval import RetrievedDocument


def doc(cid):
    return RetrievedDocument(content=cid, source="fixture", score=0.5, metadata={}, chunk_id=cid)


def test_shared_hit_wins():
    result = fuse([[doc("a"), doc("b")], [doc("b"), doc("c")]], 3)
    assert [d.chunk_id for d in result] == ["b", "a", "c"]


def test_duplicate_in_one_channel_does_not_inflate_score():
    result = fuse([[doc("a"), doc("a")]], 5)
    assert len(result) == 1
    assert result[0].score == 1 / 61
