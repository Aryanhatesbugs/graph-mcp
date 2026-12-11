"""SQLite-backed storage: documents, text chunks, a knowledge graph, and full-text search.

Everything lives in one local file, so there is no server to install.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    sha256      TEXT NOT NULL UNIQUE,
    pages       INTEGER NOT NULL,
    added_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chunks (
    id          INTEGER PRIMARY KEY,
    doc_id      INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page        INTEGER NOT NULL,
    position    INTEGER NOT NULL,
    text        TEXT NOT NULL,
    extracted   INTEGER NOT NULL DEFAULT 0   -- 1 once the graph has been saved for this chunk
);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, content='chunks', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;

CREATE TABLE IF NOT EXISTS entities (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    norm        TEXT NOT NULL UNIQUE,   -- normalized name used for matching
    kind        TEXT NOT NULL DEFAULT ''
);

-- Every entity mention and relation records the chunk it came from, so removing
-- a document can remove exactly what it contributed.
CREATE TABLE IF NOT EXISTS mentions (
    entity_id   INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    chunk_id    INTEGER NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
    PRIMARY KEY (entity_id, chunk_id)
);

CREATE TABLE IF NOT EXISTS relations (
    id          INTEGER PRIMARY KEY,
    source_id   INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    target_id   INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    label       TEXT NOT NULL,
    chunk_id    INTEGER NOT NULL REFERENCES chunks(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS relations_source ON relations(source_id);
CREATE INDEX IF NOT EXISTS relations_target ON relations(target_id);
"""

CHUNK_CHARS = 1200


