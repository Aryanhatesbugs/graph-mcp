import json
import sys
from pathlib import Path

import pytest
from reportlab.pdfgen import canvas

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import server  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "DB_PATH", tmp_path / "k.db")
    monkeypatch.setattr(server, "_store", None)
    yield
    if server._store:
        server._store.close()
    monkeypatch.setattr(server, "_store", None)


def make_pdf(path: Path, pages: list[str]):
    c = canvas.Canvas(str(path))
    for text in pages:
        y = 750
        for line in text.split("\n"):
            c.drawString(60, y, line)
            y -= 18
        c.showPage()
    c.save()
    return path


def test_full_ingest_and_query_flow(tmp_path):
    pdf = make_pdf(tmp_path / "company.pdf", [
        "Acme Corporation was founded by Alice Smith in 1990.",
        "Acme builds rockets for NASA missions.",
    ])
    added = json.loads(server.add_pdf(str(pdf)))
    assert added["pages"] == 2 and added["chunks"] >= 2
    doc_id = added["document_id"]

    batch = json.loads(server.get_chunks(str(doc_id)))
    assert len(batch["chunks"]) >= 2
    c1, c2 = batch["chunks"][0], batch["chunks"][1]
    server.save_extraction(c1["id"], [{"name": "Alice Smith", "type": "person"}, {"name": "Acme Corporation", "type": "company"}],
                           [{"source": "Alice Smith", "relation": "founded", "target": "Acme Corporation"}])
    server.save_extraction(c2["id"], [{"name": "NASA", "type": "organization"}],
                           [{"source": "Acme Corporation", "relation": "builds rockets for", "target": "NASA"}])

    answer = json.loads(server.search("Who founded Acme?"))
    assert answer["passages"], "expected a matching passage"
    assert answer["passages"][0]["document"] == "company.pdf"
    connections = {c["entity"]: c["relations"] for c in answer["graph_connections"]}
    assert "Acme Corporation" in connections
    assert any(r["source"] == "Alice Smith" for r in connections["Acme Corporation"])

    assert "fully extracted" in server.get_chunks(str(doc_id))

    listed = json.loads(server.list_documents())
    assert listed["documents"][0]["extracted_chunks"] == listed["documents"][0]["chunks"]


def test_duplicate_pdf_is_rejected(tmp_path):
    pdf = make_pdf(tmp_path / "same.pdf", ["Some text here."])
    server.add_pdf(str(pdf))
    assert "already added" in server.add_pdf(str(pdf))


def test_remove_document_tool(tmp_path):
    pdf = make_pdf(tmp_path / "gone.pdf", ["Temporary content about widgets."])
    doc_id = json.loads(server.add_pdf(str(pdf)))["document_id"]
    assert "gone.pdf" in server.remove_document(str(doc_id))
    assert json.loads(server.list_documents())["totals"]["documents"] == 0


def test_non_pdf_and_missing_file_are_reported(tmp_path):
    assert "Not a PDF" in server.add_pdf(str(tmp_path / "missing.pdf"))
    txt = tmp_path / "note.txt"
    txt.write_text("hello")
    assert "Not a PDF" in server.add_pdf(str(txt))
