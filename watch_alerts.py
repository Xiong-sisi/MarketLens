"""Persistent event rules for the local stock dashboard."""
import math
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from documents import DEFAULT_DB, SOURCE_GROUPS
from source_status import CST

ALERT_DB = DEFAULT_DB.with_name("watch-alerts.sqlite3")
TYPES = {
    "seal": "当日首次监测到封板",
    "break": "炸板",
    "rise": "涨幅越线",
    "fall": "跌幅越线",
    "announcement": "新增公告",
}
THRESHOLDS = ("rise", "fall")


class WatchAlerts:
    def __init__(self, path=ALERT_DB, documents=DEFAULT_DB):
        self.path = Path(path)
        self.documents = Path(documents)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS rules (
                    code TEXT NOT NULL, kind TEXT NOT NULL, threshold REAL,
                    created_at TEXT NOT NULL, document_cursor INTEGER NOT NULL,
                    last_quote TEXT, last_match INTEGER,
                    PRIMARY KEY (code, kind)
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT NOT NULL, kind TEXT NOT NULL, event_key TEXT NOT NULL,
                    time TEXT NOT NULL, detail TEXT NOT NULL, url TEXT,
                    UNIQUE (code, kind, event_key)
                );
            """)

    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def snapshot(self, seen):
        with closing(self.connect()) as db:
            rules = db.execute("SELECT code, kind, threshold FROM rules ORDER BY code, kind")
            events = db.execute("SELECT * FROM events ORDER BY id DESC LIMIT 100")
            return {
                "rules": [dict(row) for row in rules],
                "events": [dict(row) for row in events],
                "unread": db.execute("SELECT count(*) FROM events WHERE id > ?", (seen,)).fetchone()[0],
            }

    def quote_codes(self):
        with closing(self.connect()) as db:
            return [row[0] for row in db.execute(
                "SELECT DISTINCT code FROM rules WHERE kind != 'announcement'")]

    def change_rule(self, data):
        code, kind = data.get("code"), data.get("kind")
        if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
            raise ValueError("请选择有效的股票代码")
        if not isinstance(kind, str) or kind not in TYPES:
            raise ValueError("请选择提醒类型")
        with closing(self.connect()) as db, db:
            if data.get("remove") is True:
                db.execute("DELETE FROM rules WHERE code=? AND kind=?", (code, kind))
                return
            threshold = data.get("threshold") if kind in THRESHOLDS else None
            if kind in THRESHOLDS and (type(threshold) not in (int, float) or not 0 < threshold <= 100):
                raise ValueError("阈值须大于 0 且不超过 100")
            cursor = 0
            if kind == "announcement" and self.documents.is_file():
                with closing(self.open_documents()) as docs:
                    cursor = docs.execute("SELECT coalesce(max(id), 0) FROM documents").fetchone()[0]
            db.execute("""
                INSERT INTO rules (code, kind, threshold, created_at, document_cursor)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (code, kind) DO UPDATE SET threshold=excluded.threshold,
                    created_at=excluded.created_at, last_quote=NULL, last_match=NULL
                WHERE rules.threshold IS NOT excluded.threshold
            """, (code, kind, threshold, datetime.now(CST).isoformat(), cursor))

    def open_documents(self):
        return sqlite3.connect(self.documents.resolve().as_uri() + "?mode=ro", uri=True)

    @staticmethod
    def record(db, code, kind, event_key, stamp, detail, url=None):
        db.execute("""
            INSERT INTO events (code, kind, event_key, time, detail, url)
            VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (code, kind, event_key) DO NOTHING
        """, (code, kind, event_key, stamp, detail, url))

    def observe_quotes(self, quotes, now):
        by_code = {quote["code"]: quote for quote in quotes}
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for rule in db.execute("SELECT * FROM rules WHERE kind != 'announcement'").fetchall():
                quote = by_code.get(rule["code"])
                if quote:
                    self.observe_rule(db, rule, quote, now)

    def observe_rule(self, db, rule, quote, now):
        stamp = quote["quote_time"]
        previous = rule["last_quote"]
        age = (now - datetime.fromisoformat(stamp)).total_seconds()
        if (stamp[:10] != now.date().isoformat() or not -5 <= age <= 30
                or stamp[:19] < rule["created_at"][:19] or (previous and stamp <= previous)):
            return
        if not ("09:30:00" <= stamp[11:19] <= "11:30:00"
                or "13:00:00" <= stamp[11:19] <= "15:00:00"):
            return
        if not all(math.isfinite(value) and value > 0 for value in (quote["price"], quote["last_close"])):
            return
        kind = rule["kind"]
        change = round((quote["price"] / quote["last_close"] - 1) * 100, 2)
        if kind in THRESHOLDS:
            threshold = rule["threshold"]
            match = change >= threshold if kind == "rise" else change <= -threshold
            detail = f"{quote['name']} {change:+.2f}%，阈值 {threshold:g}% · 腾讯行情"
        else:
            limit = quote["limit_up"]
            if not limit or not math.isfinite(limit) or limit <= 0:
                return
            match = quote["price"] >= limit and quote["bid1"] >= limit and quote["bid1_lots"] > 0
            if not match and quote["price"] >= limit and not (
                quote["ask1"] > 0 and quote["ask1_lots"] > 0
            ):
                return
            detail = f"{quote['name']} 成交价 {quote['price']:.2f}，涨停价 {limit:.2f} · 腾讯行情"
        last_match = rule["last_match"] if previous and previous[:10] == stamp[:10] else None
        if kind == "break":
            triggered = last_match == 1 and not match
        else:
            triggered = match and (kind == "seal" or last_match == 0)
        if triggered:
            key = stamp[:10] if kind == "seal" else stamp
            self.record(db, rule["code"], kind, key, stamp, detail)
        db.execute("UPDATE rules SET last_quote=?, last_match=? WHERE code=? AND kind=?",
                   (stamp, match, rule["code"], kind))

    def observe_announcements(self, now):
        if not self.documents.is_file():
            return
        sources = SOURCE_GROUPS["announcement"]
        placeholders = ",".join("?" for _ in sources)
        with closing(self.connect()) as db, closing(self.open_documents()) as docs, db:
            db.execute("BEGIN IMMEDIATE")
            for rule in db.execute("SELECT * FROM rules WHERE kind='announcement'").fetchall():
                rows = docs.execute(f"""
                    SELECT id, title, published, url, pdf_url, source FROM documents
                    WHERE stock_code=? AND id>? AND source IN ({placeholders})
                    ORDER BY id LIMIT 200
                """, (rule["code"], rule["document_cursor"], *sources)).fetchall()
                for doc_id, title, published, url, pdf_url, source in rows:
                    if published[:10] >= rule["created_at"][:10]:
                        self.record(db, rule["code"], "announcement", title + "|" + published[:10],
                                    now.isoformat(), f"{title} · 发布 {published} · {source}", pdf_url or url)
                if rows:
                    db.execute("UPDATE rules SET document_cursor=? WHERE code=? AND kind='announcement'",
                               (rows[-1][0], rule["code"]))
