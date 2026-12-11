"""Export the knowledge graph to a single Gephi file: gephi/graph.gexf.

Gephi opens this file directly (File -> Open), so nodes, names and
connections all load together. The CSV files are written too, as a backup.

Usage:
    python export_gephi.py                     (uses knowledge.db next to this file)
    python export_gephi.py path\\to\\knowledge.db
"""
import csv
import sqlite3
import sys
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
DB = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "knowledge.db"
OUT = HERE / "gephi"


def attr(value):
    """Escape text for use inside a double-quoted XML attribute."""
    return escape(str(value), {'"': "&quot;"})


def main():
    if not DB.exists():
        sys.exit(f"No database at {DB}. Load some PDFs first.")
    OUT.mkdir(exist_ok=True)
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row

    nodes = con.execute("SELECT id, name, kind FROM entities ORDER BY id").fetchall()
    edges = con.execute(
        """
        SELECT r.id, r.source_id, r.target_id, r.label, d.name AS document, c.page
        FROM relations r
        JOIN chunks c ON c.id = r.chunk_id
        JOIN documents d ON d.id = c.doc_id
        ORDER BY r.id
        """
    ).fetchall()

    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gexf xmlns="http://gexf.net/1.2draft" version="1.2">',
        '<graph mode="static" defaultedgetype="directed">',
        '<attributes class="node">',
        '<attribute id="0" title="type" type="string"/>',
        '</attributes>',
        '<attributes class="edge">',
        '<attribute id="0" title="document" type="string"/>',
        '<attribute id="1" title="page" type="integer"/>',
        '</attributes>',
        '<nodes>',
    ]
    for n in nodes:
        parts.append(
            f'<node id="{n["id"]}" label="{attr(n["name"])}">'
            f'<attvalues><attvalue for="0" value="{attr(n["kind"] or "unspecified")}"/></attvalues>'
            f'</node>'
        )
    parts.append('</nodes>')
    parts.append('<edges>')
    for e in edges:
        parts.append(
            f'<edge id="{e["id"]}" source="{e["source_id"]}" target="{e["target_id"]}" '
            f'label="{attr(e["label"])}">'
            f'<attvalues>'
            f'<attvalue for="0" value="{attr(e["document"])}"/>'
            f'<attvalue for="1" value="{e["page"]}"/>'
            f'</attvalues></edge>'
        )
    parts.append('</edges>')
    parts.append('</graph>')
    parts.append('</gexf>')
    (OUT / "graph.gexf").write_text("\n".join(parts), encoding="utf-8")

    with (OUT / "nodes.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Id", "Label", "Type"])
        for n in nodes:
            w.writerow([n["id"], n["name"], n["kind"] or "unspecified"])
    with (OUT / "edges.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Source", "Target", "Type", "Label", "Document", "Page"])
        for e in edges:
            w.writerow([e["source_id"], e["target_id"], "Directed", e["label"], e["document"], e["page"]])

    print(f"Wrote {len(nodes)} nodes and {len(edges)} edges to {OUT / 'graph.gexf'}")


if __name__ == "__main__":
    main()