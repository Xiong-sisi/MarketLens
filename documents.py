"""Collect CNINFO announcements and expose SQLite search to an agent."""
import argparse
import html
import json
import re
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from document_scoring import RULE_VERSION, ensure_scores, rescore_documents, score_document

from fulltext import INDEX_VERSION, match_expression, sync_index
from trigram_index import (DEFAULT_ENGINE, SUPPORTED_ENGINES, ensure_trigram, has_trigram,
                           install_if_supported, trigram_expression)
from source_status import CST, ensure_collection_runs, get_source_status, record_run

BASE = "https://www.cninfo.com.cn"
DEFAULT_DB = Path(__file__).parent / "document-data" / "documents.sqlite3"


def request(url, form=None, limit=64 * 1024 * 1024):
    req = Request(url, data=urlencode(form).encode() if form else None,
                  headers={"User-Agent": "Mozilla/5.0", "Referer": BASE + "/"})
    with urlopen(req, timeout=25) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Response exceeds size limit")
    return data


def announcements(code, start, end):
    stocks = json.loads(request(BASE + "/new/data/szse_stock.json"))["stockList"]
    stock = next((s for s in stocks if s["code"] == code), None)
    if stock is None:
        raise ValueError(f"Unknown CNINFO stock code: {code}")
    page = 1
    while True:
        data = json.loads(request(BASE + "/new/hisAnnouncement/query", {
            "pageNum": page, "pageSize": 30, "tabName": "fulltext",
            "column": "szse", "plate": "sz", "stock": f"{code},{stock['orgId']}",
            "seDate": f"{start}~{end}", "searchkey": "", "category": "",
        }))
        if "hasMore" not in data or "announcements" not in data:
            raise ValueError("Unexpected CNINFO response")
        yield from data["announcements"] or []
        if not data["hasMore"]:
            return
        page += 1


