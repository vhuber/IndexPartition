"""Accès SQLite : documents, texte des pages, index plein texte, dossiers de messe."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any, Iterator

from .textnorm import fold, fts_query

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id          INTEGER PRIMARY KEY,
    path        TEXT NOT NULL UNIQUE,          -- relatif au dossier bibliothèque, séparateur /
    kind        TEXT NOT NULL,                 -- pdf | image
    size        INTEGER NOT NULL DEFAULT 0,
    mtime       REAL NOT NULL DEFAULT 0,
    sha256      TEXT,
    pages       INTEGER NOT NULL DEFAULT 0,
    status      TEXT NOT NULL DEFAULT 'pending', -- pending | ok | error | missing
    error       TEXT,
    ocr_pages   INTEGER NOT NULL DEFAULT 0,
    added_at    TEXT NOT NULL,
    indexed_at  TEXT,
    -- Métadonnées éditables (jamais écrasées par l'indexeur).
    title       TEXT NOT NULL DEFAULT '',
    incipit     TEXT NOT NULL DEFAULT '',
    composer    TEXT NOT NULL DEFAULT '',
    piece_type  TEXT NOT NULL DEFAULT '',
    season      TEXT NOT NULL DEFAULT '',
    language    TEXT NOT NULL DEFAULT '',
    source      TEXT NOT NULL DEFAULT '',
    ref         TEXT NOT NULL DEFAULT '',
    notes       TEXT NOT NULL DEFAULT '',
    meta_updated_at TEXT
);
CREATE INDEX IF NOT EXISTS documents_sha ON documents(sha256);
CREATE INDEX IF NOT EXISTS documents_type ON documents(piece_type);
CREATE INDEX IF NOT EXISTS documents_season ON documents(season);

CREATE TABLE IF NOT EXISTS pages (
    doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page   INTEGER NOT NULL,                   -- à partir de 1
    text   TEXT NOT NULL DEFAULT '',
    ocr    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (doc_id, page)
);

CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
    meta, content, tokenize = 'unicode61 remove_diacritics 2'
);
CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(
    text, doc_id UNINDEXED, page UNINDEXED, tokenize = 'unicode61 remove_diacritics 2'
);

CREATE TABLE IF NOT EXISTS setlists (
    id         INTEGER PRIMARY KEY,
    title      TEXT NOT NULL,
    date       TEXT NOT NULL DEFAULT '',
    notes      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS setlist_items (
    id         INTEGER PRIMARY KEY,
    setlist_id INTEGER NOT NULL REFERENCES setlists(id) ON DELETE CASCADE,
    position   INTEGER NOT NULL,
    doc_id     INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_from  INTEGER,
    page_to    INTEGER,
    label      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS setlist_items_list ON setlist_items(setlist_id, position);
"""

META_FIELDS = ("title", "incipit", "composer", "piece_type", "season", "language", "source", "ref", "notes")
DOC_COLUMNS = (
    "id, path, kind, size, mtime, pages, status, error, ocr_pages, added_at, indexed_at, "
    + ", ".join(META_FIELDS)
)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def default_title(path: str) -> str:
    return PurePosixPath(path).stem.replace("_", " ").strip()