def normalize(name: str) -> str:
    """Lowercase, collapse whitespace, drop punctuation. Used to match entity names."""
    cleaned = re.sub(r"[^\w\s]", " ", name.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def split_text(text: str, limit: int = CHUNK_CHARS) -> list[str]:
    """Split text into pieces of roughly `limit` characters, breaking at paragraph or sentence edges."""
    text = text.strip()
    if not text:
        return []
    pieces: list[str] = []
    current = ""
    for paragraph in re.split(r"\n\s*\n", text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        while len(paragraph) > limit:
            cut = paragraph.rfind(". ", 0, limit)
            cut = cut + 1 if cut > limit // 2 else limit
            if current:
                pieces.append(current)
                current = ""
            pieces.append(paragraph[:cut].strip())
            paragraph = paragraph[cut:].strip()
        if current and len(current) + len(paragraph) + 2 > limit:
            pieces.append(current)
            current = paragraph
        else:
            current = f"{current}\n\n{paragraph}" if current else paragraph
    if current:
        pieces.append(current)
    return pieces


class Store:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    # ----- documents -------------------------------------------------------

    def add_document(self, name: str, sha256: str, pages: list[str]) -> tuple[int, int]:
        """Store a document and its chunks. Returns (doc_id, chunk_count).

        `pages` is the extracted text for each page, in order.
        Raises ValueError if the same file (by hash) was already added.
        """
        existing = self.conn.execute("SELECT id FROM documents WHERE sha256 = ?", (sha256,)).fetchone()
        if existing:
            raise ValueError(f"This file was already added as document {existing['id']}.")
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO documents (name, sha256, pages, added_at) VALUES (?, ?, ?, ?)",
                (name, sha256, len(pages), datetime.now(timezone.utc).isoformat(timespec="seconds")),
            )
            doc_id = cur.lastrowid
            position = 0
            for page_number, page_text in enumerate(pages, start=1):
                for piece in split_text(page_text):
                    self.conn.execute(
                        "INSERT INTO chunks (doc_id, page, position, text) VALUES (?, ?, ?, ?)",
                        (doc_id, page_number, position, piece),
                    )
                    position += 1
            count = self.conn.execute("SELECT COUNT(*) FROM chunks WHERE doc_id = ?", (doc_id,)).fetchone()[0]
        return doc_id, count

    def find_document(self, name_or_id: str) -> sqlite3.Row | None:
        if name_or_id.isdigit():
            row = self.conn.execute("SELECT * FROM documents WHERE id = ?", (int(name_or_id),)).fetchone()
            if row:
                return row
        return self.conn.execute(
            "SELECT * FROM documents WHERE name = ? ORDER BY id DESC LIMIT 1", (name_or_id,)
        ).fetchone()

    def list_documents(self) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT d.id, d.name, d.pages, d.added_at,
                   COUNT(c.id) AS chunks,
                   SUM(CASE WHEN c.extracted = 1 THEN 1 ELSE 0 END) AS extracted_chunks
            FROM documents d LEFT JOIN chunks c ON c.doc_id = d.id
            GROUP BY d.id ORDER BY d.id
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def remove_document(self, doc_id: int) -> int:
        """Delete a document and everything it contributed. Returns the number of entities removed."""
        with self.conn:
            self.conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
            # Entities that no chunk mentions any more are orphans; drop them.
            orphan_cur = self.conn.execute(
                "DELETE FROM entities WHERE id NOT IN (SELECT entity_id FROM mentions)"
            )
            self.conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        return orphan_cur.rowcount

    # ----- chunks ----------------------------------------------------------

    def pending_chunks(self, doc_id: int, offset: int, limit: int) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT id, page, text FROM chunks
            WHERE doc_id = ? AND extracted = 0
            ORDER BY position LIMIT ? OFFSET ?
            """,
            (doc_id, limit, offset),
        ).fetchall()
        return [dict(r) for r in rows]

    def pending_count(self, doc_id: int) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM chunks WHERE doc_id = ? AND extracted = 0", (doc_id,)
        ).fetchone()[0]

    def save_extraction(self, chunk_id: int, entities: list[dict], relations: list[dict]) -> dict:
        """Store the entities and relations found in one chunk.

        entities: [{"name": str, "type": str}]
        relations: [{"source": str, "relation": str, "target": str}]
        Names that also appear as entities in other chunks are merged into one node.
        """
        chunk = self.conn.execute("SELECT id FROM chunks WHERE id = ?", (chunk_id,)).fetchone()
        if chunk is None:
            raise ValueError(f"No chunk with id {chunk_id}.")
        with self.conn:
            for entity in entities:
                entity_id = self._upsert_entity(entity["name"], entity.get("type", ""))
                self.conn.execute(
                    "INSERT OR IGNORE INTO mentions (entity_id, chunk_id) VALUES (?, ?)",
                    (entity_id, chunk_id),
                )
            for rel in relations:
                source_id = self._upsert_entity(rel["source"], "")
                target_id = self._upsert_entity(rel["target"], "")
                self.conn.execute(
                    "INSERT INTO relations (source_id, target_id, label, chunk_id) VALUES (?, ?, ?, ?)",
                    (source_id, target_id, rel["relation"].strip(), chunk_id),
                )
                self.conn.execute(
                    "INSERT OR IGNORE INTO mentions (entity_id, chunk_id) VALUES (?, ?)", (source_id, chunk_id)
                )
                self.conn.execute(
                    "INSERT OR IGNORE INTO mentions (entity_id, chunk_id) VALUES (?, ?)", (target_id, chunk_id)
                )
            self.conn.execute("UPDATE chunks SET extracted = 1 WHERE id = ?", (chunk_id,))
        return {"entities": len(entities), "relations": len(relations)}

    def _upsert_entity(self, name: str, kind: str) -> int:
        norm = normalize(name)
        if not norm:
            raise ValueError(f"Entity name is empty: {name!r}")
        row = self.conn.execute("SELECT id, kind FROM entities WHERE norm = ?", (norm,)).fetchone()
        if row:
            if kind and not row["kind"]:
                self.conn.execute("UPDATE entities SET kind = ? WHERE id = ?", (kind, row["id"]))
            return row["id"]
        cur = self.conn.execute(
            "INSERT INTO entities (name, norm, kind) VALUES (?, ?, ?)", (name.strip(), norm, kind)
        )
        return cur.lastrowid

    # ----- search ----------------------------------------------------------

    def search_chunks(self, query: str, limit: int = 5) -> list[dict]:
        terms = [t for t in re.findall(r"\w+", query) if t]
        if not terms:
            return []
        match = " OR ".join(f'"{t}"' for t in terms)
        rows = self.conn.execute(
            """
            SELECT c.id, c.page, c.text, d.name AS document, bm25(chunks_fts) AS score
            FROM chunks_fts
            JOIN chunks c ON c.id = chunks_fts.rowid
            JOIN documents d ON d.id = c.doc_id
            WHERE chunks_fts MATCH ?
            ORDER BY score LIMIT ?
            """,
            (match, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def find_entities(self, query: str, limit: int = 5) -> list[dict]:
        """Entities whose names contain any word from the query."""
        found: dict[int, dict] = {}
        for term in set(normalize(query).split()):
            if len(term) < 3:
                continue
            rows = self.conn.execute(
                "SELECT id, name, kind FROM entities WHERE norm LIKE ? LIMIT ?", (f"%{term}%", limit)
            ).fetchall()
            for r in rows:
                found[r["id"]] = dict(r)
        return list(found.values())[:limit]

    def neighbourhood(self, entity_id: int, limit: int = 20) -> list[dict]:
        """Relations touching an entity, with the document and page they came from."""
        rows = self.conn.execute(
            """
            SELECT s.name AS source, r.label AS relation, t.name AS target,
                   d.name AS document, c.page AS page
            FROM relations r
            JOIN entities s ON s.id = r.source_id
            JOIN entities t ON t.id = r.target_id
            JOIN chunks c ON c.id = r.chunk_id
            JOIN documents d ON d.id = c.doc_id
            WHERE r.source_id = ? OR r.target_id = ?
            LIMIT ?
            """,
            (entity_id, entity_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def stats(self) -> dict:
        def count(sql: str) -> int:
            return self.conn.execute(sql).fetchone()[0]

        return {
            "documents": count("SELECT COUNT(*) FROM documents"),
            "chunks": count("SELECT COUNT(*) FROM chunks"),
            "entities": count("SELECT COUNT(*) FROM entities"),
            "relations": count("SELECT COUNT(*) FROM relations"),
        }
