"""Retrieve separate evidence for each requested market topic."""
import argparse
import json
import re
import unicodedata
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

from documents import CST, DEFAULT_DB, SOURCE_GROUPS, open_db, search_documents
from source_status import get_source_status
from trigram_index import DEFAULT_ENGINE

PUBLISHER_PREFIX = re.compile(r"^(?:新华社|中新网|中国新闻网|财联社|工信部)[：:]")
OFFICIAL = {"policy", "gov_policy"}
EVIDENCE_RANK = {"title_only": 0, "publisher_excerpt": 1, "excerpt": 2}


def normalized_title(title):
    title = PUBLISHER_PREFIX.sub("", unicodedata.normalize("NFKC", title).strip())
    return "".join(char for char in title.casefold() if char.isalnum())


def title_identity(title):
    title = PUBLISHER_PREFIX.sub("", unicodedata.normalize("NFKC", title).strip())
    return re.sub(r"\s+", "", title.casefold()).strip("。!?！？")


def priority(doc):
    return (doc["source"] in OFFICIAL, EVIDENCE_RANK[doc["evidence_type"]],
            doc["relevance"], doc["published"], doc["id"])


def clean_phrases(value):
    if not isinstance(value, list) or not all(isinstance(word, str) for word in value):
        raise ValueError("主题关键词应是字符串列表")
    words = list(dict.fromkeys(word.strip() for word in value if word.strip()))
    if len(words) > 4 or any(len(word) > 60 for word in words):
        raise ValueError("每组最多 4 个关键词，每个最多 60 字")
    return words


def coverage(db, since, until, sources, kind):
    selected = set(sources or ())
    if kind:
        permitted = set(SOURCE_GROUPS[kind])
        selected = selected & permitted if selected else permitted
    elif not selected:
        selected = {name for group in SOURCE_GROUPS.values() for name in group}
    counts = {}
    if selected:
        placeholders = ",".join("?" for _ in selected)
        counts = {(r["source"], r["scope"]): r["n"] for r in db.execute(
            f"""SELECT source, CASE WHEN source='cninfo' THEN stock_code ELSE NULL END AS scope,
                count(*) AS n FROM documents WHERE source IN ({placeholders})
                AND published>=? AND published<? GROUP BY source, scope""",
            (*sorted(selected), since, (date.fromisoformat(until) + timedelta(days=1)).isoformat()))}
    rows = []
    for status in get_source_status(db):
        source = status["source"]
        if source not in selected:
            continue
        inventory = status["local_inventory"]
        if inventory is None:
            continue
        run = status["latest_run"]
        if not run and not inventory["document_count"]:
            continue
        rows.append(dict(source=source, scope=status["scope"], count_in_window=counts.get((source, status["scope"]), 0),
                         latest_local=inventory["latest_published"],
                         latest_run_status=run["status"] if run else None,
                         last_success_at=(status["last_success"] or {}).get("finished_at")))
    return rows


def topic_evidence(db, topics, since=None, until=None, sources=None, kind=None, limit=2, engine=DEFAULT_ENGINE):
    if not isinstance(topics, list) or not 1 <= len(topics) <= 5:
        raise ValueError("一次支持 1 至 5 个主题")
    if kind is not None and kind not in SOURCE_GROUPS:
        raise ValueError("未知资料类型")
    if sources is not None and (not isinstance(sources, list) or
                                not all(isinstance(name, str) for name in sources)):
        raise ValueError("来源应是代码列表")
    end = date.fromisoformat(until) if until else datetime.now(CST).date()
    start = date.fromisoformat(since) if since else end - timedelta(days=13)
    if start > end:
        raise ValueError("开始日期不能晚于结束日期")
    limit = max(1, min(limit, 3))
    find_args = dict(since=start.isoformat(), until=end.isoformat(), sources=sources,
                     kind=kind, engine=engine, limit=max(8, limit * 4))
    documents = {}
    groups = []
    names = set()
    for topic in topics:
        if not isinstance(topic, dict) or not isinstance(topic.get("name"), str):
            raise ValueError("主题缺少名称")
        name = topic["name"].strip()
        if not name or len(name) > 60 or name in names:
            raise ValueError("主题名称为空、过长或重复")
        names.add(name)
        group = dict(topic=name)
        used = set()
        for field, fallback in (("direct", [name]), ("background", [])):
            keys = clean_phrases(topic.get(field, fallback))
            hits = {}
            for term in keys:
                for doc in search_documents(db, query=term, **find_args):
                    key = title_identity(doc["title"]) or doc["url"]
                    if key in used:
                        continue
                    entry = hits.setdefault(key, dict(best=doc, terms=set()))
                    entry["terms"].add(term)
                    current = entry["best"]
                    if priority(doc) > priority(current):
                        entry["best"] = doc
            ranked = sorted(hits.items(),
                            key=lambda item: (len(item[1]["terms"]), item[1]["best"]["relevance"],
                                              priority(item[1]["best"])), reverse=True)[:limit]
            group[field] = []
            for key, entry in ranked:
                used.add(key)
                doc = entry["best"]
                if key not in documents or priority(doc) > priority(documents[key]):
                    documents[key] = doc
                group[field].append(dict(key=key, matched_queries=sorted(entry["terms"])))
        group["status"] = ("direct_match" if group["direct"] else
                           "background_only" if group["background"] else "no_local_match")
        groups.append(group)
    evidence = {}
    for group in groups:
        for field in ("direct", "background"):
            for ref in group[field]:
                doc = documents[ref.pop("key")]
                ref["document_id"] = doc["id"]
                evidence[doc["id"]] = {key: doc[key] for key in
                    ("id", "title", "published", "source", "url", "pdf_url", "evidence_type", "excerpt")}
    return dict(since=start.isoformat(), until=end.isoformat(),
                interpretation="直接匹配表示资料匹配该主题的检索词；背景资料不能证明关联或上涨原因。",
                topics=groups, documents=list(evidence.values()),
                coverage=coverage(db, start.isoformat(), end.isoformat(), sources, kind))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("topics", nargs="+")
    parser.add_argument("--since")
    parser.add_argument("--until")
    parser.add_argument("--kind", choices=SOURCE_GROUPS)
    parser.add_argument("--sources", nargs="+")
    parser.add_argument("--limit", type=int, default=2)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args()
    with closing(open_db(args.db)) as db:
        print(json.dumps(topic_evidence(db, [{"name": x} for x in args.topics],
            args.since, args.until, args.sources, args.kind, args.limit), ensure_ascii=False))


if __name__ == "__main__":
    main()
