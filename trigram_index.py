"""External-content character index for literal keyword candidate selection."""
import sqlite3

SUPPORTED_ENGINES = ("trigram", "keyword", "bm25")
DEFAULT_ENGINE = "trigram"


def has_trigram(db):
    return db.execute("""SELECT 1 FROM sqlite_master
                        WHERE type='table' AND name='documents_trigram'""").fetchone() is not None


def ensure_trigram(db, rebuild=False):
    """Build the external-content index and install atomic document change triggers."""
    if has_trigram(db) and not rebuild:
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not has_trigram(db):
            db.execute("""CREATE VIRTUAL TABLE documents_trigram USING fts5(
                        title, body, content='documents', content_rowid='id', tokenize='trigram')""")
            db.execute("""CREATE TRIGGER documents_trigram_insert AFTER INSERT ON documents
                BEGIN
                    INSERT INTO documents_trigram(rowid,title,body) VALUES(new.id,new.title,new.body);
                END""")
            db.execute("""CREATE TRIGGER documents_trigram_delete AFTER DELETE ON documents
                BEGIN
                    INSERT INTO documents_trigram(documents_trigram,rowid,title,body)
                        VALUES('delete',old.id,old.title,old.body);
                END""")
            db.execute("""CREATE TRIGGER documents_trigram_update AFTER UPDATE OF id,title,body ON documents
                WHEN old.id<>new.id OR old.title<>new.title OR old.body<>new.body
                BEGIN
                    INSERT INTO documents_trigram(documents_trigram,rowid,title,body)
                        VALUES('delete',old.id,old.title,old.body);
                    INSERT INTO documents_trigram(rowid,title,body) VALUES(new.id,new.title,new.body);
                END""")
        elif not rebuild:
            return
        db.execute("INSERT INTO documents_trigram(documents_trigram) VALUES('rebuild')")


def install_if_supported(db):
    try:
        ensure_trigram(db)
    except sqlite3.OperationalError as exc:
        if "no such tokenizer: trigram" not in str(exc) and "no such module: fts5" not in str(exc):
            raise


def trigram_expression(terms, match):
    eligible = [term for term in terms if len(term) >= 3 and term.isprintable()]
    if match == "any" and len(eligible) != len(terms):
        # Indexable terms alone cannot cover rows matching only a short term.
        return None
    joiner = " AND " if match == "all" else " OR "
    return joiner.join('"' + term.replace('"', '""') + '"' for term in eligible) or None
