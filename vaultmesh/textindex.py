"""FTS for caller-supplied text on the caller's encrypted connection."""

import re


class TextIndex:
    def __init__(self, db):
        self.db = db
        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS vm_text USING fts5(node UNINDEXED, body)")

    def add(self, node: str, text: str):
        with self.db:
            self.remove(node)
            self.db.execute("INSERT INTO vm_text(node,body) VALUES(?,?)", (node, text))

    replace = add

    def remove(self, node: str):
        self.db.execute("DELETE FROM vm_text WHERE node=?", (node,))

    def search(self, query: str, limit=30):
        words = re.findall(r"[^\W_]+", query[:2048].encode("utf8", "ignore").decode())
        if not words:
            return []
        expression = " AND ".join(f'"{word}"' for word in words[:32])
        rows = self.db.execute("""
            SELECT node, snippet(vm_text,1,'','',' … ',18)
            FROM vm_text WHERE vm_text MATCH ? ORDER BY rank LIMIT ?
        """, (expression, max(0, min(100, int(limit)))))
        return [dict(id=node, excerpt=excerpt[:300]) for node, excerpt in rows]
