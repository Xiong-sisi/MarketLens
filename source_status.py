"""Collection history and local coverage, shared by collectors and the Agent."""
import json
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))
DEFAULT_CODES = ("002685",)
INTERVAL_SECONDS = {
    "flash": 120,
    "cninfo": 300,
    "policy": 3600,
}
COVERAGE = {
    "chinanews_archive": "中新网财经日归档",
    "gov_policy": "国务院政策文件库年度分页",
    "cninfo": "按个股翻页",
    "policy": "政策归档翻页",
    "cls_headlines": "头条专题历史翻页",
    "flash": "RSS 当前列表",
    "sse": "首屏",
    "szse": "首屏",
    "bse": "首屏",
    "sse_cninfo": "首屏",
    "bse_cninfo": "首屏",
}


def ensure_collection_runs(db):
    db.execute("""CREATE TABLE IF NOT EXISTS collection_runs (
        id INTEGER PRIMARY KEY, source TEXT NOT NULL, scope TEXT NOT NULL,
        mode TEXT NOT NULL, requested_start TEXT NOT NULL, requested_end TEXT NOT NULL,
        started_at TEXT NOT NULL, finished_at TEXT NOT NULL,
        imported INTEGER NOT NULL, existing_count INTEGER NOT NULL, errors_json TEXT NOT NULL,
        outcome TEXT NOT NULL CHECK(outcome IN ('success','partial','failed'))
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS collection_runs_scope
        ON collection_runs(source, scope, id DESC)""")


def record_run(db, source, scope, start, end, operation, mode="manual"):
    started = datetime.now(CST).isoformat(timespec="seconds")
    try:
        result = operation()
    except Exception as exc:
        result = dict(imported=0, existing=0, errors=[dict(error=str(exc))])
    finished = datetime.now(CST).isoformat(timespec="seconds")
    imported, existing, errors = result["imported"], result["existing"], result["errors"]
    outcome = ("partial" if imported or existing else "failed") if errors else "success"
    with db:
        db.execute("""INSERT INTO collection_runs
            (source, scope, mode, requested_start, requested_end, started_at, finished_at,
             imported, existing_count, errors_json, outcome)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (source, scope, mode, start, end, started, finished, imported, existing,
             json.dumps(errors, ensure_ascii=False), outcome))
    return result


def incremental_start(db, source, scope, today, initial_days):
    if source not in {"cninfo", "policy", "cls_headlines"}:
        # These pages cannot reliably backfill dates they no longer show.
        return today - timedelta(days=1)
    row = db.execute("""SELECT max(requested_end) FROM collection_runs
                        WHERE source=? AND scope=? AND mode='incremental' AND outcome='success'""",
                     (source, scope)).fetchone()
    if row[0]:
        previous_end = datetime.fromisoformat(row[0]).date()
        return min(today, previous_end) - timedelta(days=1)
    return today - timedelta(days=initial_days - 1)


def get_source_status(db, source=None, stock_code=None):
    names = [source] if source else list(COVERAGE)
    if any(name not in COVERAGE for name in names):
        raise ValueError("Unknown data source")
    if stock_code and source not in (None, "cninfo"):
        raise ValueError("stock_code scope applies to the cninfo collector")
    if stock_code:
        names = ["cninfo"]
    now = datetime.now(CST)
    results = []
    for name in names:
        scopes = [""]
        if name == "cninfo":
            if stock_code:
                scopes = [stock_code]
            else:
                codes = db.execute("""SELECT stock_code FROM documents
                    WHERE source='cninfo' AND stock_code IS NOT NULL
                    UNION SELECT scope FROM collection_runs WHERE source='cninfo'""")
                scopes = sorted(set(DEFAULT_CODES) | {r[0] for r in codes if r[0]})
        elif name == "policy":
            categories = db.execute("SELECT DISTINCT scope FROM collection_runs WHERE source='policy' AND scope<>''")
            scopes.extend(row[0] for row in categories)
        for scope in scopes:
            args = (name,)
            where = "source=?"
            if name == "cninfo":
                where += " AND stock_code=?"
                args += (scope,)
            # The documents table does not store a MIIT category; omit category-level
            # totals instead of labeling the whole policy inventory as one category.
            inventory = None if name == "policy" and scope else dict(db.execute(
                f"""SELECT count(*) AS document_count, min(published) AS earliest_published,
                    max(published) AS latest_published FROM documents WHERE {where}""", args).fetchone())
            run = db.execute("""SELECT * FROM collection_runs WHERE source=? AND scope=?
                                ORDER BY id DESC LIMIT 1""", (name, scope)).fetchone()
            success = db.execute("""SELECT finished_at, requested_start, requested_end FROM collection_runs
                WHERE source=? AND scope=? AND outcome='success' ORDER BY id DESC LIMIT 1""",
                (name, scope)).fetchone()
            last_import = db.execute("""SELECT finished_at FROM collection_runs WHERE source=? AND scope=?
                AND imported > 0 ORDER BY id DESC LIMIT 1""", (name, scope)).fetchone()
            interval = INTERVAL_SECONDS.get(name) if not (name == "policy" and scope) else None
            latest = dict(run) if run is not None else None
            if latest:
                errors = json.loads(latest.pop("errors_json"))
                latest["error_count"] = len(errors)
                latest["errors"] = errors[:3]
                latest["status"] = latest.pop("outcome")
            overdue = None
            if interval and success is not None:
                overdue = (now - datetime.fromisoformat(success["finished_at"])).total_seconds() > 2 * interval
            results.append(dict(source=name, scope=scope or None, coverage=COVERAGE[name],
                                local_inventory=inventory, latest_run=latest,
                                last_success=dict(success) if success is not None else None,
                                last_import_batch_at=last_import[0] if last_import else None,
                                interval_seconds=interval, overdue=overdue))
    return results