def open_db(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("""CREATE TABLE IF NOT EXISTS documents (
        id INTEGER PRIMARY KEY, source TEXT NOT NULL, source_id TEXT NOT NULL,
        stock_code TEXT, title TEXT NOT NULL, published TEXT NOT NULL,
        url TEXT NOT NULL, pdf_url TEXT, pdf_path TEXT, body TEXT NOT NULL,
        UNIQUE(source, source_id)
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS documents_stock_date ON documents(stock_code, published DESC)")
    db.execute("CREATE INDEX IF NOT EXISTS documents_source_date ON documents(source, published DESC)")
    db.execute("CREATE INDEX IF NOT EXISTS documents_date ON documents(published DESC)")
    ensure_scores(db)
    ensure_collection_runs(db)
    install_if_supported(db)
    return db


def summarize_text(body, limit=2400):
    """Keep source sentences with dates, figures and decisions within a fixed budget."""
    text = re.sub(r"\s+", " ", body).strip()
    if len(text) <= limit:
        return text
    sentences = re.split(r"(?<=[。！？；])", text)
    keywords = re.compile(r"重要内容|国务院|政策|决定|批准|审议|风险|生效|实施|同比|万元|亿元|%")
    ranked = sorted(range(len(sentences)),
                    key=lambda i: (len(keywords.findall(sentences[i])), -i), reverse=True)
    chosen = {}
    remaining = limit
    for i in ranked:
        sentence = sentences[i].strip()
        if sentence and remaining > 0:
            chosen[i] = sentence[:remaining]
            remaining -= len(chosen[i]) + 1
    return "\n".join(chosen[i] for i in sorted(chosen))


def ingest_document(db, document):
    document = dict(document, body=summarize_text(document["body"]), pdf_path=None)
    with db:
        db.execute("""INSERT INTO documents
            (source, source_id, stock_code, title, published, url, pdf_url, pdf_path, body)
            VALUES (:source, :source_id, :stock_code, :title, :published, :url,
                    :pdf_url, :pdf_path, :body)
            ON CONFLICT(source, source_id) DO UPDATE SET stock_code=excluded.stock_code,
                title=excluded.title, published=excluded.published, url=excluded.url,
                pdf_url=excluded.pdf_url, pdf_path=excluded.pdf_path, body=excluded.body
        """, document)
        row = db.execute("SELECT id, source, title, body FROM documents WHERE source=? AND source_id=?",
                         (document["source"], document["source_id"])).fetchone()
        score_document(db, row)


def collect_cninfo(db, code, start, end, mode="manual"):
    return record_run(db, "cninfo", code, start.isoformat(), end.isoformat(),
                      lambda: _collect_cninfo(db, code, start, end), mode)


def _collect_cninfo(db, code, start, end):
    import pymupdf

    result = {"matched": 0, "imported": 0, "existing": 0, "errors": []}
    for item in announcements(code, start, end):
        result["matched"] += 1
        source_id = str(item["announcementId"])
        if db.execute("SELECT id FROM documents WHERE source='cninfo' AND source_id=?",
                      (source_id,)).fetchone():
            result["existing"] += 1
            continue
        try:
            if not source_id.isdecimal():
                raise ValueError("Invalid announcement ID")
            path = item["adjunctUrl"]
            parsed = urlsplit(path)
            if parsed.scheme or parsed.netloc or not parsed.path.lower().endswith(".pdf"):
                raise ValueError("Unexpected PDF path")
            pdf_url = "https://static.cninfo.com.cn/" + path.lstrip("/")
            payload = request(pdf_url, limit=16 * 1024 * 1024)
            if not payload.startswith(b"%PDF-"):
                raise ValueError("Response is not a PDF")
            with pymupdf.open(stream=payload, filetype="pdf") as pdf:
                body = "\n".join(page.get_text(sort=True) for page in pdf).strip()
            if not body:
                raise ValueError(f"PDF has no text layer: {pdf_url}")
            published = datetime.fromtimestamp(item["announcementTime"] / 1000, CST).date().isoformat()
            params = urlencode({"stockCode": code, "announcementId": source_id,
                                "orgId": item["orgId"], "announcementTime": published})
            ingest_document(db, dict(source="cninfo", source_id=source_id, stock_code=code,
                title=html.unescape(re.sub(r"<[^>]+>", "", item["announcementTitle"])),
                published=published, url=BASE + "/new/disclosure/detail?" + params,
                pdf_url=pdf_url, pdf_path=None, body=body))
            result["imported"] += 1
        except Exception as exc:
            result["errors"].append({"source_id": source_id, "error": str(exc)})
            if getattr(exc, "code", None) in (403, 429):
                break
    return result


SOURCE_GROUPS = {
    "news": ("chinanews_archive", "flash", "cls_headlines"),
    "policy": ("policy", "gov_policy"),
    "announcement": ("cninfo", "sse", "szse", "bse", "sse_cninfo", "bse_cninfo"),
}
TITLE_ONLY_SOURCES = {"chinanews_archive", "cls_headlines"}


def evidence_type(document):
    source = document["source"]
    if source in TITLE_ONLY_SOURCES or document["body"] == document["title"]:
        return "title_only"
    return "publisher_excerpt" if source == "gov_policy" else "excerpt"


def search_terms(query):
    if not isinstance(query, str):
        raise ValueError("关键词必须是字符串")
    return tuple(dict.fromkeys(term for term in re.split(r"[\s、，；,;]+", query.lower()) if term))


def search_documents(db, query="", stock_code=None, since=None, limit=10, source=None,
                     until=None, sort="relevance", sources=None, kind=None, match="all", engine=DEFAULT_ENGINE):
    if engine not in SUPPORTED_ENGINES:
        raise ValueError("Invalid retrieval engine")
    if sort not in {"relevance", "recent", "importance"}:
        raise ValueError("Invalid search sort")
    if match not in {"all", "any"}:
        raise ValueError("Invalid keyword match")
    if kind is not None and kind not in SOURCE_GROUPS:
        raise ValueError("Invalid document kind")
    if sources is not None and (not isinstance(sources, list) or
                                not all(isinstance(value, str) for value in sources)):
        raise ValueError("sources must be a list of source names")
    if since and until and date.fromisoformat(since) > date.fromisoformat(until):
        raise ValueError("since must not follow until")
    terms = search_terms(query)
    if len(terms) > 12 or any(len(term) > 160 for term in terms):
        raise ValueError("Too many or too long search terms")
    fields, weights, term_params, clauses, filter_params, excerpt_terms = [], [], [], [], [], []
    for index, term in enumerate(terms):
        key = f"match_{index}"
        fields.append(f"""CASE WHEN instr(lower(d.title), ?) > 0 THEN 6
                         WHEN instr(lower(d.body), ?) > 0 THEN 3
                         ELSE 0 END AS {key}""")
        weights.append(key)
        term_params.extend((term, term))
        excerpt_terms.append(term)
    if stock_code:
        clauses.append("d.stock_code = ?")
        filter_params.append(stock_code)
    for values in ([source] if source else None, sources, SOURCE_GROUPS.get(kind)):
        if values:
            clauses.append("d.source IN (" + ",".join("?" for _ in values) + ")")
            filter_params.extend(values)
    if since:
        clauses.append("d.published >= ?")
        filter_params.append(date.fromisoformat(since).isoformat())
    if until:
        clauses.append("d.published < ?")
        filter_params.append((date.fromisoformat(until) + timedelta(days=1)).isoformat())
    connector = " AND " if match == "all" else " OR "
    if engine == "bm25" and terms:
        expression = match_expression(terms, match)
        if not expression:
            return []
        sync_index(db)
        bm25_filters = " AND " + " AND ".join(clauses) if clauses else ""
        literal_checks = connector.join(
            "(instr(lower(d.title), ?) > 0 OR instr(lower(d.body), ?) > 0)" for _ in terms)
        ordering = {
            "relevance": "relevance DESC, d.published DESC, d.id DESC",
            "importance": "importance_score DESC, relevance DESC, d.published DESC, d.id DESC",
            "recent": "d.published DESC, d.id DESC",
        }[sort]
        rows = db.execute(f"""SELECT d.id, d.source, d.stock_code, d.title, d.published, d.url, d.pdf_url,
            d.body, s.importance_score, -bm25(documents_fts, 4.0, 1.0) AS relevance
            FROM documents_fts JOIN documents d ON d.id=documents_fts.rowid
            LEFT JOIN document_scores s ON s.document_id=d.id AND s.rule_version=?
            WHERE documents_fts MATCH ? {bm25_filters} AND ({literal_checks})
            ORDER BY {ordering} LIMIT ?""",
            (RULE_VERSION, expression, *filter_params, *term_params, max(1, min(limit, 100))))
        return format_results(rows, excerpt_terms)

    if engine == "trigram":
        expression = trigram_expression(terms, match)
        if expression and has_trigram(db):
            clauses.append("d.id IN (SELECT rowid FROM documents_trigram WHERE documents_trigram MATCH ?)")
            filter_params.append(expression)
    filters = " WHERE " + " AND ".join(clauses) if clauses else ""
    relevance = " + ".join(weights) or "0"
    coverage = " + ".join(f"({key} > 0)" for key in weights) or "0"
    hits = "WHERE " + connector.join(f"{key} > 0" for key in weights) if weights else ""
    computed_fields = ", " + ", ".join(fields) if fields else ""
    attachment = "0 + 0"
    if terms and not any(term in query for term in ("摘要", "法律意见", "财务顾问", "核查意见")):
        attachment = """CASE WHEN instr(title, '法律意见书') > 0
                          OR instr(title, '财务顾问报告') > 0
                          OR instr(title, '核查意见') > 0 THEN 2
                          WHEN instr(title, '摘要公告') > 0 THEN 1 ELSE 0 END"""
    ordering = {
        "importance": "importance_score DESC, matched_terms DESC, relevance DESC, published DESC, id DESC",
        "relevance": f"matched_terms DESC, relevance DESC, ({attachment}), published DESC, id DESC",
        "recent": "published DESC, id DESC",
    }[sort]
    rows = db.execute(
        f"""WITH candidates AS (
            SELECT d.id, d.source, d.stock_code, d.title, d.published, d.url, d.pdf_url,
            d.body, s.importance_score {computed_fields}
            FROM documents d LEFT JOIN document_scores s ON s.document_id=d.id AND s.rule_version=?
            {filters}
        )
        SELECT id, source, stock_code, title, published, url, pdf_url, body, importance_score,
            ({relevance}) AS relevance, ({coverage}) AS matched_terms FROM candidates
            {hits} ORDER BY {ordering} LIMIT ?""",
        (*term_params, RULE_VERSION, *filter_params, max(1, min(limit, 100))),
    )
    return format_results(rows, excerpt_terms)


def format_results(rows, excerpt_terms):
    results = []
    for row in rows:
        item = dict(row)
        item["evidence_type"] = evidence_type(item)
        body = item.pop("body")
        lowered_body = body.lower()
        pos = next((lowered_body.index(term) for term in excerpt_terms if term in lowered_body), 0)
        item["excerpt"] = "" if item["evidence_type"] == "title_only" else " ".join(body[max(0, pos - 60):pos + 240].split())
        results.append(item)
    return results


def get_document(db, document_id):
    row = db.execute("""SELECT d.*, s.importance_score, s.rule_version,
        s.reasons_json, s.scored_at FROM documents d
        LEFT JOIN document_scores s ON s.document_id=d.id AND s.rule_version=?
        WHERE d.id=?""", (RULE_VERSION, document_id)).fetchone()
    if not row:
        return None
    document = dict(row)
    document["evidence_type"] = evidence_type(document)
    document["score_reasons"] = json.loads(document.pop("reasons_json") or "[]")
    return document


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("collect")
    collect.add_argument("code")
    collect.add_argument("--days", type=int, default=7)
    collect.add_argument("--end", type=date.fromisoformat)
    search = commands.add_parser("search_documents")
    search.add_argument("query", nargs="?", default="")
    search.add_argument("--stock-code")
    search.add_argument("--since")
    search.add_argument("--source")
    search.add_argument("--sources", nargs="+")
    search.add_argument("--kind", choices=SOURCE_GROUPS)
    search.add_argument("--match", choices=["all", "any"], default="all")
    search.add_argument("--until")
    search.add_argument("--sort", choices=["relevance", "recent", "importance"], default="relevance")
    search.add_argument("--engine", choices=SUPPORTED_ENGINES, default=DEFAULT_ENGINE)
    commands.add_parser("reindex")
    commands.add_parser("reindex_trigram")
    commands.add_parser("rescore")
    status = commands.add_parser("get_source_status")
    status.add_argument("--source")
    status.add_argument("--stock-code")
    search.add_argument("--limit", type=int, default=10)
    get = commands.add_parser("get_document")
    get.add_argument("id", type=int)
    args = parser.parse_args()
    db = open_db(args.db)
    try:
        if args.command == "collect":
            if not re.fullmatch(r"\d{6}", args.code) or args.days < 1:
                parser.error("collect requires a six-digit stock code and positive --days")
            end = args.end or datetime.now(CST).date()
            result = collect_cninfo(db, args.code,
                                    end - timedelta(days=args.days - 1), end)
        elif args.command == "search_documents":
            result = search_documents(db, args.query, args.stock_code, args.since, args.limit, args.source, args.until, args.sort, args.sources, args.kind, args.match, args.engine)
        elif args.command == "get_source_status":
            result = get_source_status(db, args.source, args.stock_code)
        elif args.command == "reindex":
            result = dict(indexed=sync_index(db, rebuild=True), version=INDEX_VERSION)
        elif args.command == "reindex_trigram":
            ensure_trigram(db, rebuild=True)
            result = dict(indexed=db.execute("SELECT count(*) FROM documents").fetchone()[0],
                          engine="trigram")
        elif args.command == "rescore":
            result = dict(scored=rescore_documents(db), rule_version=RULE_VERSION)
        else:
            result = get_document(db, args.id)
        print(json.dumps(result, ensure_ascii=False))
        return int(args.command == "collect" and bool(result["errors"]))
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
