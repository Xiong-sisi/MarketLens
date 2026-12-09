"""Jieba tokenization and a synchronized SQLite FTS5 index."""
import logging
import re
import sys
import unicodedata
from functools import lru_cache
from pathlib import Path

INDEX_VERSION = "jieba-0.42.1-finance-v1"
TERMINOLOGY = ("国产算力", "绿电直连", "算力中心", "融资保证金", "大额存单",
               "昇腾", "华为昇腾", "英伟达", "国常会", "股权激励", "制造业PMI",
               "向特定对象发行股票", "临时股东会")
TOKEN = re.compile(r"[^\W_]+", re.UNICODE)


@lru_cache(maxsize=1)
def segmenter():
    bundled = Path(__file__).with_name(".deps")
    if bundled.is_dir():
        sys.path.insert(0, str(bundled))
    try:
        import jieba
    except ModuleNotFoundError as exc:
        raise RuntimeError("BM25 requires jieba; install requirements.txt") from exc
    jieba.setLogLevel(logging.ERROR)
    tokenizer = jieba.Tokenizer()
    for term in TERMINOLOGY:
        tokenizer.add_word(term)
    return tokenizer


def tokenize(text):
    normalized = unicodedata.normalize("NFKC", text)
    return [part.lower() for word in segmenter().cut(normalized, HMM=False)
            for part in TOKEN.findall(word)]


def ensure_index(db):
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5(title_terms, body_terms)")
    db.execute("CREATE TABLE IF NOT EXISTS fts_dirty (id INTEGER PRIMARY KEY)")
    db.execute("CREATE TABLE IF NOT EXISTS fts_state (version TEXT NOT NULL)")
    for event, target in (("insert", "new"), ("update", "new"), ("delete", "old")):
        watched = "UPDATE OF title, body" if event == "update" else event.upper()
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS documents_fts_{event}
            AFTER {watched} ON documents BEGIN
                INSERT OR IGNORE INTO fts_dirty(id) VALUES ({target}.id);
            END""")
    with db:
        if db.execute("SELECT version FROM fts_state").fetchone() is None:
            db.execute("INSERT INTO fts_state VALUES ('')")


def sync_index(db, rebuild=False):
    ensure_index(db)
    version = db.execute("SELECT version FROM fts_state").fetchone()[0]
    if not rebuild and version == INDEX_VERSION and not db.execute("SELECT 1 FROM fts_dirty LIMIT 1").fetchone():
        return 0
    with db:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("SELECT version FROM fts_state").fetchone()[0]
        if rebuild or version != INDEX_VERSION:
            db.execute("INSERT OR IGNORE INTO fts_dirty SELECT id FROM documents")
            db.execute("DELETE FROM documents_fts")
        rows = db.execute("""SELECT q.id,d.title,d.body FROM fts_dirty q
                           LEFT JOIN documents d ON q.id=d.id ORDER BY q.id""").fetchall()
        for doc_id, title, body in rows:
            db.execute("DELETE FROM documents_fts WHERE rowid=?", (doc_id,))
            if title is not None:
                title_terms = " ".join(tokenize(title))
                body_terms = "" if body == title else " ".join(tokenize(body))
                db.execute("INSERT INTO documents_fts(rowid,title_terms,body_terms) VALUES (?,?,?)",
                           (doc_id, title_terms, body_terms))
        db.execute("DELETE FROM fts_dirty")
        db.execute("UPDATE fts_state SET version=?", (INDEX_VERSION,))
    return len(rows)


def match_expression(terms, match):
    groups = []
    for term in terms:
        tokens = tokenize(term)
        if tokens:
            groups.append('"' + " ".join(tokens) + '"')
        elif match == "all":
            return ""
    return (" AND " if match == "all" else " OR ").join(groups)
