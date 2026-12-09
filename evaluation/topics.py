"""Run curated topic judgments locally and optionally with the real Agent."""
import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from agent import BASE_URL, KEY_FILE, MODEL, ask
from documents import DEFAULT_DB, get_document, open_db
from e2e import URL, canonical
from topic_query import normalized_title, topic_evidence
from trigram_index import DEFAULT_ENGINE


def refs(group, field):
    return {item["document_id"] for item in group[field]}


def compatible(name, group):
    expected = normalized_title(name)
    observed = normalized_title(group["topic"])
    return bool(expected and observed and (expected in observed or observed in expected))


def judgment(expected, group):
    if group["status"] != expected["status"]:
        return False
    if group["status"] == "no_local_match":
        return True
    field = "direct" if group["status"] == "direct_match" else "background"
    return bool(set(expected["ids"]) & refs(group, field))


def document_links(db, ids):
    links = set()
    for doc_id in ids:
        row = get_document(db, doc_id)
        if row:
            links.update(canonical(row[key]) for key in ("url", "pdf_url") if row[key])
    return links


def evaluate(db_path, case, key):
    result = {"id": case["id"]}
    with closing(open_db(db_path)) as db:
        data = topic_evidence(db, **case["arguments"])
        groups = data["topics"]
        result["local"] = {name: any(compatible(name, g) and judgment(expected, g) for g in groups)
                           for name, expected in case["expected"].items()}
        result["local_groups"] = groups
        if not key:
            return result
        try:
            answer, trace = ask(db, case["question"], key, BASE_URL, MODEL, DEFAULT_ENGINE,
                                db_path.with_name("agent_calls.jsonl"))
        except Exception as exc:
            result["agent_error"] = type(exc).__name__
            result["error"] = str(exc)
            return result
        tool_events = [event for event in trace["events"] if event.get("name") == "search_topic_evidence"]
        observed = [group for event in tool_events for group in event.get("topics", [])]
        observed_ids = {doc_id for event in trace["events"] for doc_id in event.get("document_ids", [])}
        citations = {canonical(url) for url in URL.findall(answer)}
        per_topic = {}
        for name, expected in case["expected"].items():
            found = any(compatible(name, g) and judgment(expected, g) for g in observed)
            approved = document_links(db, expected["ids"])
            per_topic[name] = dict(tool_evidence=found,
                                   citation=bool(citations & approved) if approved else None)
        needs_absence = any(e["status"] != "direct_match" for e in case["expected"].values())
        needs_background = any(e["status"] == "background_only" for e in case["expected"].values())
        absence = not needs_absence or any(word in answer for word in (
            "未找到", "未检索到", "没有检索到", "没找到", "未发现", "暂无", "未查到", "本地未找到", "无直接", "未收入"))
        background = not needs_background or "背景" in answer
        only_titles = case["id"] != "pmi-title" or ("49.4%" in answer and "标题" in answer
                     and any(word in answer for word in ("未提供", "未披露", "未见", "未找到", "没有", "未检索到", "无法", "未包含")))
        traceable = citations <= document_links(db, observed_ids)
        passed = bool(tool_events) and all(t["tool_evidence"] and t["citation"] is not False
                                           for t in per_topic.values())
        result.update(agent=dict(passed=passed and absence and background and only_titles and traceable,
                           topics=per_topic, absence_cue=absence, background_cue=background,
                           title_only_cue=only_titles, citations_traceable=traceable,
                           answer=answer, run_id=trace["run_id"], elapsed_ms=trace["elapsed_ms"],
                           tokens=trace["token_totals"], observed_groups=observed))
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    p.add_argument("--db", type=Path, default=DEFAULT_DB)
    p.add_argument("--live", action="store_true")
    p.add_argument("--only", nargs="+", help="Only run these case IDs")
    args = p.parse_args()
    key = KEY_FILE.read_text(encoding="utf-8-sig").strip() if args.live else ""
    if args.live and not key:
        p.error("Missing model key")
    cases = json.loads((HERE / "topic_cases.json").read_text(encoding="utf-8-sig"))
    if args.only:
        cases = [case for case in cases if case["id"] in args.only]
        if set(args.only) != {case["id"] for case in cases}:
            p.error("Unknown topic case")
    results = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {pool.submit(evaluate, args.db, case, key): case["id"] for case in cases}
        for future in as_completed(futures):
            case_id = futures[future]
            row = future.result()
            results[case_id] = row
            ordered = [results[case["id"]] for case in cases if case["id"] in results]
            report = dict(cases=len(cases), completed=len(ordered),
                          local_pass=sum(all(r["local"].values()) for r in ordered),
                          local_topic_pass=sum(sum(r["local"].values()) for r in ordered),
                          local_topic_count=sum(len(r["local"]) for r in ordered),
                          agent_pass=sum(r.get("agent", {}).get("passed", False) for r in ordered)
                          if args.live else None, results=ordered)
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(case_id, all(row["local"].values()), row.get("agent", {}).get("passed"), flush=True)


if __name__ == "__main__":
    main()
