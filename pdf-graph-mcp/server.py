"""Local MCP server: lets Claude desktop add PDFs, build a knowledge graph, and answer from it.

Claude does the reading and extraction. This server stores what Claude sends and
serves search results back. No LLM API key is needed.

Run by Claude desktop (see README), not by hand.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from pypdf import PdfReader

from store import Store, file_sha256

DB_PATH = Path(os.environ.get("PDF_GRAPH_DB", Path(__file__).with_name("knowledge.db")))
BATCH_DEFAULT = 10
DATA_DIR = Path(os.environ.get("PDF_GRAPH_DATA", Path(__file__).with_name("data")))


mcp = FastMCP("pdf-graph")
_store: Store | None = None


def store() -> Store:
    global _store
    if _store is None:
        _store = Store(DB_PATH)
    return _store


def extract_pages(path: Path) -> list[str]:
    reader = PdfReader(str(path))
    return [(page.extract_text() or "") for page in reader.pages]


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)



def _add_one(pdf: Path) -> dict:
    """Add one PDF. Returns a dict with a 'status' of added, skipped or failed."""
    if not pdf.is_file() or pdf.suffix.lower() != ".pdf":
        return {"file": str(pdf), "status": "failed", "reason": "Not a PDF file"}
    try:
        pages = extract_pages(pdf)
    except Exception as exc:
        return {"file": pdf.name, "status": "failed", "reason": f"Could not read: {exc}"}
    if not any(p.strip() for p in pages):
        return {"file": pdf.name, "status": "failed",
                "reason": "No extractable text. It may be a scanned PDF, which needs OCR first."}
    try:
        doc_id, chunk_count = store().add_document(pdf.name, file_sha256(pdf), pages)
    except ValueError as exc:
        return {"file": pdf.name, "status": "skipped", "reason": str(exc)}
    return {"file": pdf.name, "status": "added", "document_id": doc_id,
            "pages": len(pages), "chunks": chunk_count}


@mcp.tool()
def add_pdf(path: str) -> str:
    """Add a PDF to the knowledge base by its full local path.

    Splits the text into chunks and stores them. The chunks are not in the graph yet:
    call get_chunks next, then save_extraction for each batch.
    """
    result = _add_one(Path(path).expanduser())
    if result["status"] == "added":
        result["next"] = f"Call get_chunks(document='{result['document_id']}') and then save_extraction for each chunk."
    return _json(result)


@mcp.tool()
def add_folder(path: str = "") -> str:
    """Add every PDF in a folder. Leave path empty to use the 'data' folder next to server.py.

    PDFs already in the knowledge base are skipped, so this is safe to run again after
    adding new files. Afterwards, call get_chunks and save_extraction for each new document.
    """
    folder = Path(path).expanduser() if path.strip() else DATA_DIR
    if not folder.is_dir():
        return f"Folder not found: {folder}. Create it, or pass a different path."
    files = sorted(f for f in folder.iterdir() if f.is_file() and f.suffix.lower() == ".pdf")
    if not files:
        return f"No PDF files in {folder}."
    results = [_add_one(f) for f in files]
    return _json({
        "folder": str(folder),
        "added": sum(r["status"] == "added" for r in results),
        "skipped": sum(r["status"] == "skipped" for r in results),
        "failed": sum(r["status"] == "failed" for r in results),
        "files": results,
        "next": "For each added document, call get_chunks(document=<document_id>) and save_extraction for each chunk.",
    })


@mcp.tool()
def get_chunks(document: str, batch_size: int = BATCH_DEFAULT) -> str:
    """Return the next batch of chunks from a document that still need graph extraction.

    `document` is a document id or file name. For each chunk, read the text and call
    save_extraction with the entities and relations you find in it. When this returns
    no chunks, the document is fully extracted.
    """
    doc = store().find_document(document)
    if doc is None:
        return f"No document matches '{document}'. Use list_documents to see what's loaded."
    chunks = store().pending_chunks(doc["id"], offset=0, limit=max(1, min(batch_size, 25)))
    remaining = store().pending_count(doc["id"])
    if not chunks:
        return f"Document '{doc['name']}' is fully extracted. Nothing left to process."
    return _json({
        "document_id": doc["id"],
        "remaining_chunks": remaining,
        "chunks": chunks,
        "instructions": (
            "For each chunk, call save_extraction(chunk_id, entities, relations). "
            "Entities: [{name, type}] for people, organizations, places, concepts, terms. "
            "Relations: [{source, relation, target}] using entity names exactly as listed in entities. "
            "Use short, consistent names so the same thing gets the same name across chunks."
        ),
    })


@mcp.tool()
def save_extraction(chunk_id: int, entities: list[dict], relations: list[dict]) -> str:
    """Save the entities and relations found in one chunk.

    entities: list of {"name": "...", "type": "..."}
    relations: list of {"source": "...", "relation": "...", "target": "..."}
    """
    try:
        result = store().save_extraction(int(chunk_id), entities or [], relations or [])
    except (ValueError, KeyError, TypeError) as exc:
        return f"Not saved: {exc}. Check that every entity has a name and every relation has source, relation and target."
    return _json({"chunk_id": chunk_id, **result})


@mcp.tool()
def search(query: str, limit: int = 5) -> str:
    """Find passages and graph connections relevant to a question.

    Returns matching text passages (with document name and page) and the relations
    of any entities that match the query words. Answer from these results and cite
    the document and page.
    """
    s = store()
    passages = s.search_chunks(query, limit=max(1, min(limit, 15)))
    entities = s.find_entities(query, limit=5)
    connections = []
    for ent in entities:
        connections.append({"entity": ent["name"], "type": ent["kind"], "relations": s.neighbourhood(ent["id"])})
    return _json({
        "passages": [
            {"document": p["document"], "page": p["page"], "text": p["text"]} for p in passages
        ],
        "graph_connections": connections,
        "note": "" if (passages or connections) else "Nothing matched. Try different keywords.",
    })


@mcp.tool()
def list_documents() -> str:
    """List loaded documents, their page and chunk counts, and extraction progress."""
    return _json({"documents": store().list_documents(), "totals": store().stats()})


@mcp.tool()
def remove_document(document: str) -> str:
    """Remove a document and every chunk, entity and relation it contributed."""
    s = store()
    doc = s.find_document(document)
    if doc is None:
        return f"No document matches '{document}'."
    orphans = s.remove_document(doc["id"])
    return _json({"removed": doc["name"], "entities_removed": orphans})


if __name__ == "__main__":
    mcp.run()
