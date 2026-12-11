from pathlib import Path

import pytest

from store import Store, normalize, split_text


@pytest.fixture
def store(tmp_path: Path):
    s = Store(tmp_path / "test.db")
    yield s
    s.close()


def test_normalize_merges_case_and_punctuation():
    assert normalize("  IBM, Inc. ") == normalize("ibm inc")


def test_split_text_respects_limit():
    text = ("Sentence number one is here. " * 200).strip()
    pieces = split_text(text, limit=300)
    assert pieces and all(len(p) <= 300 for p in pieces)
    assert "".join(pieces).replace(" ", "").replace("\n", "") == text.replace(" ", "").replace("\n", "")


def test_add_document_and_reject_duplicate(store):
    doc_id, count = store.add_document("a.pdf", "hash1", ["Page one text.", "Page two text."])
    assert count == 2
    with pytest.raises(ValueError):
        store.add_document("a-copy.pdf", "hash1", ["x"])
    assert store.find_document("a.pdf")["id"] == doc_id


def test_save_extraction_merges_entities_across_chunks(store):
    store.add_document("a.pdf", "h1", ["Alice works at Acme.", "Acme makes rockets."])
    chunks = store.pending_chunks(1, 0, 10)
    store.save_extraction(chunks[0]["id"], [{"name": "Alice", "type": "person"}, {"name": "Acme", "type": "company"}],
                          [{"source": "Alice", "relation": "works at", "target": "Acme"}])
    store.save_extraction(chunks[1]["id"], [{"name": "acme", "type": ""}],
                          [{"source": "Acme", "relation": "makes", "target": "rockets"}])
    stats = store.stats()
    assert stats["entities"] == 3  # Alice, Acme (merged), rockets
    assert stats["relations"] == 2
    assert store.pending_count(1) == 0


def test_search_returns_page_and_graph(store):
    store.add_document("a.pdf", "h1", ["Alice works at Acme on page one."])
    chunk = store.pending_chunks(1, 0, 10)[0]
    store.save_extraction(chunk["id"], [{"name": "Alice", "type": "person"}],
                          [{"source": "Alice", "relation": "works at", "target": "Acme"}])
    hits = store.search_chunks("Acme")
    assert hits and hits[0]["page"] == 1 and hits[0]["document"] == "a.pdf"
    ent = store.find_entities("alice")[0]
    rel = store.neighbourhood(ent["id"])[0]
    assert rel["target"] == "Acme" and rel["document"] == "a.pdf" and rel["page"] == 1


def test_remove_document_cleans_up_its_graph_only(store):
    store.add_document("a.pdf", "h1", ["Alice works at Acme."])
    store.add_document("b.pdf", "h2", ["Acme is in Paris."])
    a_chunk = store.pending_chunks(1, 0, 10)[0]
    b_chunk = store.pending_chunks(2, 0, 10)[0]
    store.save_extraction(a_chunk["id"], [], [{"source": "Alice", "relation": "works at", "target": "Acme"}])
    store.save_extraction(b_chunk["id"], [], [{"source": "Acme", "relation": "located in", "target": "Paris"}])

    removed = store.remove_document(1)
    assert removed == 1  # only Alice is orphaned; Acme and Paris stay because b.pdf still mentions them
    names = {e["name"] for e in store.find_entities("acme paris alice")}
    assert names == {"Acme", "Paris"}
    assert store.stats()["relations"] == 1