def _doc(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    doc = dict(row)
    doc["display_title"] = doc["title"] or default_title(doc["path"])
    doc["filename"] = PurePosixPath(doc["path"]).name
    doc["folder"] = str(PurePosixPath(doc["path"]).parent) if "/" in doc["path"] else ""
    return doc


class Database:
    def __init__(self, path):
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(SCHEMA)
        self._conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def query(self, sql: str, params: Any = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    # ------------------------------------------------------------------ documents

    def all_files(self) -> dict[str, sqlite3.Row]:
        rows = self.query("SELECT id, path, size, mtime, sha256, status FROM documents")
        return {r["path"]: r for r in rows}

    def get(self, doc_id: int) -> dict | None:
        rows = self.query(f"SELECT {DOC_COLUMNS} FROM documents WHERE id = ?", (doc_id,))
        return _doc(rows[0] if rows else None)

    def find_missing_by_hash(self, sha: str) -> sqlite3.Row | None:
        rows = self.query("SELECT id, path FROM documents WHERE sha256 = ? AND status = 'missing' LIMIT 1", (sha,))
        return rows[0] if rows else None

    def add_document(self, path: str, kind: str, size: int, mtime: float) -> int:
        with self.tx() as c:
            cur = c.execute(
                "INSERT INTO documents (path, kind, size, mtime, status, added_at) VALUES (?, ?, ?, ?, 'pending', ?)",
                (path, kind, size, mtime, now()),
            )
            doc_id = cur.lastrowid
            c.execute("INSERT INTO docs_fts (rowid, meta, content) VALUES (?, ?, '')", (doc_id, fold(default_title(path))))
            return doc_id

    def move_document(self, doc_id: int, path: str, size: int, mtime: float) -> None:
        with self.tx() as c:
            c.execute(
                "UPDATE documents SET path = ?, size = ?, mtime = ?, status = 'ok' WHERE id = ?",
                (path, size, mtime, doc_id),
            )
            self._refresh_meta_fts(c, doc_id)

    def mark_pending(self, doc_id: int, size: int, mtime: float) -> None:
        with self.tx() as c:
            c.execute("UPDATE documents SET size = ?, mtime = ?, status = 'pending' WHERE id = ?", (size, mtime, doc_id))

    def mark_missing(self, ids: list[int]) -> None:
        if not ids:
            return
        with self.tx() as c:
            c.executemany("UPDATE documents SET status = 'missing' WHERE id = ?", [(i,) for i in ids])

    def pending(self, limit: int = 50) -> list[sqlite3.Row]:
        return self.query("SELECT id, path, kind FROM documents WHERE status = 'pending' ORDER BY id LIMIT ?", (limit,))

    def set_error(self, doc_id: int, message: str) -> None:
        with self.tx() as c:
            c.execute(
                "UPDATE documents SET status = 'error', error = ?, indexed_at = ? WHERE id = ?",
                (message[:500], now(), doc_id),
            )

    def store_extraction(self, doc_id: int, sha: str, page_texts: list[tuple[str, bool]]) -> None:
        """Enregistre le texte des pages (texte, issu de l'OCR) et met à jour l'index."""
        with self.tx() as c:
            c.execute("DELETE FROM pages WHERE doc_id = ?", (doc_id,))
            c.execute("DELETE FROM pages_fts WHERE doc_id = ?", (doc_id,))
            folded_all = []
            for number, (text, ocr) in enumerate(page_texts, start=1):
                c.execute("INSERT INTO pages (doc_id, page, text, ocr) VALUES (?, ?, ?, ?)", (doc_id, number, text, int(ocr)))
                folded = fold(text)
                folded_all.append(folded)
                if folded:
                    c.execute("INSERT INTO pages_fts (text, doc_id, page) VALUES (?, ?, ?)", (folded, doc_id, number))
            c.execute(
                "UPDATE documents SET sha256 = ?, pages = ?, ocr_pages = ?, status = 'ok', error = NULL, indexed_at = ? "
                "WHERE id = ?",
                (sha, len(page_texts), sum(1 for _, o in page_texts if o), now(), doc_id),
            )
            c.execute("UPDATE docs_fts SET content = ? WHERE rowid = ?", ("\n".join(folded_all), doc_id))
            self._refresh_meta_fts(c, doc_id)

    def _refresh_meta_fts(self, c: sqlite3.Connection, doc_id: int) -> None:
        row = c.execute(f"SELECT path, {', '.join(META_FIELDS)} FROM documents WHERE id = ?", (doc_id,)).fetchone()
        if row is None:
            return
        meta = " ".join([default_title(row["path"]), row["path"]] + [row[f] for f in META_FIELDS])
        c.execute("UPDATE docs_fts SET meta = ? WHERE rowid = ?", (fold(meta), doc_id))

    def update_meta(self, doc_id: int, values: dict[str, str]) -> dict | None:
        fields = {k: v for k, v in values.items() if k in META_FIELDS}
        if fields:
            with self.tx() as c:
                sets = ", ".join(f"{k} = ?" for k in fields)
                cur = c.execute(
                    f"UPDATE documents SET {sets}, meta_updated_at = ? WHERE id = ?",
                    (*fields.values(), now(), doc_id),
                )
                if cur.rowcount == 0:
                    return None
                self._refresh_meta_fts(c, doc_id)
        return self.get(doc_id)

    def page_text(self, doc_id: int, page: int) -> dict | None:
        rows = self.query("SELECT page, text, ocr FROM pages WHERE doc_id = ? AND page = ?", (doc_id, page))
        return dict(rows[0]) if rows else None

    def purge_missing(self) -> int:
        """Supprime les documents absents qui ne sont utilisés dans aucun dossier."""
        with self.tx() as c:
            ids = [r[0] for r in c.execute(
                "SELECT id FROM documents WHERE status = 'missing' "
                "AND id NOT IN (SELECT doc_id FROM setlist_items)"
            )]
            for doc_id in ids:
                c.execute("DELETE FROM pages_fts WHERE doc_id = ?", (doc_id,))
                c.execute("DELETE FROM docs_fts WHERE rowid = ?", (doc_id,))
                c.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
            return len(ids)

    # ------------------------------------------------------------------ recherche

    def search(
        self,
        q: str = "",
        filters: dict[str, str] | None = None,
        untagged: bool = False,
        include_missing: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        where: list[str] = []
        params: list[Any] = []
        for column, value in (filters or {}).items():
            if column in ("piece_type", "season", "language", "source", "composer") and value:
                where.append(f"d.{column} = ?")
                params.append(value)
        if untagged:
            where.append("d.piece_type = ''")
        if not include_missing:
            where.append("d.status != 'missing'")
        match = fts_query(q)
        cols = ", ".join(f"d.{c.strip()}" for c in DOC_COLUMNS.split(","))
        if match:
            sql_from = "FROM docs_fts f JOIN documents d ON d.id = f.rowid"
            where.insert(0, "docs_fts MATCH ?")
            params.insert(0, match)
            order = "bm25(docs_fts, 8.0, 1.0)"
        else:
            sql_from = "FROM documents d"
            order = "lower(CASE WHEN d.title != '' THEN d.title ELSE d.path END)"
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        total = self.query(f"SELECT count(*) {sql_from}{clause}", params)[0][0]
        rows = self.query(
            f"SELECT {cols} {sql_from}{clause} ORDER BY {order} LIMIT ? OFFSET ?", (*params, limit, offset)
        )
        items = [_doc(r) for r in rows]
        if match:
            for item in items:
                hits = self.query(
                    "SELECT page FROM pages_fts WHERE pages_fts MATCH ? AND doc_id = ? ORDER BY page LIMIT 20",
                    (match, item["id"]),
                )
                item["hit_pages"] = [h["page"] for h in hits]
        return {"total": total, "items": items}

    def facets(self) -> dict[str, list[str]]:
        out = {}
        for column in ("piece_type", "season", "language", "source", "composer"):
            out[column] = [
                r[0] for r in self.query(
                    f"SELECT DISTINCT {column} FROM documents WHERE {column} != '' ORDER BY {column} COLLATE NOCASE"
                )
            ]
        return out

    def stats(self) -> dict[str, int]:
        rows = self.query("SELECT status, count(*) FROM documents GROUP BY status")
        out = {"ok": 0, "pending": 0, "error": 0, "missing": 0}
        out.update({r[0]: r[1] for r in rows})
        return out

    # ------------------------------------------------------------------ dossiers de messe

    def list_setlists(self) -> list[dict]:
        rows = self.query(
            "SELECT s.*, (SELECT count(*) FROM setlist_items i WHERE i.setlist_id = s.id) AS count "
            "FROM setlists s ORDER BY s.date DESC, s.id DESC"
        )
        return [dict(r) for r in rows]

    def get_setlist(self, setlist_id: int) -> dict | None:
        rows = self.query("SELECT * FROM setlists WHERE id = ?", (setlist_id,))
        if not rows:
            return None
        out = dict(rows[0])
        items = self.query(
            "SELECT i.id, i.position, i.doc_id, i.page_from, i.page_to, i.label, "
            "d.path, d.title, d.piece_type, d.pages, d.status, d.kind "
            "FROM setlist_items i JOIN documents d ON d.id = i.doc_id WHERE i.setlist_id = ? ORDER BY i.position",
            (setlist_id,),
        )
        out["items"] = []
        for r in items:
            item = dict(r)
            item["display_title"] = item["title"] or default_title(item["path"])
            out["items"].append(item)
        return out

    def create_setlist(self, title: str, date: str, notes: str) -> int:
        with self.tx() as c:
            ts = now()
            cur = c.execute(
                "INSERT INTO setlists (title, date, notes, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (title, date, notes, ts, ts),
            )
            return cur.lastrowid

    def update_setlist(self, setlist_id: int, title: str, date: str, notes: str, items: list[dict]) -> bool:
        """Remplace l'en-tête et la liste ordonnée des pièces."""
        with self.tx() as c:
            cur = c.execute(
                "UPDATE setlists SET title = ?, date = ?, notes = ?, updated_at = ? WHERE id = ?",
                (title, date, notes, now(), setlist_id),
            )
            if cur.rowcount == 0:
                return False
            c.execute("DELETE FROM setlist_items WHERE setlist_id = ?", (setlist_id,))
            for position, item in enumerate(items, start=1):
                c.execute(
                    "INSERT INTO setlist_items (setlist_id, position, doc_id, page_from, page_to, label) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (setlist_id, position, item["doc_id"], item.get("page_from"), item.get("page_to"), item.get("label", "")),
                )
            return True

    def add_setlist_item(self, setlist_id: int, doc_id: int, page_from: int | None, page_to: int | None, label: str) -> bool:
        with self.tx() as c:
            if c.execute("SELECT 1 FROM setlists WHERE id = ?", (setlist_id,)).fetchone() is None:
                return False
            position = c.execute(
                "SELECT coalesce(max(position), 0) + 1 FROM setlist_items WHERE setlist_id = ?", (setlist_id,)
            ).fetchone()[0]
            c.execute(
                "INSERT INTO setlist_items (setlist_id, position, doc_id, page_from, page_to, label) VALUES (?, ?, ?, ?, ?, ?)",
                (setlist_id, position, doc_id, page_from, page_to, label),
            )
            c.execute("UPDATE setlists SET updated_at = ? WHERE id = ?", (now(), setlist_id))
            return True

    def delete_setlist(self, setlist_id: int) -> bool:
        with self.tx() as c:
            return c.execute("DELETE FROM setlists WHERE id = ?", (setlist_id,)).rowcount > 0

    def existing_doc_ids(self, ids: list[int]) -> set[int]:
        if not ids:
            return set()
        marks = ",".join("?" * len(ids))
        return {r[0] for r in self.query(f"SELECT id FROM documents WHERE id IN ({marks})", ids)}
