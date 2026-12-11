"""Draw the knowledge graph in knowledge.db as graph.html and open it in your browser.

Usage:
    python show_graph.py                     (uses knowledge.db next to this file)
    python show_graph.py path\\to\\knowledge.db
"""
import html
import math
import random
import sqlite3
import sys
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
DB = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "knowledge.db"
OUT = HERE / "graph.html"
MAX_NODES = 150
W, H = 1000, 700
PALETTE = ["#534AB7", "#0F6E56", "#D85A30", "#D4537E", "#378ADD", "#BA7517", "#639922", "#888780"]


def load(con):
    nodes = con.execute(
        """
        SELECT e.id, e.name, e.kind,
               (SELECT COUNT(*) FROM relations r WHERE r.source_id = e.id OR r.target_id = e.id) AS degree
        FROM entities e ORDER BY degree DESC LIMIT ?
        """,
        (MAX_NODES,),
    ).fetchall()
    ids = {n["id"] for n in nodes}
    edges = con.execute(
        """
        SELECT r.source_id, r.target_id, r.label, d.name AS doc, c.page
        FROM relations r
        JOIN chunks c ON c.id = r.chunk_id
        JOIN documents d ON d.id = c.doc_id
        """
    ).fetchall()
    edges = [e for e in edges if e["source_id"] in ids and e["target_id"] in ids]
    return nodes, edges


def layout(ids, edges, iters=300):
    """Force-directed layout: linked nodes pull together, all nodes push apart."""
    random.seed(7)
    pos = {i: [random.uniform(0, W), random.uniform(0, H)] for i in ids}
    n = len(ids)
    if n < 2:
        return pos
    k = math.sqrt(W * H / n)
    for step in range(iters):
        temp = (W / 10) * (1 - step / iters) + 0.5
        disp = {i: [0.0, 0.0] for i in ids}
        items = list(ids)
        for a in range(n):
            for b in range(a + 1, n):
                i, j = items[a], items[b]
                dx, dy = pos[i][0] - pos[j][0], pos[i][1] - pos[j][1]
                d = math.hypot(dx, dy) or 0.01
                f = k * k / d
                disp[i][0] += dx / d * f
                disp[i][1] += dy / d * f
                disp[j][0] -= dx / d * f
                disp[j][1] -= dy / d * f
        for e in edges:
            i, j = e["source_id"], e["target_id"]
            dx, dy = pos[i][0] - pos[j][0], pos[i][1] - pos[j][1]
            d = math.hypot(dx, dy) or 0.01
            f = d * d / k
            disp[i][0] -= dx / d * f
            disp[i][1] -= dy / d * f
            disp[j][0] += dx / d * f
            disp[j][1] += dy / d * f
        for i in ids:
            dx, dy = disp[i]
            d = math.hypot(dx, dy) or 0.01
            move = min(d, temp)
            pos[i][0] = min(W - 20, max(20, pos[i][0] + dx / d * move))
            pos[i][1] = min(H - 20, max(20, pos[i][1] + dy / d * move))
    return pos


def render(nodes, edges, pos):
    kinds = sorted({n["kind"] or "unspecified" for n in nodes})
    color = {kind: PALETTE[i % len(PALETTE)] for i, kind in enumerate(kinds)}
    legend = "".join(f'<span style="color:{color[k]}">&#9679; {html.escape(k)}</span>' for k in kinds)
    lines = []
    for e in edges:
        a, b = pos[e["source_id"]], pos[e["target_id"]]
        tip = html.escape(f'{e["label"]} ({e["doc"]}, page {e["page"]})')
        lines.append(
            f'<line x1="{a[0]:.1f}" y1="{a[1]:.1f}" x2="{b[0]:.1f}" y2="{b[1]:.1f}" '
            f'stroke="#B4B2A9" stroke-width="1"><title>{tip}</title></line>'
        )
    dots = []
    for n in nodes:
        x, y = pos[n["id"]]
        kind = n["kind"] or "unspecified"
        radius = 5 + min(n["degree"], 12) * 0.6
        name = html.escape(n["name"])
        tip = html.escape(f'{n["name"]} ({kind}, {n["degree"]} links)')
        dots.append(
            f'<g><circle cx="{x:.1f}" cy="{y:.1f}" r="{radius:.1f}" fill="{color[kind]}">'
            f'<title>{tip}</title></circle>'
            f'<text x="{x + 8:.1f}" y="{y + 4:.1f}" font-size="11" fill="#2C2C2C">{name}</text></g>'
        )
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>PDF knowledge graph</title>
<style>
body {{ font-family: Arial, sans-serif; margin: 16px; color: #2C2C2C; }}
svg {{ border: 1px solid #ddd; width: 100%; height: auto; }}
.legend span {{ margin-right: 14px; font-size: 13px; }}
</style></head>
<body>
<h2 style="font-size:18px">PDF knowledge graph</h2>
<p>{len(nodes)} entities (most connected shown), {len(edges)} relations. Hover over a dot or line for details.</p>
<div class="legend">{legend}</div>
<svg viewBox="0 0 {W} {H}">{''.join(lines)}{''.join(dots)}</svg>
</body></html>
"""


def main():
    if not DB.exists():
        sys.exit(f"No database at {DB}. Load some PDFs first.")
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    nodes, edges = load(con)
    if not nodes:
        sys.exit("The graph is empty. Extract at least one document first.")
    pos = layout([n["id"] for n in nodes], edges)
    OUT.write_text(render(nodes, edges, pos), encoding="utf-8")
    print(f"Wrote {OUT} with {len(nodes)} entities and {len(edges)} relations.")
    webbrowser.open(OUT.as_uri())


if __name__ == "__main__":
    main()